"""Synthetic first runs and offline receipts; no network or model."""

import json
import zipfile
from copy import deepcopy

import pytest

from api.tests import test_oss100_compare_v11 as fixtures
from api.tests.test_oss100_compare import digest
from api.tests.test_oss100_compare_v7 import run
from scripts import oss100_compare_v12 as trial


def history65(mp):
    history, old, new, notes = fixtures.exports.__wrapped__(mp, fixtures.batches.__wrapped__())
    batch = new[0]
    rows = batch["results"]
    fallback = run(trial.v11.PROFILE, set(), {70, 71, 72, 73})
    for i in (68, 70, 71, 72, 73):
        r = rows[i] = fallback["results"][i]
        r.update(screening=[], execution={}, contract={}, challenge={}, judge={}, policy={})
        if i == 68:
            r["budget"][1]["limit"] = 6000
        if i in (70, 71):
            r.update(
                stage="retrieval",
                failure="ReadError",
                baseline_reproduced=True,
                base=digest(("base", i)),
                locator_usage=deepcopy(rows[0]["locator_usage"]),
                budget=deepcopy(rows[0]["budget"][:1]),
            )
            r["outcome"] = trial.base.classify(r, "unavailable")
    for i, r in enumerate(rows):
        if "task" in r:
            r["task"] = digest(("v65", i))[:32]
        if r["ok"]:
            r["archive"] = digest(("v65", i, "zip"))
    fixtures.summaries(batch)
    data = trial.v11.compare(history, old, new, diagnostics=notes)
    for item, r in zip(data["results"], rows, strict=True):
        item["grades"] = [
            "passed" if t["hashes"][t["selected"]] == r.get("patch") else "independent"
            for t in r["execution"].get("rounds", ())
        ]
    data["probe_grades"] = dict(graded=72, green=71, green_failed=2, not_green_passed=1)
    data["new_signals"] = trial.v11.v9.audit_signals(
        data["results"], data["probe_grades"], "new_misses"
    )
    data["extra_signals"] = trial.v11.v9.extra_signals(data["results"], data["new_signals"])
    trial.v11.v10.judge_quality(data)
    trial.v11.policy_quality(data)
    diagnosis = [
        dict(notes[0], id=r["id"], group="regression" if i in (76, 77) else "other")
        for i, r in enumerate(rows)
        if r["status"] == "failed"
    ]
    return data, new, diagnosis


def batch66():
    batch = fixtures.new_batch()
    batch.update(profile=trial.PROFILE, report_sha256=digest(trial.PROFILE))
    for i, r in enumerate(batch["results"]):
        r.update(profile=trial.PROFILE, critic={}, critic_budget=[])
        if not r["execution"]:
            continue
        available = i != 9
        r["critic_budget"] = [
            dict(
                stage="plan",
                limit=6000,
                effort="medium",
                input=200 if available else None,
                output=100 if available else None,
                status="complete" if available else "unconfirmed",
            )
        ]
        scripts = [f"from demo import {name}\nassert {name}(1) == 2" for name in trial.CHANNELS]
        raw = [dict(source=src, sha256=digest(src)) for src in scripts]
        base = ["pass"] * 4 if available else []
        critic = r["critic"] = dict(
            status="sealed" if available else "error",
            probes=raw if available else [],
            baseline=base,
            repeat=base[:],
            rounds=[],
            target=None,
        )
        for n, t in enumerate(r["execution"]["rounds"]):
            prior = t["selected"]
            checks = [base[:], base[:]] if available else [None, None]
            if i in (1, 4):
                checks[prior][:2] = ["assertion", "exception"]
            if i == 2 and n == 0:
                checks[prior][:2] = ["assertion", "assertion"]
                checks[1 - prior][0] = "invalid"
            if i == 7:
                checks[prior][2] = "assertion"
            if i == 12:
                checks[prior] = ["invalid"] * 4
            ten = [
                sum(
                    (
                        r[k]["rounds"][n]["results"][j]
                        for k in ("execution", "contract", "judge", "policy")
                    ),
                    [],
                )
                for j in range(2)
            ]
            protected = trial.critic_rank.loses(prior, ten, r["policy"]["weights"])
            chosen, reason = trial.critic_rank.decide(
                prior, base, critic["repeat"], checks, protected=protected
            )
            if chosen != prior:
                t["hashes"].reverse()
                for k in ("execution", "contract", "judge", "policy"):
                    r[k]["rounds"][n]["selected"] = chosen
            if n == 0:
                critic["target"] = t["hashes"][prior]
            critic["rounds"].append(
                dict(prior=prior, selected=chosen, reason=reason, results=checks)
            )
    fixtures.summaries(batch)
    batch["critic"] = trial.report.critic_summary(batch["results"])
    return batch


