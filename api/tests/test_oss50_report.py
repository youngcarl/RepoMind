"""Synthetic paired reports; no API, upstream checkout, browser or container required."""

import json
import os
import subprocess
import sys
import zipfile
from hashlib import sha256
from pathlib import Path

import pytest
from repomind.handoff_archive import read_archive
from repomind.handoff_check import verify

from api.tests.test_handoff_check import fixture, modify
from scripts import oss50_report as report

FIX = "tests/test_demo.py::test_fix"
KEEP = "tests/test_demo.py::test_keep"


def write(path, obj):
    tmp = path.with_suffix(".part")
    tmp.write_bytes(json.dumps(obj, ensure_ascii=False).encode())
    os.replace(tmp, path)


def case(i):
    project = f"test/repo{i % 3}"
    return dict(
        id=project.replace("/", "__") + f"-{i}",
        project=project,
        revision=f"{i:040x}",
        issue=f"https://github.com/{project}/pull/{i}",
        question=f"Issue {i} <script>bad()</script>\nDetails",
        target="core.py",
        fixture_sha256=f"{i:064x}",
        sha256="0" * 64,
        fail=[FIX],
        keep=[KEEP],
        verified=i % 2 == 0,
        group="test",
        control_sha="1" * 64,
        test_patch_sha="2" * 64,
    )


def make(folder, *, numbers=range(1, 51), delivered=(1,), retry=False, parent=None):
    folder.mkdir()
    entries = [case(i) for i in numbers]
    manifest = dict(model=report.MODEL, label="retry" if retry else "first", cases=entries)
    if parent:
        manifest["parent_sha256"] = sha256((parent / "manifest.json").read_bytes()).hexdigest()
    write(folder / "manifest.json", manifest)
    for i, c in zip(numbers, entries, strict=True):
        path = folder / c["id"]
        path.mkdir()
        usage = dict(calls=2, reported_calls=2, input_tokens=12, output_tokens=8)
        r = dict(
            **report.select(c, report.IDENTITY),
            mode="openai",
            model=report.MODEL,
            ok=i in delivered,
            task="abababab" + f"{i + retry * 50:024x}",
            usage=usage,
            elapsed=0.3,
            locator=dict(
                usage=dict(calls=1, reported_calls=1, input_tokens=5, output_tokens=3),
                paths=["core.py" if i % 2 == 0 else "lib.py"],
                focus="function",
            ),
            stages=["planning", "edit"],
            hit_at_1=False,
            retrieval_top3=["lib.py"],
            baseline=dict(rejected=True, outcomes={FIX: "failed", KEEP: "passed"}),
            private_field="not_for_export",
        )
        if r["ok"]:
            raw = modify(
                fixture(remote=True),
                [
                    (("task_id",), r["task"]),
                    (("usage",), usage),
                    (("model",), report.MODEL),
                    (("context", "model"), report.MODEL),
                ],
                rehash=True,
            )
            meta = verify(raw)
            r.update(
                stage="verified",
                behavior_passed=True,
                git_apply=True,
                derived=True,
                policy="review",
                browser=dict(ok=True),
                docker=dict(independent=True, native=2, outcomes={FIX: "passed", KEEP: "passed"}),
                archive=meta["archive_sha256"],
                patch=meta["patch_sha256"],
                base=meta["base_revision"],
                result=meta["result_revision"],
                context=meta["context_digest"],
                candidate_checks=[dict(state="passed", patch=meta["patch_sha256"], native=2)],
            )
            (path / "review.zip").write_bytes(raw)
            (path / "candidate.patch").write_text(
                read_archive(raw)["change.patch"], "utf8", newline=""
            )
        else:
            r.update(stage="failed", failure="not_reviewable", diagnosis="edit_invalid")
        write(path / "report.json", r)
    return manifest


