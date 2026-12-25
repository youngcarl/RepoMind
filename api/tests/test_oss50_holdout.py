"""Offline holdout invariants: synthetic nodes and fake Docker reports only."""

import json

import pytest

from scripts import oss50_holdout as h


def example(key="a", project="sympy/sympy"):
    return dict(
        id=key,
        project=project,
        fixture_sha256="e" * 64,
        fail=["test_x.py::test_bug"],
        keep=["test_x.py::test_old"],
    )


def test_same_file_dedup_before_hash_sampling():
    a = example()
    b = example("b")
    b["keep"] = ["test_x.py::test_main_elsewhere"]
    names = [
        "test_old",
        "test_bug",
        "test_main_elsewhere",
        "test_ok",
        "test_ok",
        "test_x.py::test_invalid[one",
        "other.py::test_out",
        "bad",
        "test_x.py::C::test_ok[1]",
    ]
    nodes = h.choose([a, b], {"a": names, "b": []})
    assert set(nodes["a"]) == {"test_x.py::test_ok", "test_x.py::C::test_ok[1]"}
    assert nodes["b"] == []
    names = [f"test_{i}" for i in range(12)]
    x = h.choose([a], {"a": names})
    assert len(x["a"]) == 5 and x == h.choose([a], {"a": names[::-1]})
    assert (
        x["a"]
        == sorted(
            ["test_x.py::" + n for n in names], key=lambda n: h.box.sha(("a\0" + n).encode())
        )[:5]
    )
    assert h.choose([example(project="other/pkg")], {"a": ["test_nopath"]}) == {"a": []}


@pytest.mark.parametrize(
    "code,items",
    [
        (False, {"n": "passed"}),
        (0, {}),
        (0, {"n": "passed", "extra": "passed"}),
        (1, {"n": "passed"}),
        (0, {"n": "failed"}),
        (0, {"n": "unknown"}),
        (4, {}),
    ],
)
def test_bad_pytest_reports(code, items):
    assert not h.exact(dict(code=code, items=items), ["n"])


def test_only_clean_baseline_subset_is_measurable(monkeypatch, tmp_path):
    monkeypatch.setattr(h, "OUT", tmp_path)
    monkeypatch.setattr(h, "fixture", lambda _: {})
    calls = []

    def execute(c, overlay):
        calls.append(c["keep"])
        assert overlay == {} and c["fail"] == []
        if len(c["keep"]) > 1:
            return dict(code=1, items={"bad": "failed", "off": "skipped", "ok": "passed"})
        return dict(code=0, items={"ok": "passed"})

    monkeypatch.setattr(h.box, "execute", execute)
    names = ["bad", "off", "ok"]
    base = h.baseline(example(), names, "plan", False)
    assert base["healthy"] == ["ok"] and base["status"] == "partial"
    assert calls == [names, ["ok"]]
    assert h.baseline(example(), [], "plan", False)["status"] == "no_nodes"
    monkeypatch.setattr(h.box, "execute", lambda *_: dict(code=4, items={}))
    assert h.baseline(example(), names, "plan", True)["status"] == "unmeasurable"


def test_cache_is_evidence_bound_to_bytes_and_manifest(monkeypatch, tmp_path):
    calls = []

    def fake(*args):
        calls.append(1)
        return dict(code=0, items={"n": "passed"}, tail="NEVER_PERSIST")

    monkeypatch.setattr(h.box, "execute", fake)

    def measure(p="one", fresh=False):
        return h.measure(
            tmp_path, example(), {}, ["n"], {}, "plan", fresh, phase="first", patch_sha256=p
        )

    measure()
    path = tmp_path / "a.json"
    assert "NEVER_PERSIST" not in path.read_text()
    assert measure()["items"] == {"n": "passed"} and len(calls) == 1
    measure("two")
    monkeypatch.setattr(h, "PIN", "changed")
    measure("two")
    assert len(calls) == 3
    saved = json.loads(path.read_bytes())
    saved["ok"] = True
    saved["outcome"]["items"] = {}
    h.box.atomic(path, saved)
    measure("two")
    measure("two", True)
    assert len(calls) == 5


