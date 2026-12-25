"""Synthetic first runs; no released artifacts, provider or checkout required."""

import json
import zipfile

import pytest

from api.tests.test_oss100_compare import case, digest
from api.tests.test_oss100_compare_v7 import run, summary
from scripts import oss100_compare_v8 as trial


def new_run():
    b = run(trial.PROFILE, set(range(67)) | {69, 74, 99}, {68, 98})
    baseline = ["assertion", "pass", "pass"]
    probes = [
        dict(source=source, sha256=digest(source))
        for source in ("</pre><script>bad()</script>", "assert True", "assert False")
    ]
    for i, r in enumerate(b["results"]):
        r.update(execution={}, challenge={}, screening=[])
        if not r["ok"] and i != 67:
            continue
        if i == 67:
            r.update(diagnosis="test_failed", outcome="问题未修复")
        control = digest(("control", i))
        challenge = dict(
            control=control,
            strategy="reinterpret" if r["repaired"] else None,
            category="independent" if r["repaired"] else None,
            rounds=[],
        )
        r["challenge"] = challenge
        rounds = []
        for n in range(1 + r["repaired"]):
            patch = r["patch"] if r["ok"] and n == r["repaired"] else digest(("lost", i, n))
            selected = int(i == 3)
            hashes = [patch, digest(("rejected", i, n))]
            results = [["pass"] * 3, baseline]
            if selected:
                hashes.reverse()
                results.reverse()
            rounds.append(dict(hashes=hashes, results=results, static=0, selected=selected))
            candidates = [dict(state="viable", risk=0, signals=[]) for _ in range(2)]
            r["screening"].append(dict(selected=0, candidates=candidates, reason="primary"))
            mutant = None
            if i in (3, 67):
                mutant = dict(
                    kind="condition",
                    hash=digest(("mutant", i)),
                    results=baseline if selected else ["pass"] * 3,
                    outcome="killed" if selected else "survived",
                )
            challenge["rounds"].append(
                dict(
                    observed=[digest("changed") if selected else control, control],
                    differential=["drift" if selected else "equal", "equal"],
                    mutant=mutant,
                )
            )
        r["execution"] = dict(baseline=baseline, rounds=rounds, probes=probes)
    b["execution"] = trial.prior.report.execution_summary(b["results"])
    b["challenge"] = trial.prior.report.challenge_summary(b["results"])
    b.update(trial.base.totals(b["results"]))
    return b


@pytest.fixture
def exports(monkeypatch):
    a = run("budget-v3", range(67), {99})
    b = run("semantic-v5", range(65), {99})
    c = run("screen-v6", set(range(59)) | set(range(69, 74)), {97})
    old = run(trial.v7.PROFILE, range(69), {99})
    history = dict(
        v58_first=summary(a),
        v59_first=summary(b),
        old_first=summary(c),
        new_first=summary(old),
        results=[],
    )
    notes = []
    for i, r in enumerate(old["results"]):
        history["results"].append(
            dict(
                id=r["id"],
                v58_first=trial.v6.summarize(a["results"][i]),
                v59_first=trial.v6.summarize(b["results"][i]),
                old=trial.v6.summarize(c["results"][i]),
                new=trial.v6.summarize(r),
                transition=trial.prior.transition(c["results"][i], r),
            )
        )
        if not r["ok"]:
            notes.append(
                dict(
                    id=r["id"],
                    group="regression" if i < 74 else "unavailable" if i == 99 else "other",
                    category='类别 "1" <tag>',
                    observation=f"观察 <img src=x> {i}",
                    hypothesis="假设 </script><script>bad()</script>",
                    action="改进",
                )
            )
    monkeypatch.setattr(trial.prior.report, "PIN", old["manifest_sha256"])
    monkeypatch.setattr(trial, "HISTORY_PIN", trial.v6.fingerprint(history))
    monkeypatch.setattr(trial, "OLD_PIN", trial.v6.fingerprint([old]))
    return history, [old], [new_run()], list(reversed(notes))


