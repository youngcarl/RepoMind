"""Synthetic paired runs, traces and receipts; no network or model."""

import json
import zipfile
from collections import Counter
from copy import deepcopy

import pytest
from repomind import test_judge

from api.tests import test_oss100_compare_v9 as v9
from api.tests.test_oss100_compare import digest
from api.tests.test_oss100_compare_v7 import run, summary
from scripts import oss100_compare_v10 as trial


def old_run():
    batch = v9.fixture_new()
    fallback = run(trial.v9.PROFILE, {70, 71}, set())
    rows = batch["results"]
    for i in (68, 70, 71):
        r = rows[i] = fallback["results"][i]
        if r["ok"]:
            for k in ("execution", "screening", "challenge", "contract"):
                r[k] = deepcopy(rows[1][k])
            r["execution"]["rounds"][0]["hashes"][0] = r["patch"]
        else:
            r.update(execution={}, screening=[], challenge={}, contract={})
    for i, r in enumerate(rows):
        if "task" in r:
            r["task"] = digest(("old", i))[:32]
        if r["ok"]:
            r["archive"] = digest(("old", i, "zip"))
    batch.update(trial.base.totals(rows))
    batch.update(
        trace_counts=dict(Counter(e["status"] for r in rows for e in r["budget"])),
        first_edit_deliveries=sum(r["ok"] and not r["repaired"] for r in rows),
        execution=trial.report.execution_summary(rows),
        challenge=trial.report.challenge_summary(rows),
        contract=trial.report.contract_summary(rows),
    )
    return batch


def judge_run():
    b = v9.fixture_new()
    b.update(profile=trial.PROFILE, report_sha256=digest(trial.PROFILE))
    for i, r in enumerate(b["results"]):
        r.update(profile=trial.PROFILE, judge={})
        if not r["execution"]:
            continue
        src = [
            "from demo import parse\nassert parse(1) == 2",
            "from demo import parse\nassert parse(0) == 0",
        ]
        probes = [dict(source=p, sha256=digest(p)) for p in src]
        evidence = [
            dict(
                kind="example",
                path="src/demo.py",
                start=2,
                end=6,
                sha256=digest(("src", i)),
                symbols=[],
            )
        ]
        baseline = ["pass", "pass"]  # trusted evidence of preservation, not a speculative red
        sources = [p["source"] for key in ("execution", "contract") for p in r[key]["probes"]] + src
        base = r["execution"]["baseline"] + r["contract"]["baseline"] + baseline
        weights = test_judge.scores(sources, base, base, evidence)
        rounds = []
        for n, turn in enumerate(r["execution"]["rounds"]):
            result = ["pass", "pass"]
            if i == 2 and n == 0:
                result[0] = "assertion"
            if i == 12:
                result[1] = "invalid"
            rounds.append(
                dict(
                    results=[result[:], result[:]],
                    prior=turn["selected"],
                    selected=turn["selected"],
                )
            )
        r["judge"] = dict(
            evidence=evidence,
            snapshot=digest(("legacy", i)),
            probes=probes,
            baseline=baseline,
            repeat=base,
            scores=weights,
            rounds=rounds,
        )
    b["judge"] = trial.report.judge_summary(b["results"])
    return b


