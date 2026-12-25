"""Synthetic first runs only; no external service, published scores or working tree."""

import json

import pytest

from api.tests.test_oss100_compare import batch, case, digest
from scripts import oss100_compare_v7 as trial


def run(profile, delivered, unavailable):
    result = batch("first", range(100), delivered, unavailable)
    result.update(profile=profile, index_policy="bounded_tables_v2", report_sha256=digest(profile))
    for r in result["results"]:
        r["profile"] = profile
        if "task" in r:
            r["task"] = digest((profile, "task", r["id"]))[:32]
        if r["ok"]:
            r["archive"] = digest((profile, "archive", r["id"]))
        if profile == trial.PROFILE:
            r["execution"] = {}
    if profile == trial.PROFILE:
        # A pair where the second candidate changes the static choice.
        chosen = result["results"][3]
        baseline = ["assertion", "pass", "pass"]
        chosen["execution"] = dict(
            baseline=baseline,
            rounds=[
                dict(
                    hashes=[digest("alternate"), chosen["patch"]],
                    static=0,
                    selected=1,
                    results=[baseline, ["pass"] * 3],
                )
            ],
        )
        result["execution"] = dict(
            tasks=1, tests=3, red=1, green=1, rounds=1, parallel=1, selected_alt=1, result_swaps=1
        )
    return result


def summary(result):
    return {
        k: v for k, v in result.items() if k not in ("model", "label", "manifest_sha256", "results")
    }


@pytest.fixture
def exports(monkeypatch):
    first = run("budget-v3", range(67), {99})
    reference = run("semantic-v5", range(8, 73), {98, 99})
    old = run("screen-v6", set(range(12, 73)) | {2, 3, 99}, {7, 94, 95, 96})
    new = run("execute-v7", set(range(14, 73)) | {2, 3, 99, 8, 7, 90}, {12, 94, 97})
    history = dict(
        v58_first=summary(first), old_first=summary(reference), new_first=summary(old), results=[]
    )
    notes = []
    for i, (a, b, c) in enumerate(
        zip(first["results"], reference["results"], old["results"], strict=True)
    ):
        history["results"].append(
            dict(
                id=c["id"],
                v58_first=trial.v6.summarize(a),
                old=trial.v6.summarize(b),
                new=trial.v6.summarize(c),
                transition=trial.prior.transition(b, c),
            )
        )
        if not c["ok"]:
            group = (
                "regression"
                if i in range(8, 12)
                else "unavailable"
                if i in (7, 94, 95, 96)
                else "other"
            )
            notes.append(
                dict(
                    id=c["id"],
                    group=group,
                    category='类别 "1" <tag>',
                    observation=f"观察 <img src=x> {i}",
                    hypothesis="假设 </script><script>bad()</script>",
                    action="改进",
                )
            )
    monkeypatch.setattr(trial.prior.report, "PIN", old["manifest_sha256"])
    monkeypatch.setattr(trial, "HISTORY_PIN", trial.v6.fingerprint(history))
    monkeypatch.setattr(trial, "OLD_PIN", trial.v6.fingerprint([old]))
    return history, [old], [new], list(reversed(notes))


def test_first_only_and_availability(exports):
    history, old, new, notes = exports
    data = trial.compare(history, old, new, diagnostics=notes)
    assert data["versions"] == ["1.1.60", "1.1.61"]
    assert data["v58_first"]["delivered"] == 67 and data["v59_first"]["delivered"] == 65
    pair = data["paired"]
    assert (pair["old_delivered"], pair["new_delivered"], pair["delta"]) == (64, 65, 1)
    assert pair["measurable"] == 94 and pair["unavailable_delta"] == 0
    assert pair["transitions"] == dict(
        gained=2, regressed=1, both_passed=62, both_failed=29, unavailable=6
    )
    assert sum(p["delta"] for p in data["projects"].values()) == 1
    for group, n, recovered, gain in [
        ("regression", 4, 8, 1),
        ("unavailable", 4, 7, 0),
        ("other", 28, 90, 1),
    ]:
        stats = data["groups"][group]
        assert stats["planned"] == n and stats["gained"] == gain
        assert stats["delivered_ids"] == [case(recovered)["id"]]
    assert data["results"][98]["diagnostic"]["group"] == "other"
    assert data["results"][7]["transition"] == data["results"][12]["transition"] == "unavailable"
    for key in trial.base.METRICS:
        assert data["usage_delta"][key] == sum(
            r["new"]["total_usage"][key] - r["old"]["total_usage"][key] for r in data["results"]
        )
    assert data["new_first"]["execution"] == new[0]["execution"]


