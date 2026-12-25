"""Synthetic Sol100 exports only; no released scores, checkout or provider required."""

import json
from collections import Counter
from hashlib import sha256

import pytest

from scripts import oss100_compare as trial


def digest(value):
    return sha256(str(value).encode()).hexdigest()


def case(i):
    project = "team/lib" if i % 2 == 0 else "team/other"
    return dict(
        id=project.replace("/", "__") + f"-{i}",
        project=project,
        revision=digest(i)[:40],
        issue=f"https://github.com/{project}/pull/{i}",
        question=f"Fix <script>bad()</script> {i}",
        target=f"src/lib_{i}.py",
        sha256=digest(("source", i)),
        fail=["test.py::fix"],
        keep=["test.py::keep"],
        group="sample",
        control_sha=digest(("a", i)),
        test_patch_sha=digest(("b", i)),
        verified=False,
        fixture_sha256=digest(("fixture", i)),
    )


def row(i, label, fresh, ok, missing):
    key = (fresh, label, i)
    profile = "semantic-v5" if fresh else "budget-v3" if label == "first" else "refine-v4"
    repaired = ok and i == 2
    stages = [("locate", 4000)]
    if not missing:
        stages += [("plan", 4000), ("edit", 12000)]
    if repaired:
        stages.append(("repair", 16000))
    budget = [
        dict(
            stage=stage,
            limit=cap,
            output=None if missing else 10,
            input=None if missing else 20,
            effort="high" if fresh and stage == "edit" else "medium",
            status="unconfirmed" if missing else "complete",
        )
        for stage, cap in stages
    ]

    def usage(n):
        count = 0 if missing else n
        return dict(
            calls=n, reported_calls=count, input_tokens=count * 20, output_tokens=count * 10
        )

    result = dict(
        **case(i),
        profile=profile,
        budget=budget,
        locator_usage=usage(1),
        usage=usage(len(stages) - 1),
        elapsed=1.5,
        ok=ok,
        baseline_reproduced=not missing,
        behavior_passed=ok,
        repaired=repaired,
        hit_at_1=True,
        locator_hit=not missing,
        locator_fallback=False,
    )
    if missing:
        return dict(
            result,
            stage="locating",
            status="unavailable",
            outcome="获取失败",
            failure="ProviderError",
        )
    result.update(
        task=digest(key)[:32],
        base=digest(("slice", i, fresh and i in (1, 2))),
        context=digest(("context", key)),
    )
    if not ok:
        return dict(
            result, stage="failed", status="failed", outcome="补丁无效", diagnosis="edit_invalid"
        )
    return dict(
        result,
        stage="verified",
        status="delivered",
        outcome="修正后交付" if repaired else "已交付",
        archive=digest(("archive", key)),
        result=digest(("result", key)),
        patch=digest(("patch", i)),
    )


def batch(label, indices, solved, unavailable=(), *, fresh=False):
    results = [row(i, label, fresh, i in solved, i in unavailable) for i in indices]
    raw = dict(label=label, model=trial.base.MODEL, cases=[case(i) for i in indices])
    if label != "first":
        raw["parent_sha256"] = trial.report.PIN
    statuses = Counter(e["status"] for r in results for e in r["budget"])
    result = dict(
        label=label,
        model=trial.base.MODEL,
        manifest_sha256=digest(json.dumps(raw, indent=2) + "\n"),
        report_sha256=digest((fresh, label)),
        results=results,
        **trial.base.totals(results),
        index_policy="bounded_tables_v2" if fresh or label == "guard" else "classic_v1",
        trace_counts=dict(statuses),
        truncated_tasks=0,
        truncated_calls=0,
        first_edit_deliveries=sum(r["ok"] and not r["repaired"] for r in results),
    )
    if fresh:
        result["profile"] = "semantic-v5"
    return result


@pytest.fixture
def exports(monkeypatch):
    old = [batch("first", range(100), range(67), {99})]
    monkeypatch.setattr(trial.report, "PIN", old[0]["manifest_sha256"])
    for label, indices, solved, total in [
        ("retry", range(67, 100), {67}, 68),
        ("recovery", [68], {68}, 69),
        ("guard", [69, 70, 71], {69, 70, 71}, 72),
    ]:
        part = batch(label, indices, solved)
        part.update(
            cumulative_delivered=total,
            cumulative_rate=total / 100,
            cumulative_ids=[case(i)["id"] for i in range(total)],
        )
        old.append(part)
    monkeypatch.setattr(trial, "LEGACY_SHA256", digest(trial.canonical(old)))
    new = [batch("first", range(100), set(range(2, 67)) | {67, 72, 73, 99}, {98}, fresh=True)]
    return old, new


def test_paired_ignores_retries_and_flags_missing_measurements(exports):
    result = trial.compare(*exports)
    assert result["paired"] == dict(
        planned=100,
        old_delivered=67,
        new_delivered=69,
        delta=2,
        delta_pp=2,
        transitions=dict(gained=3, regressed=2, both_passed=65, both_failed=28, unavailable=2),
        unavailable_delta=1,
        slice_changed=2,
        slice_missing=2,
    )
    assert result["old_combined"]["cumulative_delivered"] == 72
    assert sum(p["delta"] for p in result["projects"].values()) == 2
    prior = result["legacy_unresolved"]
    assert (prior["planned"], prior["delivered"], prior["failed"], prior["unavailable"]) == (
        28,
        3,
        24,
        1,
    )
    assert prior["delivered_ids"] == [case(i)["id"] for i in (72, 73, 99)]
    assert result["results"][67]["transition"] == "gained"
    assert not result["results"][67]["legacy_unresolved"]