def test_isolated_cli_keeps_denominators_usage_and_retries_separate(tmp_path):
    first, retry, out = (tmp_path / p for p in ("first", "retry", "out/scores"))
    make(first)
    make(retry, numbers=[2, 3], delivered=[2], retry=True, parent=first)
    path = first / case(50)["id"] / "report.json"
    r = report.read(path)
    for k in ("task", "baseline", "usage", "diagnosis", "stages", "retrieval_top3", "hit_at_1"):
        r.pop(k)
    r.update(
        stage="locating",
        failure="ProviderError",
        locator=dict(
            usage=dict(calls=1, reported_calls=0, input_tokens=0, output_tokens=0),
            paths=[],
            focus="",
        ),
    )
    write(path, r)
    (path.parent / "base.zip").write_bytes(b"not_for_export")
    args = [
        sys.executable,
        "-I",
        "-S",
        "-B",
        str(Path(report.__file__).resolve()),
        str(first),
        "--out",
        str(out),
        "--retry",
        str(retry),
    ]
    subprocess.run(args, cwd=tmp_path, check=True, capture_output=True, timeout=30)
    a, b = json.loads(out.with_suffix(".json").read_bytes())
    assert a["planned"] == 50 and a["delivery_rate"] == 1 / 50 and a["lower_bound"]
    assert a["delivered"] == 1 and a["failed"] == 48 and a["unavailable"] == 1
    assert a["outcomes"]["获取失败"] == 1
    assert a["usage"]["calls"] == 98 and a["locator_usage"]["calls"] == 50
    assert a["total_usage"] == dict(
        calls=148, reported_calls=147, input_tokens=833, output_tokens=392 + 147
    )
    assert a["retrieval_hits"] == 0 and a["locator_hits"] == 24
    assert a["reproduced"] == 49 and a["behavior_passed"] == 1
    assert b["planned"] == 2 and b["delivered"] == 1 and b["delivery_rate"] == 0.5
    assert b["cumulative_ids"] == [case(1)["id"], case(2)["id"]]
    assert b["cumulative_delivered"] == 2 and b["new_deliveries"] == 1
    assert b["cumulative_rate"] == 2 / 50 and b["cumulative_unavailable"] == 1
    assert b["cumulative_usage"]["calls"] == 154
    html = out.with_suffix(".html").read_text("utf8")
    assert "跨轮去重交付 · 2 / 50" in html
    assert "交付下限" in html and "复测不回填" in html
    assert "<script>bad()" not in html and "&lt;script&gt;bad()" in html
    assert 'data-status="unavailable"' in html and "筛选结果" in html
    archive = out.with_suffix(".zip")
    with zipfile.ZipFile(archive) as z:
        assert z.testzip() is None
        assert z.read("index.html").decode() == html
        assert z.read("scores.json") == out.with_suffix(".json").read_bytes()
        assert z.read("first/manifest.json") == (first / "manifest.json").read_bytes()
        assert len([p for p in z.namelist() if p.endswith("/report.json")]) == 52
        assert f"first/{case(1)['id']}/review.zip" in z.namelist()
        assert f"retry/{case(2)['id']}/candidate.patch" in z.namelist()
        assert not any("base.zip" in p or b"not_for_export" in z.read(p) for p in z.namelist())
    original = archive.read_bytes()
    report.publish(first, out, retry)
    assert archive.read_bytes() == original
    path.unlink()
    with pytest.raises(ValueError, match="report.json"):
        report.publish(first, out)
    assert archive.read_bytes() == original


def test_changed_success_evidence_is_rejected_before_publish(tmp_path):
    folder, out = tmp_path / "first", tmp_path / "out"
    make(folder)
    root = folder / case(1)["id"]
    path = root / "report.json"
    original = report.read(path)
    for bad in [
        dict(model="wrong"),
        dict(ok=1),
        dict(fixture_sha256="0" * 64),
        dict(stage="failed"),
        dict(browser={"ok": False}),
        dict(policy="unknown"),
        dict(git_apply=False),
        dict(derived=False),
        dict(usage=dict(original["usage"], input_tokens=17)),
        dict(baseline=dict(rejected=True, outcomes={FIX: "failed"})),
        dict(docker=dict(original["docker"], native=True)),
        dict(docker=dict(original["docker"], outcomes={FIX: "passed", KEEP: "skipped"})),
        dict(locator={}),
        dict(candidate_checks=[*original["candidate_checks"], {"state": "scope"}]),
        dict(candidate_checks=[dict(original["candidate_checks"][0], patch="0" * 64)]),
        *[{k: "0" * 64} for k in report.ANCHORS],
    ]:
        write(path, {**original, **bad})
        with pytest.raises(ValueError):
            report.publish(folder, out)
    write(path, original)
    (root / "candidate.patch").write_bytes(b"replaced")
    with pytest.raises(ValueError, match="patch mismatch"):
        report.publish(folder, out)
    assert not out.with_suffix(".zip").exists()


