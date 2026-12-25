"""Synthetic exports and diagnostics only: no provider, archive or published files."""

import json

import pytest

from api.tests.test_oss100_compare import batch, case, digest
from scripts import oss100_compare_v6 as trial


@pytest.fixture
def exports(monkeypatch):
    # 67 first deliveries, then five additional historical deliveries across three retries.
    archived = [batch("first", range(100), range(67), {99})]
    monkeypatch.setattr(trial.prior.report, "PIN", archived[0]["manifest_sha256"])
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
        archived.append(part)
    monkeypatch.setattr(trial.prior, "LEGACY_SHA256", trial.fingerprint(archived))
    old = [batch("first", range(100), range(8, 73), {98, 99}, fresh=True)]
    history = trial.prior.compare(archived, old)
    monkeypatch.setattr(trial, "HISTORY_PIN", trial.fingerprint(history))
    monkeypatch.setattr(trial, "OLD_PIN", trial.fingerprint(old))
    fresh = batch("first", range(100), (set(range(3, 70)) - {8}) | {76, 98}, {8, 96})
    fresh.update(profile="screen-v6", index_policy="bounded_tables_v2", report_sha256=digest("v6"))
    for row in fresh["results"]:
        row["profile"] = "screen-v6"
        if "task" in row:
            row["task"] = digest(("task", row["id"]))[:32]
        if row["ok"]:
            row["archive"] = digest(("archive", row["id"]))
    notes = [
        dict(
            id=case(i)["id"],
            group="regressed" if i < 8 else "remaining",
            category='test "case" <tag>' if i < 8 else "定位",
            observation=f"记录 <img src=x> {i}",
            hypothesis="未验证 </script><script>bad()</script>",
            action="检查分支",
        )
        for i in reversed([*range(8), *range(73, 100)])
    ]
    return history, old, [fresh], notes


def test_first_only_with_unavailable_and_group_recovery(exports):
    history, old, new, notes = exports
    data = trial.compare(history, old, new, diagnostics=notes)
    assert data["v58_first"]["delivered"] == 67 and data["v58_combined_delivered"] == 72
    assert data["versions"] == ["1.1.59", "1.1.60"]
    pair = data["paired"]
    assert (pair["old_delivered"], pair["new_delivered"], pair["delta"]) == (65, 68, 3)
    assert pair["measurable"] == 96 and pair["unavailable_delta"] == 0
    assert pair["transitions"] == dict(
        gained=6, regressed=3, both_passed=61, both_failed=26, unavailable=4
    )
    assert sum(p["delta"] for p in data["projects"].values()) == 3
    assert data["groups"]["regressed"]["delivered"] == 5
    assert data["groups"]["remaining"] == dict(
        planned=27,
        delivered=2,
        failed=24,
        unavailable=1,
        gained=1,
        previously_unavailable=2,
        delivered_ids=[case(i)["id"] for i in (76, 98)],
    )
    assert data["categories"]["定位"]["delivered"] == 2
    assert data["results"][98]["transition"] == "unavailable"
    assert data["results"][98]["diagnostic"]["observation"].endswith(" 98")
    for key in trial.base.METRICS:
        assert data["usage_delta"][key] == sum(
            r["new"]["total_usage"][key] - r["old"]["total_usage"][key] for r in data["results"]
        )