@pytest.fixture
def exports(monkeypatch):
    old = old_run()
    past = {
        "v58_first": run("budget-v3", range(67), set()),
        "v59_first": run("semantic-v5", range(65), set()),
        "v60_first": run("screen-v6", range(64), set()),
        "v61_first": run(trial.v7.PROFILE, range(69), set()),
        "old": run(trial.v8.PROFILE, set(range(65)) | {67, 68, 73, 74, 76}, set()),
    }
    history = dict(
        new_first=summary(old), results=[], probe_grades=dict(graded=74, green=74, green_failed=2)
    )
    for k, b in past.items():
        history["old_first" if k == "old" else k] = summary(b)
    notes = []
    for i, r in enumerate(old["results"]):
        h = {k: trial.v6.summarize(b["results"][i]) for k, b in past.items()}
        grades = [
            "passed" if t["hashes"][t["selected"]] == r.get("patch") else "independent"
            for t in r["execution"].get("rounds", [])
        ]
        h.update(
            id=r["id"],
            grades=grades,
            execution=r["execution"],
            contract=r["contract"],
            new=trial.v6.summarize(r),
            transition=trial.prior.transition(h["old"], r),
        )
        history["results"].append(h)
        if not r["ok"]:
            group = "unavailable" if i == 98 else "regression" if i in (67, 68, 73, 76) else "other"
            notes.append(
                dict(
                    id=r["id"],
                    group=group,
                    category='格式 "x" <tag>',
                    observation="命中 <img>",
                    hypothesis="未证实 </script><script>bad()</script>",
                    action="新增验证",
                )
            )
    history["new_signals"] = trial.v9.audit_signals(
        history["results"], history["probe_grades"], "new_misses"
    )
    history["extra_signals"] = trial.v9.extra_signals(history["results"], history["new_signals"])
    monkeypatch.setattr(trial.report, "PIN", old["manifest_sha256"])
    monkeypatch.setattr(trial, "HISTORY_PIN", trial.v6.fingerprint(history))
    monkeypatch.setattr(trial, "OLD_PIN", trial.v6.fingerprint([old]))
    return history, [old], [judge_run()], list(reversed(notes))


def proof(path, new, tamper=None):
    v9.proof(path, new, tamper)
    with zipfile.ZipFile(path, "a", zipfile.ZIP_DEFLATED) as z:
        for i, r in enumerate(new[0]["results"]):
            if i == 3 and tamper == "missing":
                continue
            record = r["judge"]
            if i == 3 and tamper == "judge":
                record = {}
            z.writestr(f"first/{r['id']}/judge.json", json.dumps(record))


def publish(folder, exports, tamper=None):
    files = []
    for i, b in enumerate(exports):
        p = folder / f"input-{i}.json"
        p.write_text(json.dumps(b), encoding="utf8")
        files.append(p)
    evidence = folder / "new.zip"
    proof(evidence, exports[2], tamper)
    return trial.publish(*files[:3], folder / "report", diagnostics=files[3], evidence=evidence)


def test_paired_results_and_signals(tmp_path, exports):
    data = publish(tmp_path, exports)
    assert data == trial.prior.read(tmp_path / "report.json")
    assert data["versions"] == ["1.1.63", "1.1.64"]
    assert data["paired"]["measurable"] == 98
    assert data["paired"]["transitions"]["regressed"] == 2
    assert {k: s["planned"] for k, s in data["groups"].items()} == trial.COUNTS
    assert data["old_signals"]["green_failed"] == data["new_signals"]["green_failed"] == 2
    assert data["old_extra_signals"]["five_green"]["independent"] == 1
    assert data["extra_signals"]["five_green"]["independent"] == 1
    assert data["judge_signals"]["extra_red"]["independent"] == 1
    assert data["judge_signals"]["extra_unknown"]["passed"] == 1
    assert data["judge_signals"]["seven_green"]["independent"] == 0
    assert data["results"][2]["old_five"] == data["results"][2]["new_five"] == [1]
    assert data["results"][2]["new_seven"] == []
    assert data["trust"]["slots"][5]["red"] == 1
    assert data["trust"]["sources"] == dict(example=71)
    assert data["trust"]["snapshots"] == 71
    bands = data["trust"]["bands"]
    assert bands["trusted"]["probes"] == data["new_first"]["judge"]["trusted"]
    assert sum(b["probes"] for b in bands.values()) == 71 * 7
    assert sum(b["green"] + b["red"] + b["unknown"] for b in bands.values()) == 72 * 7
    assert data["trust"]["swaps"]["graded"] == 0
    page = (tmp_path / "report.html").read_text("utf8")
    assert page.count("<article ") == 100
    assert page.count("待验证假设") == 28
    assert "非独立盲测" in page and "补测不回填" in page and "<script>bad()" not in page
    assert "src/demo.py:2–6" in page and "七项全绿" in page