def test_manifest_and_retry_cannot_change_selection_or_reuse_tasks(tmp_path):
    first, retry, out = (tmp_path / p for p in ("first", "retry", "out"))
    batch = make(first)
    fp = first / "manifest.json"
    cases = batch["cases"]
    for bad in (
        cases[:-1],
        cases[:-1] + [cases[0]],
        [dict(cases[0], issue="javascript:bad()"), *cases[1:]],
    ):
        write(fp, dict(batch, cases=bad))
        with pytest.raises(ValueError):
            report.publish(first, out)
    write(fp, batch)
    rep = make(retry, numbers=[2], delivered=(), retry=True, parent=first)
    rp = retry / "manifest.json"
    for bad in (case(1), case(51), dict(case(2), question="changed"), dict(case(2), group="other")):
        write(rp, dict(rep, cases=[bad]))
        with pytest.raises(ValueError, match="unchanged failed"):
            report.publish(first, out, retry)
    write(rp, dict(rep, parent_sha256="0" * 64))
    with pytest.raises(ValueError, match="parent"):
        report.publish(first, out, retry)
    write(rp, rep)
    path = retry / case(2)["id"] / "report.json"
    write(
        path,
        dict(report.read(path), task=report.read(first / case(2)["id"] / "report.json")["task"]),
    )
    with pytest.raises(ValueError, match="reused task"):
        report.publish(first, out, retry)


def test_first_only_keeps_checkout_success_separate_from_delivery(tmp_path):
    first, out = tmp_path / "first", tmp_path / "out"
    make(first)
    path = first / case(1)["id"] / "report.json"
    data = report.read(path)
    data.update(ok=False, stage="independent_approval", failure="TimeoutError")
    for field in ("browser", "derived", "archive"):
        data.pop(field)
    write(path, data)
    path = first / case(2)["id"] / "report.json"
    data = report.read(path)
    data.update(
        diagnosis="test_failed", candidate_checks=[{"state": "unavailable", "patch": "0" * 64}]
    )
    write(path, data)
    (batch,) = report.publish(first, out)
    assert batch["behavior_passed"] == 1 and batch["delivered"] == 0
    assert batch["unavailable"] == 2 and batch["failed"] == 48
    assert batch["outcomes"]["交付环节异常"] == 1 and batch["outcomes"]["测量异常"] == 1
    with zipfile.ZipFile(out.with_suffix(".zip")) as z:
        assert not any(f.endswith("review.zip") for f in z.namelist())
        assert not any(f.startswith("retry/") for f in z.namelist())