@pytest.mark.parametrize(
    "change",
    [
        lambda a, b: a[-1].update(cumulative_delivered=73),
        lambda a, b: a.pop(),
        lambda a, b: b.append(b[0]),
        lambda a, b: b[0].update(model="other"),
        lambda a, b: b[0].update(label="retry"),
        lambda a, b: b[0].update(profile="budget-v3"),
        lambda a, b: b[0].update(index_policy="classic_v1"),
        lambda a, b: b[0].update(manifest_sha256="f" * 64),
        lambda a, b: b[0].update(report_sha256=a[-1]["report_sha256"]),
        lambda a, b: b[0].update(delivered=70),
        lambda a, b: b[0].update(truncated_calls=1),
        lambda a, b: b[0]["projects"]["team/lib"].update(failed=42),
        lambda a, b: b[0]["total_usage"].update(calls=123),
        lambda a, b: b[0]["results"].pop(),
        lambda a, b: b[0]["results"][0].update(question="different question"),
        lambda a, b: b[0]["results"][0].update(fixture_sha256="f" * 64),
        lambda a, b: b[0]["results"][0].update(sha256="f" * 64),
        lambda a, b: b[0]["results"][0].update(revision="f" * 40),
        lambda a, b: b[0]["results"][0].update(issue="javascript:void(0)"),
        lambda a, b: b[0]["results"][0].update(task=a[1]["results"][0]["task"]),
        lambda a, b: b[0]["results"][0].update(task=b[0]["results"][1]["task"]),
        lambda a, b: b[0]["results"][0].update(ok=True),
        lambda a, b: b[0]["results"][2].update(ok=1),
        lambda a, b: b[0]["results"][2].update(archive=a[0]["results"][0]["archive"]),
        lambda a, b: b[0]["results"][2].update(profile="budget-v3"),
        lambda a, b: b[0]["results"][2]["budget"][2].update(effort="medium"),
        lambda a, b: b[0]["results"][2].pop("base"),
    ],
)
def test_reject_tampering(exports, change):
    change(*exports)
    with pytest.raises(ValueError):
        trial.compare(*exports)


def test_publish_offline_and_leave_previous_output_on_invalid_input(exports, tmp_path):
    paths = [tmp_path / "old.json", tmp_path / "new.json"]
    for p, value in zip(paths, exports, strict=True):
        p.write_text(json.dumps(value, sort_keys=True), encoding="utf-8")
    out = tmp_path / "v1.1.59-Comparison"
    data = trial.publish(*paths, out)
    page = tmp_path / "v1.1.59-Comparison.html"
    html = page.read_text(encoding="utf-8")
    raw = (tmp_path / "v1.1.59-Comparison.json").read_bytes()
    assert json.loads(raw) == data
    assert html.count("<article ") == 100 and html.count('data-legacy="1"') == 28
    assert "https://github.com/team/lib/pull/2" in html and "default-src 'none'" in html
    assert "<script>bad()" not in html and "&lt;script&gt;bad()" in html
    with pytest.raises(ValueError, match="replace input"):
        trial.publish(*paths, paths[0].with_suffix(""))
    paths[1].write_text('[{"label":"first","label":"first"}]', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate JSON field"):
        trial.publish(*paths, out)
    assert html == page.read_text(encoding="utf-8")
    assert raw == (tmp_path / "v1.1.59-Comparison.json").read_bytes()


def diagnostics():
    rows = [
        dict(
            id=case(i)["id"],
            last_outcome="补丁无效",
            symptom="定位 <错误>",
            evidence=f"Observe <img src=x> {i}",
            hypothesis="Maybe </script><script>bad()</script>",
        )
        for i in reversed(range(72, 100))
    ]
    return dict(version="1.1.58", count=28, last_outcomes={"补丁无效": 28}, cases=rows)


def test_optional_diagnostics_match_by_id_and_escape_all_text(exports, tmp_path):
    paths = [tmp_path / name for name in ("old.json", "new.json", "notes.json")]
    for p, value in zip(paths, (*exports, diagnostics()), strict=True):
        p.write_text(json.dumps(value), encoding="utf-8")
    out = tmp_path / "with-notes"
    data = trial.publish(paths[0], paths[1], out, diagnostics=paths[2])
    assert data["paired"] == trial.compare(*exports)["paired"]
    assert all(("diagnostic" in r) == r["legacy_unresolved"] for r in data["results"])
    assert data["results"][72]["diagnostic"]["evidence"] == "Observe <img src=x> 72"
    page = out.with_suffix(".html").read_text(encoding="utf-8")
    assert page.count("<h3>原有补丁观察") == page.count("<h3>待验证假设") == 28
    assert "定位 &lt;错误&gt;" in page and "&lt;img src=x&gt;" in page
    assert "<img src=x>" not in page and "</script><script>bad()" not in page


@pytest.mark.parametrize(
    "change",
    [
        lambda n: n.update(version="1.1.59"),
        lambda n: n["cases"].pop(),
        lambda n: n["cases"][0].update(id=n["cases"][1]["id"]),
        lambda n: n["cases"][0].update(id=case(67)["id"]),
        lambda n: n["cases"][0].update(last_outcome="已交付"),
        lambda n: n["cases"][0].update(hypothesis=""),
    ],
)
def test_reject_invalid_diagnostics(exports, change):
    notes = diagnostics()
    change(notes)
    with pytest.raises(ValueError):
        trial.compare(*exports, diagnostics=notes)
