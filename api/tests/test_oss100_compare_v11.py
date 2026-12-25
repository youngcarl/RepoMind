"""Synthetic, fully local first-run receipts and policy choices."""

import json
import zipfile
from collections import Counter
from copy import deepcopy

import pytest
from repomind import policy_rank

from api.tests import test_oss100_compare_v10 as fixtures
from api.tests.test_oss100_compare import digest
from api.tests.test_oss100_compare_v7 import run
from scripts import oss100_compare_v11 as trial


def summaries(batch):
    rows = batch["results"]
    batch.update(trial.base.totals(rows))
    batch["first_edit_deliveries"] = sum(r["ok"] and not r["repaired"] for r in rows)
    batch["trace_counts"] = dict(Counter(e["status"] for r in rows for e in r["budget"]))
    for k in ("execution", "contract", "challenge", "judge", "policy"):
        if k in rows[0]:
            batch[k] = getattr(trial.report, k + "_summary")(rows)


def history64(mp):
    archive, left, right, notes = fixtures.exports.__wrapped__(mp)
    rows = right[0]["results"]
    extra = {70, 71, 72, 73, 76, 77}
    replacement = run(trial.v10.PROFILE, extra, set())
    for i in {4, 5, 68, *extra}:
        r = rows[i] = replacement["results"][i]
        if r["ok"]:
            for k in ("execution", "screening", "challenge", "contract", "judge"):
                r[k] = deepcopy(rows[1][k])
            r["execution"]["rounds"][0]["hashes"][0] = r["patch"]
        else:
            r.update(execution={}, screening=[], challenge={}, contract={}, judge={})
    for i, r in enumerate(rows):
        if "task" in r:
            r["task"] = digest(("v64", i))[:32]
        if r["ok"]:
            r["archive"] = digest(("v64", i, "zip"))
    summaries(right[0])
    history = trial.v10.compare(archive, left, right, diagnostics=notes)
    for item, r in zip(history["results"], rows, strict=True):
        item["grades"] = [
            "passed" if t["hashes"][t["selected"]] == r.get("patch") else "independent"
            for t in r["execution"].get("rounds", ())
        ]
    history["probe_grades"] = dict(graded=76, green=76, green_failed=2)
    history["new_signals"] = trial.v9.audit_signals(
        history["results"], history["probe_grades"], "new_misses"
    )
    history["extra_signals"] = trial.v9.extra_signals(history["results"], history["new_signals"])
    trial.v10.judge_quality(history)
    diagnostics = [
        dict(
            notes[0],
            id=r["id"],
            group="unavailable" if i == 98 else "regression" if i in (4, 5) else "other",
        )
        for i, r in enumerate(rows)
        if not r["ok"]
    ]
    return history, right, diagnostics


def new_batch():
    batch = fixtures.judge_run()
    batch.update(profile=trial.PROFILE, report_sha256=digest(trial.PROFILE))
    scripts = [
        "from demo import limit\nassert limit(4)==1",
        "from demo import dispatch\nassert dispatch(7)==8",
        "from demo import decode\nassert decode('One')==1",
    ]
    for i, r in enumerate(batch["results"]):
        r.update(profile=trial.PROFILE, policy={})
        for e in r["budget"]:
            if e["stage"] == "plan":
                e["limit"] = 6000
        if not r["execution"]:
            continue
        base = ["pass", "assertion", "assertion"]
        sources = [
            p["source"] for k in ("execution", "contract", "judge") for p in r[k]["probes"]
        ] + scripts
        baseline = sum((r[k]["baseline"] for k in ("execution", "contract", "judge")), []) + base
        weights = policy_rank.weights(
            sources, baseline, r["judge"]["repeat"] + base, r["judge"]["evidence"]
        )
        r["policy"] = dict(
            probes=[dict(source=s, sha256=digest(s)) for s in scripts],
            baseline=base,
            repeat=base[:],
            weights=weights,
            rounds=[],
        )
        for n, turn in enumerate(r["execution"]["rounds"]):
            extra = [["pass"] * 3 for _ in range(2)]
            if i in (3, 4):
                extra[0] = ["assertion", "pass", "assertion"]
            elif i == 6:
                extra[0][1] = "exception"
            elif i == 7:
                extra[0][2] = "invalid"
            results = [
                sum(
                    (r[k]["rounds"][n]["results"][j] for k in ("execution", "contract", "judge")),
                    [],
                )
                + extra[j]
                for j in range(2)
            ]
            prior = turn["selected"]
            selected, reason = policy_rank.decide(
                results,
                weights,
                baseline,
                turn["static"],
                prior,
                r["challenge"]["rounds"][n]["differential"],
            )
            if selected != prior:
                turn["hashes"].reverse()
                for k in ("execution", "contract", "judge"):
                    r[k]["rounds"][n]["selected"] = selected
            r["policy"]["rounds"].append(
                dict(results=extra, prior=prior, selected=selected, reason=reason)
            )
    summaries(batch)
    return batch


@pytest.fixture(scope="module")
def batches():
    with pytest.MonkeyPatch.context() as mp:
        history, old, notes = history64(mp)
    return history, old, [new_batch()], notes


@pytest.fixture
def exports(monkeypatch, batches):
    history, old, new, notes = deepcopy(batches)
    monkeypatch.setattr(trial.report, "PIN", old[0]["manifest_sha256"])
    monkeypatch.setattr(trial, "HISTORY_PIN", trial.v6.fingerprint(history))
    monkeypatch.setattr(trial, "OLD_PIN", trial.v6.fingerprint(old))
    return history, old, new, notes