@pytest.mark.parametrize(
    "change",
    [
        lambda h, a, b, d: h["results"][0]["new"].update(ok=True),
        lambda h, a, b, d: a[0].update(delivered=100),
        lambda h, a, b, d: b.append(b[0]),
        lambda h, a, b, d: b[0].update(label="retry"),
        lambda h, a, b, d: b[0].update(parent_report_sha256=a[0]["report_sha256"]),
        lambda h, a, b, d: b[0].update(report_sha256=h["old_first"]["report_sha256"]),
        lambda h, a, b, d: b[0].update(model="other"),
        lambda h, a, b, d: b[0].update(profile="screen-v6"),
        lambda h, a, b, d: b[0].update(index_policy="classic_v1"),
        lambda h, a, b, d: b[0]["results"].reverse(),
        lambda h, a, b, d: b[0]["results"][0].update(verified=0),
        lambda h, a, b, d: b[0]["results"][0].update(question="changed"),
        lambda h, a, b, d: b[0]["results"][0].update(keep=["other.py::node"]),
        lambda h, a, b, d: b[0]["results"][0].update(task=h["results"][1]["old"]["task"]),
        lambda h, a, b, d: b[0]["results"][2].update(archive=a[0]["results"][2]["archive"]),
        lambda h, a, b, d: b[0]["results"][0]["budget"][2].update(effort="high"),
        lambda h, a, b, d: b[0]["results"][0].update(ok=True),
        lambda h, a, b, d: b[0]["results"][1].update(baseline_reproduced=False),
        lambda h, a, b, d: b[0].update(delivered=100),
        lambda h, a, b, d: b[0]["total_usage"].update(output_tokens=0),
        lambda h, a, b, d: b[0]["results"][1]["usage"].update(output_tokens=0),
        lambda h, a, b, d: b[0]["execution"].update(red=True),
        lambda h, a, b, d: b[0]["results"][1].update(execution=[]),
        lambda h, a, b, d: d.pop(),
        lambda h, a, b, d: d[0].update(group="unavailable"),
        lambda h, a, b, d: d[0].update(id=d[1]["id"]),
        lambda h, a, b, d: d[0].update(id=case(2)["id"]),
        lambda h, a, b, d: d[0].update(observation="  "),
    ],
)
def test_reject_invalid_inputs(exports, change):
    history, old, new, notes = exports
    change(*exports)
    with pytest.raises(ValueError):
        trial.compare(history, old, new, diagnostics=notes)


@pytest.mark.parametrize(("index", "outcome"), [(12, "回归测试未通过"), (0, "测量异常")])
def test_reject_failure_relabelled_as_outage_or_reverse(exports, index, outcome):
    history, old, new, notes = exports
    rows = new[0]["results"]
    rows[index]["outcome"] = outcome
    new[0].update(trial.base.totals(rows))
    with pytest.raises(ValueError, match="outcome"):
        trial.compare(history, old, new, diagnostics=notes)


def test_offline_publish_and_preserve_previous_outputs(exports, tmp_path):
    paths = [tmp_path / (s + ".json") for s in ("history", "old", "new", "notes")]
    for path, value in zip(paths, exports, strict=True):
        path.write_text(json.dumps(value, sort_keys=True), encoding="utf-8")
    history, old, new, notes = paths
    out = tmp_path / "v1.1.61-Comparison"
    data = trial.publish(history, old, new, out, diagnostics=notes)
    raw = (tmp_path / "v1.1.61-Comparison.json").read_bytes()
    page = (tmp_path / "v1.1.61-Comparison.html").read_text(encoding="utf-8")
    assert json.loads(raw) == data
    assert page.count("<article ") == 100
    assert page.count("<h3>待验证假设") == page.count("<h3>改进措施") == 36
    for group, n in (("regression", 4), ("unavailable", 4), ("other", 28)):
        assert page.count(f'data-cohort="{group}" data-category=') == n
    assert "非独立盲测" in page and "补测不回填" in page and "default-src 'none'" in page
    assert "&lt;script&gt;bad()" in page and "&quot;1&quot;" in page
    assert "<img src=x>" not in page and "<script>bad()" not in page
    with pytest.raises(ValueError, match="replace input"):
        trial.publish(history, old, new, notes.with_suffix(""), diagnostics=notes)
    notes.write_text('[{"id":1,"id":2}]', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate JSON field"):
        trial.publish(history, old, new, out, diagnostics=notes)
    assert raw == (tmp_path / "v1.1.61-Comparison.json").read_bytes()
    assert page == (tmp_path / "v1.1.61-Comparison.html").read_text(encoding="utf-8")


def test_generated_probe_display_escaped():
    html = trial.execution_table(
        dict(
            baseline=["assertion", "exception", "pass"],
            rounds=[
                dict(results=[["pass", "pass", "exception"], ["pass"] * 3], selected=1, static=0)
            ],
            probes=[dict(source="</pre><script>bad()</script>")],
        )
    )
    assert "执行换选" in html and "<script>" not in html and "&lt;script&gt;" in html
    assert "没有完整" in trial.execution_table({})


def test_alignment_rejects_grade_for_losing_candidate():
    a, b = "a" * 64, "b" * 64
    trace = dict(
        rounds=[
            dict(selected=0, hashes=[None, None], results=[None, None]),
            dict(selected=1, hashes=[a, b], results=[["assertion"] * 3, ["pass"] * 3]),
        ]
    )
    assert trial.align(trace, [dict(patch=b, state="passed")]) == [None, "passed"]
    for checks in [
        [dict(patch=a, state="passed")],
        [dict(patch=b, state="made_up")],
        [dict(patch=b, state="passed")] * 2,
    ]:
        with pytest.raises(ValueError):
            trial.align(trace, checks)