def test_candidate_receipts_derive_status_and_retry_eligibility(monkeypatch, tmp_path):
    monkeypatch.setattr(h, "OUT", tmp_path)
    monkeypatch.setattr(h, "fixture", lambda _: {})
    monkeypatch.setattr(h, "checkout", lambda c, patch: {"code.py": patch})
    calls = []

    def deliver(folder, row):
        calls.append(folder.parent.name)
        return ("not_delivered", None) if folder.parent.name == "first" else ("delivered", b"patch")

    monkeypatch.setattr(h, "delivery", deliver)
    batches = []
    for phase in ("first", "retry"):
        folder = tmp_path / phase
        h.box.atomic(folder / "manifest.json", {"label": phase})
        batches.append((phase, (folder, {"a"})))

    def run(names):
        return h.candidate(example(), names, "plan", batches, True)

    assert run([])["status"] == "no_healthy_nodes"
    assert calls == ["first", "retry"]
    for code, status, expect in [
        (0, "passed", "passed"),
        (0, "skipped", "incomplete"),
        (1, "failed", "regression"),
        (0, "failed", "unmeasurable"),
    ]:
        monkeypatch.setattr(h.box, "execute", lambda *args: dict(code=code, items={"n": status}))
        row = run(["n"])
        assert row["status"] == expect and row["phase"] == "retry"
        assert row["patch_sha256"] == h.box.sha(b"patch")
    calls.clear()
    monkeypatch.setattr(h, "delivery", lambda *args: ("pending", None))
    assert run(["n"])["phase"] == "first"


def test_stale_candidate_bytes_rejected(tmp_path, monkeypatch):
    import oss50_report as report

    row = example()
    raw = dict(
        row,
        model=h.box.MODEL,
        mode="openai",
        elapsed=1,
        ok=True,
        behavior_passed=True,
        patch=h.box.sha(b"old"),
    )
    h.box.atomic(tmp_path / "report.json", raw)
    h.box.atomic(tmp_path / "candidate.patch", b"different")
    monkeypatch.setattr(report, "IDENTITY", ("id", "fixture_sha256"))
    with pytest.raises((ValueError, RuntimeError), match="patch_mismatch"):
        h.delivery(tmp_path, row)


def test_replay_needs_only_checked_in_plan_and_manifest(monkeypatch, tmp_path):
    published = json.loads(h.PUBLISHED.read_bytes())
    assert h.digest(published["plan"]) == h.LOCKED
    assert len(published["plan"]["nodes"]) == 50
    assert sum(map(len, published["plan"]["nodes"].values())) == 214
    root = tmp_path / "offline"
    h.box.atomic(root / "manifest.json", dict(cases=[example()]))
    pin = h.box.sha((root / "manifest.json").read_bytes())
    plan = dict(nodes={"a": []}, rule=h.RULE, manifest_sha256=pin, dataset_sha256=h.INDEX)
    source = tmp_path / "checked-in.json"
    h.box.atomic(source, dict(plan=plan, locked_at=published["locked_at"]))
    for name, value in dict(
        BASE=root, OUT=root / "holdout", PUBLISHED=source, LOCKED=h.digest(plan), PIN=pin
    ).items():
        monkeypatch.setattr(h, name, value)
    assert h.lock()[1] == {"a": []}
    assert not (root / "dataset-index.json").exists()
    h.box.atomic(root / "holdout" / "selection.json", {"plan": {"nodes": {}}})
    with pytest.raises((ValueError, RuntimeError), match="local_selection_changed"):
        h.lock()


def test_summary_fixed_prefix_without_waiting_for_runs(monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace

    monkeypatch.setattr(h, "OUT", tmp_path)
    monkeypatch.setattr(h, "inputs", lambda folder, cases, phase: (folder, {"a", "b"}))
    monkeypatch.setattr(h, "delivery", lambda *_: ("pending", None))
    args = SimpleNamespace(first=tmp_path / "first", retry=None, through=1, fresh=False)
    with ThreadPoolExecutor(max_workers=1) as pool:
        h.evaluate(pool, [example(), example("b")], {"a": [], "b": []}, "selection", args)
    summary = json.loads((tmp_path / "summary.json").read_bytes())
    assert summary["statuses"] == {"pending": 1, "deferred": 1}
    assert summary["counts"] == {}