def test_holdout_replays_nodes_and_rejects_tampering(tmp_path, monkeypatch):
    import io

    first, retry, h, out = (tmp_path / n for n in ("first", "retry", "holdout", "report"))
    make(first, delivered=(1, 3))
    make(retry, numbers=[2], delivered=[2], retry=True, parent=first)
    base = report.publish(first, out, retry)
    pin = base[0]["manifest_sha256"]
    a, b = "tests/test_demo.py::test_other", "tests/test_demo.py::test_more"
    nodes = {case(i)["id"]: [a, b] if i == 1 else [a] if i == 2 else [] for i in range(1, 51)}
    plan = dict(manifest_sha256=pin, nodes=nodes)
    lock = report.canonical_sha(plan)
    monkeypatch.setattr(report, "HOLDOUT_LOCK", lock)
    monkeypatch.setattr(report, "HOLDOUT_PLAN", tmp_path / "lock.json")
    h.mkdir()
    write(report.HOLDOUT_PLAN, dict(plan=plan))
    write(h / "selection.json", dict(plan=plan))
    binding = dict(manifest_sha256=pin, selection_sha256=lock)

    def receipt(i, relative, items, batch=None):
        c = case(i)
        ctx = dict(
            **binding,
            id=c["id"],
            fixture_sha256=c["fixture_sha256"],
            evaluator_sha256=sha256(report.EVALUATOR.read_bytes()).hexdigest(),
            nodes=list(items),
            phase="baseline",
        )
        if batch:
            r = next(r for r in batch["results"] if r["id"] == c["id"])
            ctx.update(
                phase=batch["label"],
                run_sha256=batch["manifest_sha256"],
                patch_sha256=r["patch"],
                overlay_sha256="f" * 64,
            )
        raw = dict(code=int("failed" in items.values()), items=items)
        dest = h / relative / (c["id"] + ".json")
        dest.parent.mkdir(parents=True, exist_ok=True)
        write(
            dest,
            dict(
                context=ctx,
                started="2026-01-01",
                finished="2026-01-01",
                outcome=raw,
                receipt=report.canonical_sha([ctx, raw]),
            ),
        )
        return dest

    receipt(1, "baseline/0", {a: "passed", b: "skipped"})
    control = receipt(1, "baseline/1", {a: "passed"})
    receipt(2, "baseline/0", {a: "passed"})
    receipt(1, "candidates/first", {a: "passed"}, base[0])
    candidate = receipt(2, "candidates/retry", {a: "failed"}, base[1])
    controls = []
    results = []
    for i, r in enumerate(base[0]["results"], 1):
        key = r["id"]
        controls.append(
            dict(
                id=key,
                selected=nodes[key],
                healthy=[a] if i <= 2 else [],
                status={1: "partial", 2: "healthy"}.get(i, "no_nodes"),
            )
        )
        item = dict(
            id=key,
            eligible=int(i <= 2),
            phase="retry" if i == 2 else "first",
            status="not_delivered",
        )
        if i <= 3:
            item.update(
                status="no_healthy_nodes",
                patch_sha256=(base[1]["results"][0] if i == 2 else r)["patch"],
            )
        if i <= 2:
            item.update(
                status="passed" if i == 1 else "regression",
                counts=dict(passed=int(i == 1), failed=int(i == 2), error=0, skipped=0),
            )
        results.append(item)
    write(h / "baseline.json", dict(**binding, cases=controls, healthy_cases=2, healthy_nodes=2))
    summary = dict(
        **binding,
        runs=["first", "retry"],
        updated_at="2026-01-01",
        cases=results,
        statuses=dict(passed=1, regression=1, no_healthy_nodes=1, not_delivered=47),
        counts=dict(passed=1, failed=1, error=0, skipped=0),
    )
    write(h / "summary.json", summary)
    write(h / "unrelated.json", {"test": "never include"})
    initial, second = report.publish(first, out, retry, h)
    info = second.pop("holdout")
    assert [initial, second] == base
    assert info["passed"] == 1 and info["covered"] == 2 and info["regressions"] == [case(2)["id"]]
    assert info["uncovered"] == [case(3)["id"]]
    with zipfile.ZipFile(out.with_suffix(".zip")) as z:
        assert "独立补测" in z.read("index.html").decode()
        assert "holdout/unrelated.json" not in z.namelist()
        assert json.loads(z.read("scores.json"))[1]["holdout"] == info
        assert json.loads(z.read("holdout/" + candidate.relative_to(h).as_posix())) == report.read(
            candidate
        )

    def reject():
        with zipfile.ZipFile(io.BytesIO(), "w") as z, pytest.raises(ValueError):
            report.audit_holdout(z, h, base, [first, retry])

    for status in ("pending", "deferred", "invalid", "incomplete", "passed"):
        results[1]["status"] = status
        write(h / "summary.json", summary)
        reject()
    results[1]["status"] = "regression"
    write(h / "summary.json", summary)
    for key in ("phase", "run_sha256", "patch_sha256", "fixture_sha256", "evaluator_sha256"):
        good = report.read(candidate)
        altered = report.read(candidate)
        altered["context"][key] = "changed"
        altered["receipt"] = report.canonical_sha([altered["context"], altered["outcome"]])
        write(candidate, altered)
        reject()
        write(candidate, good)
    valid = report.read(candidate)
    for raw in [
        dict(code=0, items={}),
        dict(code=0, items={a: "skipped"}),
        dict(code=False, items={a: "passed"}),
        dict(code=0, items={a: "passed"}),
    ]:
        write(
            candidate,
            dict(valid, outcome=raw, receipt=report.canonical_sha([valid["context"], raw])),
        )
        reject()
    write(candidate, valid)
    control.unlink()
    reject()