def test_first_only_and_availability(exports):
    history, old, new, notes = exports
    data = trial.compare(history, old, new, diagnostics=notes)
    assert data["versions"] == ["1.1.61", "1.1.62"]
    assert [data[k]["delivered"] for k in ("v58_first", "v59_first", "v60_first")] == [67, 65, 64]
    pair = data["paired"]
    assert (pair["old_delivered"], pair["new_delivered"], pair["delta"]) == (69, 70, 1)
    assert pair["measurable"] == 97 and pair["unavailable_delta"] == 0
    assert pair["transitions"] == dict(
        gained=2, regressed=1, both_passed=67, both_failed=27, unavailable=3
    )
    assert sum(p["delta"] for p in data["projects"].values()) == 1
    for group, n, recovered, gain in [
        ("regression", 5, 69, 1),
        ("unavailable", 1, 99, 0),
        ("other", 25, 74, 1),
    ]:
        stats = data["groups"][group]
        assert stats["planned"] == n and stats["gained"] == gain
        assert stats["delivered_ids"] == [case(recovered)["id"]]
    assert data["results"][97]["diagnostic"]["group"] == "other"
    assert data["results"][99]["transition"] == data["results"][68]["transition"] == "unavailable"
    for key in trial.base.METRICS:
        assert data["usage_delta"][key] == sum(
            r["new"]["total_usage"][key] - r["old"]["total_usage"][key] for r in data["results"]
        )
    for key in ("execution", "challenge"):
        assert data["new_first"][key] == new[0][key]
    assert data["new_first"]["challenge"] == dict(
        mutants=2, killed=1, comparisons=144, drift=1, branch_swaps=1, repairs=1
    )
    assert data["results"][3]["challenge_counts"]["branch_swaps"] == 1