def publish(folder, exports, tamper=None):
    paths = []
    for i, data in enumerate(exports):
        p = folder / f"{i}.json"
        p.write_text(json.dumps(data), encoding="utf8")
        paths.append(p)
    proof = folder / "new.zip"
    fixtures.proof(proof, exports[2], tamper)
    with zipfile.ZipFile(proof, "a", zipfile.ZIP_DEFLATED) as z:
        for i, row in enumerate(exports[2][0]["results"]):
            if i == 3 and tamper == "missing_policy":
                continue
            trace = None if i == 3 and tamper == "policy" else row["policy"]
            z.writestr(f"first/{row['id']}/policy.json", json.dumps(trace))
    return trial.publish(*paths[:3], folder / "report", diagnostics=paths[3], evidence=proof)


def test_policy_comparison(exports, tmp_path):
    data = publish(tmp_path, exports)
    assert data == trial.prior.read(tmp_path / "report.json")
    assert data["versions"] == ["1.1.64", "1.1.65"]
    assert data["paired"]["measurable"] == 98
    assert data["paired"]["transitions"]["regressed"] == 6
    assert data["paired"]["transitions"]["gained"] == 2
    assert {k: g["planned"] for k, g in data["groups"].items()} == trial.COUNTS
    assert data["old_first"]["delivered"] == 74
    assert data["new_first"]["delivered"] == 70
    assert data["new_signals"]["not_green_passed"] == 1
    policy = data["policy_signals"]
    assert policy["swaps"] == dict(graded=1, passed=1, independent=0, upstream=0, ungraded=0)
    assert data["results"][4]["policy_swaps"] == [1]
    assert data["results"][6]["policy_red"] == [1]
    assert policy["seven_green"]["extra_red"]["passed"] == 1
    assert policy["seven_green"]["extra_unknown"]["passed"] == 1
    assert policy["channels"]["alternate"]["red_passed"] == 1
    assert policy["channels"]["roundtrip"]["unknown"] == 1
    page = (tmp_path / "report.html").read_text("utf8")
    assert page.count("<article ") == 100 and page.count("待验证假设") == 26
    assert "非独立盲测" in page and "补测不回填" in page
    assert "不要求十项全绿" in page and "<script>bad()" not in page


@pytest.mark.parametrize(
    "alter",
    [
        lambda h, a, b, d: h.update(results=[]),
        lambda h, a, b, d: a[0].update(label="retry"),
        lambda h, a, b, d: b.append(b[0]),
        lambda h, a, b, d: b[0].update(profile=trial.v10.PROFILE),
        lambda h, a, b, d: b[0].update(model="other"),
        lambda h, a, b, d: b[0].update(report_sha256=h["old_first"]["report_sha256"]),
        lambda h, a, b, d: b[0]["results"][1].update(task=h["results"][1]["v62_first"]["task"]),
        lambda h, a, b, d: b[0]["results"][1].update(task=h["results"][1]["old"]["task"]),
        lambda h, a, b, d: b[0]["results"][1].update(task=a[0]["results"][1]["task"]),
        lambda h, a, b, d: b[0]["results"][1].update(archive=a[0]["results"][1]["archive"]),
        lambda h, a, b, d: b[0]["results"][1]["budget"][1].update(limit=4000),
        lambda h, a, b, d: b[0]["results"][1].update(policy={}),
        lambda h, a, b, d: b[0]["results"][1]["policy"]["probes"][0].update(source="changed"),
        lambda h, a, b, d: b[0]["results"][1]["policy"]["rounds"][0].update(prior=1),
        lambda h, a, b, d: b[0]["results"][1]["policy"]["rounds"][0].update(reason="other"),
        lambda h, a, b, d: b[0]["results"][4]["policy"]["rounds"][0].update(selected=0),
        lambda h, a, b, d: b[0]["results"][1]["policy"]["weights"].__setitem__(0, 99),
        lambda h, a, b, d: b[0]["policy"].update(swaps=True),
        lambda h, a, b, d: d.pop(),
        lambda h, a, b, d: d[0].update(group="other"),
    ],
)
def test_reject_bad_records(exports, alter):
    alter(*exports)
    with pytest.raises(ValueError):
        trial.compare(*exports[:3], diagnostics=exports[3])


@pytest.mark.parametrize("kind", ["missing_policy", "policy", "judge", "archive", "loser", "patch"])
def test_require_proof(exports, tmp_path, kind):
    with pytest.raises(ValueError):
        publish(tmp_path, exports, kind)
    assert not (tmp_path / "report.json").exists() and not (tmp_path / "report.html").exists()


def test_interrupted_submission_preserves_baseline_but_not_delivery():
    row = deepcopy(run(trial.PROFILE, set(), set())["results"][0])
    for key in trial.base.ANCHORS:
        if key != "base":
            row.pop(key, None)
    row.update(
        ok=False,
        status="unavailable",
        stage="retrieval",
        failure="ReadError",
        outcome="测量异常",
        baseline_reproduced=True,
        behavior_passed=False,
        repaired=False,
        budget=row["budget"][:1],
        usage={k: 0 for k in trial.base.METRICS},
    )
    trial.prior.validate_row(row, set(), set())
    for invalid in (
        dict(patch=digest("x")),
        dict(status="failed"),
        dict(failure="test_failed"),
        dict(base=""),
        dict(profile="judge-v10"),
        dict(behavior_passed=True),
    ):
        with pytest.raises(ValueError):
            trial.prior.validate_row(row | invalid, set(), set())