def test_judge_swap_tracks_only_the_winning_digest(exports, tmp_path):
    batch = exports[2][0]
    row = batch["results"][4]
    # The legacy sort picks A. A fails a stable, trusted preservation check; the judge
    # chooses B, although B misses an untrusted probe from the original three.
    turn = row["execution"]["rounds"][0]
    turn["hashes"].reverse()
    turn["selected"] = 1
    row["contract"]["rounds"][0]["selected"] = 1
    choice = row["judge"]["rounds"][0]
    choice["results"][0][0] = "assertion"
    choice["selected"] = 1
    for part in ("execution", "challenge", "contract", "judge"):
        batch[part] = getattr(trial.report, part + "_summary")(batch["results"])
    data = publish(tmp_path, exports)
    assert data["results"][4]["grades"] == ["passed"]
    assert data["new_signals"]["not_green_passed"] == 1
    assert data["trust"]["swaps"] == dict(graded=1, passed=1, independent=0, upstream=0, ungraded=0)


def test_absent_or_ungraded_rounds_not_failed(exports, tmp_path):
    data = publish(tmp_path, exports)
    row = data["results"][2]
    row["grades"] = ["passed", "unavailable"]
    data["results"] = [row]
    data["extra_signals"]["five_green"] = dict(graded=1, passed=1, independent=0, upstream=0)
    data["new_first"]["judge"] = trial.report.judge_summary([row])
    trial.judge_quality(data)
    assert data["trust"]["slots"][5]["red_passed"] == 1
    assert data["trust"]["slots"][5]["green"] == 0
    assert row["new_five"] == row["new_seven"] == []
    assert data["judge_signals"]["extra_red"]["passed"] == 1


@pytest.mark.parametrize(
    "tamper",
    [
        lambda h, a, b, d: h.update(results=[]),
        lambda h, a, b, d: a[0].update(label="retry"),
        lambda h, a, b, d: b.append(b[0]),
        lambda h, a, b, d: b[0].update(profile=trial.v9.PROFILE),
        lambda h, a, b, d: b[0].update(model="unknown"),
        lambda h, a, b, d: b[0].update(index_policy="classic"),
        lambda h, a, b, d: b[0].update(report_sha256=h["v58_first"]["report_sha256"]),
        lambda h, a, b, d: b[0]["results"][1].update(task=h["results"][1]["old"]["task"]),
        lambda h, a, b, d: b[0]["results"][1].update(task=h["results"][1]["v61_first"]["task"]),
        lambda h, a, b, d: b[0]["results"][1].update(task=a[0]["results"][1]["task"]),
        lambda h, a, b, d: b[0]["results"][1].update(archive=a[0]["results"][1]["archive"]),
        lambda h, a, b, d: b[0]["results"][1].update(question="new issue"),
        lambda h, a, b, d: b[0]["results"][1].update(judge={}),
        lambda h, a, b, d: b[0]["results"][1]["judge"]["probes"][1].update(source="new source"),
        lambda h, a, b, d: b[0]["results"][1]["judge"]["rounds"][0].update(prior=1),
        lambda h, a, b, d: b[0]["results"][1]["judge"]["rounds"][0].update(selected=1),
        lambda h, a, b, d: b[0]["results"][1]["judge"]["scores"].__setitem__(0, 99),
        lambda h, a, b, d: b[0]["judge"].update(trusted=True),
        lambda h, a, b, d: d.pop(),
        lambda h, a, b, d: d[0].update(group="other"),
        lambda h, a, b, d: d[1].update(id=d[0]["id"]),
    ],
)
def test_reject_mixed_inputs(exports, tamper):
    tamper(*exports)
    with pytest.raises(ValueError):
        trial.compare(*exports[:3], diagnostics=exports[3])


@pytest.mark.parametrize(
    "tamper",
    [
        "loser",
        "screening",
        "execution",
        "budget",
        "contract",
        "challenge",
        "patch",
        "archive",
        "judge",
        "missing",
    ],
)
def test_no_publication_with_unbound_receipts(tmp_path, exports, tamper):
    with pytest.raises(ValueError):
        publish(tmp_path, exports, tamper)
    assert not (tmp_path / "report.json").exists()
    assert not (tmp_path / "report.html").exists()