@pytest.mark.parametrize(
    "change",
    [
        lambda h, a, b, d: h["results"][0]["old"].update(ok=False),
        lambda h, a, b, d: a[0]["results"][0].update(outcome="changed"),
        lambda h, a, b, d: b.append(b[0]),
        lambda h, a, b, d: b[0].update(model="other"),
        lambda h, a, b, d: b[0].update(profile="semantic-v5"),
        lambda h, a, b, d: b[0].update(index_policy="classic_v1"),
        lambda h, a, b, d: b[0].update(label="retry"),
        lambda h, a, b, d: b[0].update(manifest_sha256="f" * 64),
        lambda h, a, b, d: b[0].update(report_sha256=a[0]["report_sha256"]),
        lambda h, a, b, d: b[0]["results"].reverse(),
        lambda h, a, b, d: b[0]["results"].pop(),
        lambda h, a, b, d: b[0]["results"][0].update(question="changed"),
        lambda h, a, b, d: b[0]["results"][0].update(verified=0),
        lambda h, a, b, d: b[0]["results"][0].update(keep=["other.py::node"]),
        lambda h, a, b, d: b[0]["results"][0].update(profile="budget-v3"),
        lambda h, a, b, d: b[0]["results"][0].update(task=a[0]["results"][1]["task"]),
        lambda h, a, b, d: b[0]["results"][0].update(task=h["results"][1]["old"]["task"]),
        lambda h, a, b, d: b[0]["results"][4].update(archive=a[0]["results"][9]["archive"]),
        lambda h, a, b, d: b[0]["results"][0]["budget"][2].update(effort="high"),
        lambda h, a, b, d: b[0]["results"][0].update(ok=True),
        lambda h, a, b, d: b[0]["results"][1].update(baseline_reproduced=False),
        lambda h, a, b, d: b[0].update(delivered=100),
        lambda h, a, b, d: b[0]["total_usage"].update(output_tokens=0),
        lambda h, a, b, d: b[0]["trace_counts"].update(complete=1),
        lambda h, a, b, d: d.pop(),
        lambda h, a, b, d: d[0].update(group="regressed"),
        lambda h, a, b, d: d[0].update(id=d[1]["id"]),
        lambda h, a, b, d: d[0].update(id=case(8)["id"]),
        lambda h, a, b, d: d[0].update(action="  "),
        lambda h, a, b, d: d[0].update(observation=123),
    ],
)
def test_reject_invalid_inputs(exports, change):
    change(*exports)
    history, old, new, notes = exports
    with pytest.raises(ValueError):
        trial.compare(history, old, new, diagnostics=notes)


@pytest.mark.parametrize(("index", "outcome"), [(8, "回归测试未通过"), (0, "测量异常")])
def test_no_relabelled_failures_even_with_recomputed_totals(exports, index, outcome):
    history, old, new, notes = exports
    rows = new[0]["results"]
    rows[index]["outcome"] = outcome
    new[0].update(trial.base.totals(rows))
    with pytest.raises(ValueError, match="outcome"):
        trial.compare(history, old, new, diagnostics=notes)


def test_publish_offline_and_preserve_previous_outputs(exports, tmp_path):
    paths = [tmp_path / (s + ".json") for s in ("history", "old", "new", "notes")]
    for path, value in zip(paths, exports, strict=True):
        path.write_text(json.dumps(value, sort_keys=True), encoding="utf-8")
    history, old, new, notes = paths
    out = tmp_path / "v1.1.60-Comparison"
    data = trial.publish(history, old, new, out, diagnostics=notes)
    raw = (tmp_path / "v1.1.60-Comparison.json").read_bytes()
    page = (tmp_path / "v1.1.60-Comparison.html").read_text(encoding="utf-8")
    assert json.loads(raw) == data
    assert page.count("<article ") == 100
    assert page.count("<h3>待验证假设") == page.count("<h3>改进措施") == 35
    assert page.count('data-cohort="regressed" data-category=') == 8
    assert page.count('data-cohort="remaining" data-category=') == 27
    assert "非独立盲测" in page and "default-src 'none'" in page
    assert "&lt;script&gt;bad()" in page and "&quot;case&quot;" in page
    assert "<img src=x>" not in page and "<script>bad()" not in page
    with pytest.raises(ValueError, match="replace input"):
        trial.publish(history, old, new, notes.with_suffix(""), diagnostics=notes)
    notes.write_text('[{"id":1,"id":2}]', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate JSON field"):
        trial.publish(history, old, new, out, diagnostics=notes)
    assert raw == (tmp_path / "v1.1.60-Comparison.json").read_bytes()
    assert page == (tmp_path / "v1.1.60-Comparison.html").read_text(encoding="utf-8")