@pytest.mark.parametrize(
    "change",
    [
        lambda h, a, b, d: h["results"][0]["new"].update(ok=False),
        lambda h, a, b, d: a[0].update(delivered=100),
        lambda h, a, b, d: b.append(b[0]),
        lambda h, a, b, d: b[0].update(label="retry"),
        lambda h, a, b, d: b[0].update(parent_report_sha256=a[0]["report_sha256"]),
        lambda h, a, b, d: b[0].update(report_sha256=h["v59_first"]["report_sha256"]),
        lambda h, a, b, d: b[0].update(model="other"),
        lambda h, a, b, d: b[0].update(profile="execute-v7"),
        lambda h, a, b, d: b[0].update(index_policy="classic_v1"),
        lambda h, a, b, d: b[0]["results"].reverse(),
        lambda h, a, b, d: b[0]["results"][1].update(question="changed"),
        lambda h, a, b, d: b[0]["results"][1].update(keep=["other.py::node"]),
        lambda h, a, b, d: b[0]["results"][1].update(task=h["results"][1]["v59_first"]["task"]),
        lambda h, a, b, d: b[0]["results"][2].update(archive=a[0]["results"][2]["archive"]),
        lambda h, a, b, d: b[0]["results"][0]["budget"][2].update(effort="high"),
        lambda h, a, b, d: b[0]["results"][1].update(baseline_reproduced=False),
        lambda h, a, b, d: b[0].update(delivered=100),
        lambda h, a, b, d: b[0]["total_usage"].update(output_tokens=0),
        lambda h, a, b, d: b[0]["results"][1]["usage"].update(output_tokens=0),
        lambda h, a, b, d: b[0]["execution"].update(result_swaps=True),
        lambda h, a, b, d: b[0]["challenge"].update(drift=99),
        lambda h, a, b, d: b[0]["results"][1].update(challenge=[]),
        lambda h, a, b, d: b[0]["results"][1].update(execution={}),
        lambda h, a, b, d: b[0]["results"][1]["execution"]["probes"][0].update(source="altered"),
        lambda h, a, b, d: b[0]["results"][1]["execution"]["rounds"][0].update(selected=1),
        lambda h, a, b, d: b[0]["results"][3]["challenge"]["rounds"][0]["mutant"].update(
            outcome="survived"
        ),
        lambda h, a, b, d: b[0]["results"][2]["challenge"].update(strategy="trace"),
        lambda h, a, b, d: d.pop(),
        lambda h, a, b, d: d[0].update(group="other"),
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


def proof_archive(new, path, *, wrong=False, tampered=False):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("scores.json", json.dumps(new))
        for row in new[0]["results"]:
            prefix = f"first/{row['id']}/"
            receipt = trial.base.select(row, ("id", "task", "ok"))
            checks = []
            for t in row["execution"].get("rounds", []):
                patch = t["hashes"][1 - t["selected"] if wrong else t["selected"]]
                state = "passed" if patch == row.get("patch") else "independent"
                checks.append(dict(patch=patch, state=state))
            receipt["candidate_checks"] = checks
            z.writestr(prefix + "report.json", json.dumps(receipt))
            z.writestr(prefix + "execution.json", json.dumps(row["execution"]))
            z.writestr(prefix + "challenge.json", json.dumps({} if tampered else row["challenge"]))


def test_offline_publish_and_preserve_previous_outputs(exports, tmp_path):
    paths = [tmp_path / (s + ".json") for s in ("history", "old", "new", "notes")]
    for path, value in zip(paths, exports, strict=True):
        path.write_text(json.dumps(value, sort_keys=True), encoding="utf-8")
    history, old, new, notes = paths
    out = tmp_path / "v1.1.62-Comparison"
    proof = tmp_path / "evidence.zip"
    proof_archive(exports[2], proof)
    data = trial.publish(history, old, new, out, diagnostics=notes, evidence=proof)
    raw = (tmp_path / "v1.1.62-Comparison.json").read_bytes()
    page = (tmp_path / "v1.1.62-Comparison.html").read_text(encoding="utf-8")
    assert json.loads(raw) == data
    assert data["probe_grades"]["swaps"] == data["probe_grades"]["swap_passed"] == 1
    assert data["probe_grades"]["green_failed"] == 2
    assert data["results"][2]["grades"] == ["independent", "passed"]
    assert page.count("<article ") == 100
    assert page.count("<h3>待验证假设") == page.count("<h3>改进措施") == 31
    for group, n in (("regression", 5), ("unavailable", 1), ("other", 25)):
        assert page.count(f'data-cohort="{group}" data-category=') == n
    assert "非独立盲测" in page and "补测不回填" in page and "default-src 'none'" in page
    assert "执行换选" in page and "上游通过" in page and "检出变异" in page
    assert "条件反转变异：检出" in page and "条件反转变异：未检出" in page
    assert "修正策略：重新解读接口约定" in page and "兼容差分　A：偏差" in page
    assert "&lt;script&gt;bad()" in page and "&quot;1&quot;" in page
    assert "<img src=x>" not in page and "<script>bad()" not in page
    with pytest.raises(ValueError, match="replace input"):
        trial.publish(history, old, new, notes.with_suffix(""), diagnostics=notes)
    proof_archive(exports[2], proof, wrong=True)
    with pytest.raises(ValueError, match="grade not bound"):
        trial.publish(history, old, new, out, diagnostics=notes, evidence=proof)
    proof_archive(exports[2], proof, tampered=True)
    with pytest.raises(ValueError, match="mismatched challenge file"):
        trial.publish(history, old, new, out, diagnostics=notes, evidence=proof)
    notes.write_text('[{"id":1,"id":2}]', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate JSON field"):
        trial.publish(history, old, new, out, diagnostics=notes)
    assert raw == (tmp_path / "v1.1.62-Comparison.json").read_bytes()
    assert page == (tmp_path / "v1.1.62-Comparison.html").read_text(encoding="utf-8")


def test_quality_excludes_ungraded_mutants_and_does_not_backfill_repairs():
    first = dict(selected=1, results=[["error"] * 3, ["pass"] * 3])
    event = dict(differential=["unknown", "equal"], mutant=dict(outcome="killed"))
    row = dict(
        new=dict(ok=True),
        grades=["independent", "passed", None],
        challenge=dict(strategy="reinterpret", rounds=[event, dict(event, mutant=None), event]),
        execution=dict(rounds=[first] * 3),
    )
    quality = trial.signal_quality([row])
    assert quality["signals"] == dict(
        control_equal=dict(graded=2, passed=1, green_failed=1),
        mutant_killed=dict(graded=1, passed=0, green_failed=1),
    )
    assert quality["strategies"] == dict(reinterpret=dict(attempts=1, delivered=1))
    assert "1/1" in trial.quality_panel(dict(signal_quality=quality))


def test_delivery_replay_keeps_initial_success_separate():
    digest = "b" * 64
    item = dict(
        ok=False, behavior_passed=False, stage="verification", failure="independent", patch=digest
    )
    evidence = dict(**item, candidate_checks=[dict(state="passed", patch=digest)])
    assert trial.check_failed_replay(item, evidence, digest) == "independent"
    for edit in (
        dict(stage="failed"),
        dict(failure="upstream"),
        dict(ok=True),
        dict(candidate_checks=[]),
        dict(patch="a" * 64),
    ):
        with pytest.raises(ValueError, match="inconsistent success receipt"):
            trial.check_failed_replay(item, evidence | edit, digest)
    with pytest.raises(ValueError):
        trial.check_failed_replay(item, evidence, "a" * 64)