@pytest.fixture(scope="module")
def batches():
    with pytest.MonkeyPatch.context() as mp:
        history, old, notes = history65(mp)
    return history, old, [batch66()], notes


@pytest.fixture
def exports(monkeypatch, batches):
    history, old, new, notes = deepcopy(batches)
    monkeypatch.setattr(trial.report, "PIN", old[0]["manifest_sha256"])
    monkeypatch.setattr(trial, "HISTORY_PIN", trial.v6.fingerprint(history))
    monkeypatch.setattr(trial, "OLD_PIN", trial.v6.fingerprint(old))
    return history, old, new, notes


def publish(folder, exports, tamper=None):
    paths = []
    for index, doc in enumerate(exports):
        src = folder / f"input{index}.json"
        src.write_text(json.dumps(doc), encoding="utf8")
        paths.append(src)
    evidence = folder / "evidence.zip"
    fixtures.fixtures.proof(evidence, exports[2], tamper)
    with zipfile.ZipFile(evidence, "a", zipfile.ZIP_DEFLATED) as z:
        for i, r in enumerate(exports[2][0]["results"]):
            for key in ("policy", "critic", "critic_budget"):
                if i == 1 and tamper == "missing_" + key:
                    continue
                z.writestr(
                    f"first/{r['id']}/{key}.json",
                    json.dumps(None if i == 1 and key == tamper else r[key]),
                )
    return trial.publish(*paths[:3], folder / "report", diagnostics=paths[3], evidence=evidence)


def test_critic_and_missing_coverage(exports, tmp_path):
    data = publish(tmp_path, exports)
    assert data == trial.prior.read(tmp_path / "report.json")
    assert data["versions"] == ["1.1.65", "1.1.66"]
    assert data["groups"]["regression"]["planned"] == 2
    assert data["groups"]["other"]["planned"] == 23
    assert data["groups"]["unavailable"]["planned"] == 5
    assert sum("diagnostic" in r for r in data["results"]) == 25
    assert data["paired"]["measurable"] == 94
    assert data["paired"]["transitions"]["regressed"] == 0
    assert "task" not in data["results"][70]["old"]
    assert data["results"][70]["cohort"] == "unavailable"
    assert "diagnostic" not in data["results"][70]
    swaps = data["critic_signals"]["swaps"]
    assert swaps == dict(graded=1, passed=1, independent=0, upstream=0, ungraded=0)
    assert data["results"][1]["critic_swaps"] == [1]
    assert data["results"][1]["critic_strong"] == [1]
    assert data["results"][2]["critic_swaps"] == []
    winners = data["critic_signals"]["winners"]
    assert data["critic_signals"]["reasons"]["protected"]["passed"] == 1
    assert data["results"][4]["critic_swaps"] == []
    assert winners["strong"]["independent"] == 1
    assert winners["advisory"]["passed"] == 1
    assert winners["unknown"]["passed"] == 2
    assert data["critic_signals"]["channels"]["overreach"]["prior"] == 3
    assert data["critic_signals"]["channels"]["overreach"]["winner"] == 2
    assert data["critic_signals"]["channels"]["alternative"]["winner_passed"] == 1
    stats = data["new_first"]["critic"]
    assert stats["usage"] == dict(
        calls=71, reported_calls=70, input_tokens=14000, output_tokens=7000
    )
    for k in trial.base.METRICS:
        assert (
            data["usage_delta"][k]
            == stats["combined_usage"][k] - data["old_first"]["total_usage"][k]
        )
        assert data["usage_delta"][k] == data["primary_usage_delta"][k] + stats["usage"][k]
    html = (tmp_path / "report.html").read_text("utf8")
    assert html.count("待验证假设") == 25
    assert html.count("<article ") == 100
    assert "非独立盲测" in html and "补测不回填" in html and "<script>bad()" not in html


@pytest.mark.parametrize(
    "alter",
    [
        lambda h, a, b, d: h.update(results=[]),
        lambda h, a, b, d: a[0].update(label="retry"),
        lambda h, a, b, d: b.append(b[0]),
        lambda h, a, b, d: b[0].update(profile=trial.v11.PROFILE),
        lambda h, a, b, d: b[0].update(model="other"),
        lambda h, a, b, d: b[0].update(report_sha256=h["v63_first"]["report_sha256"]),
        lambda h, a, b, d: b[0]["results"][1].update(task=h["results"][1]["old"]["task"]),
        lambda h, a, b, d: b[0]["results"][1].update(task=a[0]["results"][1]["task"]),
        lambda h, a, b, d: b[0]["results"][1].update(archive=a[0]["results"][1]["archive"]),
        lambda h, a, b, d: b[0]["results"][1].update(critic={}),
        lambda h, a, b, d: b[0]["results"][1].update(critic_budget=[]),
        lambda h, a, b, d: b[0]["results"][1]["critic_budget"].append({}),
        lambda h, a, b, d: b[0]["results"][1]["critic_budget"][0].update(limit=4000),
        lambda h, a, b, d: b[0]["results"][1]["critic_budget"][0].update(input=True),
        lambda h, a, b, d: b[0]["results"][1]["critic"].update(target=b[0]["results"][1]["patch"]),
        lambda h, a, b, d: b[0]["results"][1]["critic"]["probes"][1].update(source="swapped"),
        lambda h, a, b, d: b[0]["results"][1]["critic"]["rounds"][0].update(reason="quiet"),
        lambda h, a, b, d: b[0]["results"][4]["critic"]["rounds"][0].update(reason="corroborated"),
        lambda h, a, b, d: b[0]["results"][1]["critic"]["rounds"][0].update(selected=0),
        lambda h, a, b, d: b[0]["critic"]["combined_usage"].update(input_tokens=0),
        lambda h, a, b, d: b[0]["critic"].update(swaps=True),
        lambda h, a, b, d: d.pop(),
        lambda h, a, b, d: d[0].update(id=h["results"][70]["id"]),
    ],
)
def test_reject_invalid_documents(exports, alter):
    alter(*exports)
    with pytest.raises(ValueError):
        trial.compare(*exports[:3], diagnostics=exports[3])


@pytest.mark.parametrize(
    "tamper",
    [
        "missing_critic",
        "missing_critic_budget",
        "critic",
        "critic_budget",
        "policy",
        "judge",
        "loser",
        "archive",
    ],
)
def test_evidence_must_match(exports, tmp_path, tamper):
    with pytest.raises(ValueError):
        publish(tmp_path, exports, tamper)
    assert not (tmp_path / "report.json").exists()
    assert not (tmp_path / "report.html").exists()


@pytest.mark.parametrize("error", ["ReadError", "ReadTimeout"])
def test_interrupted_read_for_both_profiles(exports, error):
    _, old, _, _ = exports
    row = deepcopy(old[0]["results"][70])
    row["failure"] = error
    trial.prior.validate_row(row, set(), set())
    row.update(profile=trial.PROFILE, critic={}, critic_budget=[])
    trial.prior.validate_row(row, set(), set())
    trial.verify_row(row)
    # Missing task cannot be upgraded into a measured failure or success.
    row["status"] = "failed"
    with pytest.raises(ValueError):
        trial.prior.validate_row(row, set(), set())
