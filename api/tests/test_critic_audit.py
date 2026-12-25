"""Synthetic v12 verifier tests. No model calls or execution of sealed programs."""

import json
import subprocess
import sys
import zipfile
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pytest

from api.tests.test_policy_report import example as policy_case
from scripts import oss100_report as report

PARTS = ("trace", "contract", "judge", "policy")
GREEN = ["pass"] * 4
ALERT = ["assertion", "exception", "pass", "pass"]


def receipt(stage="plan", limit=6000, **changes):
    return (
        dict(stage=stage, limit=limit, effort="medium", input=9, output=2, status="complete")
        | changes
    )


def usage(n):
    return dict(calls=n, reported_calls=n, input_tokens=9 * n, output_tokens=2 * n)


def case(status="sealed", *, protected=False):
    f = policy_case()
    f["row"].update(profile="critic-v12", usage=usage(2), locator_usage=usage(1))
    c = f["critic"] = dict(
        status=status, target="d" * 64, baseline=[], repeat=[], probes=[], rounds=[]
    )
    f["critic_budget"] = []
    reason = "unavailable"
    prior = chosen = 1
    results = [None, None]
    if status == "sealed":
        f["critic_budget"] = [receipt()]
        c.update(baseline=GREEN[:], repeat=GREEN[:])
        for fn in ("overreach", "omission", "alternative", "interaction"):
            src = f"from demo import {fn}\nassert {fn}(1)==2"
            c["probes"].append(dict(source=src, sha256=sha256(src.encode()).hexdigest()))
        results = [GREEN[:], ALERT[:]]
        if protected:
            chosen, reason = 1, "protected"
        else:
            # Both pass the ten prior checks; only the independent reviewer distinguishes them.
            f["screening"][0].update(reason="risk", selected=1)
            f["screening"][0]["candidates"][0] = dict(state="viable", risk=6, signals=["api_break"])
            f["trace"]["rounds"][0]["static"] = 1
            for part in ("contract", "judge", "policy"):
                f[part]["rounds"][0]["prior"] = 1
            f["policy"]["rounds"][0].update(results=[["pass"] * 3, ["pass"] * 3], reason="abstain")
            chosen, reason = 0, "corroborated"
    if status == "idle":
        c["target"] = None
        prior = chosen = 0
        f["screening"][0].update(candidates=[dict(state="invalid")] * 2, reason="fallback")
        f["trace"]["rounds"][0]["hashes"] = [None, None]
        f["challenge"]["rounds"][0].update(observed=[None, None], differential=["unknown"] * 2)
        for name in PARTS:
            f[name]["rounds"][0]["results"] = [None, None]
        f["policy"]["rounds"][0]["reason"] = "unpaired"
    c["rounds"].append(dict(prior=prior, selected=chosen, results=results, reason=reason))
    for name in PARTS:
        f[name]["rounds"][0]["selected"] = chosen
    patch = f["trace"]["rounds"][0]["hashes"][chosen]
    f["row"].update(ok=patch is not None, patch=patch)
    return f


def test_critic_cannot_erase_an_earlier_trusted_repair():
    f = case(protected=True)
    assert report.verify_execution(**f)["rounds"][0]["selected"] == 1
    f["critic"]["rounds"][0].update(reason="corroborated", selected=0)
    for part in PARTS:
        f[part]["rounds"][0]["selected"] = 0
    f["row"]["patch"] = "c" * 64
    with pytest.raises(ValueError, match="critic reason"):
        report.verify_execution(**f)


def test_first_provisional_hash_not_final_winner():
    f = case()
    trace = report.verify_execution(**f)
    assert trace["rounds"][0]["selected"] == 0
    assert f["critic"]["target"] == trace["rounds"][0]["hashes"][1] != f["row"]["patch"]
    f["critic"]["target"] = f["row"]["patch"]
    with pytest.raises(ValueError, match="critic target"):
        report.verify_execution(**f)


@pytest.mark.parametrize("status", ["idle", "error", "sealed"])
def test_repair_reuses_first_decision_and_does_not_reseal(status):
    f = case(status)
    repair = case("error" if status == "idle" else status)
    report.verify_execution(**f)
    f["screening"] += repair["screening"]
    for key in (*PARTS, "critic", "challenge"):
        f[key]["rounds"] += repair[key]["rounds"]
    f["challenge"].update(category="upstream", strategy="narrow")
    f["contract"]["strategy"] = "preserve"
    f["trace"]["rounds"][1]["hashes"] = ["e" * 64, "f" * 64]
    final = f["trace"]["rounds"][1]["selected"]
    f["row"].update(ok=True, patch=f["trace"]["rounds"][1]["hashes"][final])
    report.verify_execution(**f)
    f["critic"]["target"] = "f" * 64
    with pytest.raises(ValueError, match="critic target"):
        report.verify_execution(**f)


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("critic", "baseline"), ["pass"] * 3),
        (("critic", "repeat", 1), "error"),
        (("critic", "target"), None),
        (("critic", "status"), "expired"),
        (("critic", "probes", 0, "source"), None),
        (("critic", "probes", 0, "sha256"), "0" * 64),
        (("critic", "rounds", 0, "prior"), 0),
        (("critic", "rounds", 0, "selected"), False),
        (("critic", "rounds", 0, "results", 0), None),
        (("critic", "rounds", 0, "results", 1, 0), "unknown"),
        (("critic", "rounds", 0, "results", 0, 2), "invalid"),
        (("critic", "rounds", 0, "reason"), "quiet"),
        (("critic", "rounds"), []),
        (("critic", "hint"), "unexpected"),
        (("policy", "rounds", 0, "selected"), 1),
        (("contract", "rounds", 0, "selected"), 1),
        (("judge", "rounds", 0, "selected"), 1),
        (("critic_budget",), []),
        (("critic_budget",), [receipt(), receipt()]),
        (("critic_budget", 0, "limit"), 4000),
        (("critic_budget", 0, "stage"), "repair"),
        (("critic_budget", 0, "output"), 6001),
        (("critic_budget", 0, "input"), True),
        (("critic_budget", 0, "status"), "truncated"),
    ],
)
def test_invalid_critic_receipt(path, value):
    f = case()
    part = f
    for key in path[:-1]:
        part = part[key]
    part[path[-1]] = value
    with pytest.raises(ValueError):
        report.verify_execution(**f)


def test_unavailable_receipts_are_separate_from_unreported_usage():
    f = case("error")
    f["critic_budget"] = [receipt(status="unconfirmed", input=None, output=None)]
    report.verify_execution(**f)
    records = [
        item["row"] | dict(critic=item["critic"], critic_budget=item["critic_budget"])
        for item in (f, case(), case("idle"))
    ]
    assert report.critic_summary(records) == dict(
        tasks=3,
        sealed=1,
        idle=1,
        errors=1,
        tests=4,
        swaps=1,
        reasons={"corroborated": 1, "unavailable": 2},
        usage=usage(1) | dict(calls=2),
        combined_usage=usage(10) | dict(calls=11),
    )
    f["critic"]["rounds"][0]["results"][1] = GREEN
    with pytest.raises(ValueError, match="critic candidate"):
        report.verify_execution(**f)


def test_no_trial_is_not_an_idle_review_and_calibration_needs_no_reviewer():
    f = policy_case()
    for key in (*PARTS, "challenge"):
        f[key]["rounds"] = []
    f.update(screening=[], row=dict(ok=False))
    report.verify_execution(**f)
    f["row"]["profile"] = "critic-v12"
    report.verify_execution(**f, critic={}, critic_budget=[])
    with pytest.raises(ValueError, match="critic without"):
        report.verify_execution(**f, critic=case("idle")["critic"], critic_budget=[])
    with pytest.raises(ValueError, match="orphan"):
        report.verify_execution(**f, critic={}, critic_budget=[receipt()])


def test_isolated_replay_without_sdk():
    script = """
import sys,json
sys.path.insert(0,sys.argv[1])
import oss100_report
oss100_report.verify_execution(**json.loads(sys.stdin.read()))
assert not {"pydantic","repomind.critic_trials","repomind.patch_critic"}.intersection(sys.modules)
"""
    subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-c", script, str(Path(report.__file__).parent)],
        input=json.dumps(case()),
        text=True,
        check=True,
        timeout=20,
    )


def test_archive_and_combined_usage(tmp_path, monkeypatch):
    data = case()
    row = data.pop("row")
    row.update(id="demo-1", status="delivered", outcome="delivered", repaired=False)
    events = [receipt("locate", 4000), receipt(), receipt("edit", 12000)]
    raw = dict(row, **data, budget=events, stage="verified")
    raw["execution"] = raw.pop("trace")
    raw["policy_trial"] = raw.pop("policy")
    summary = dict(
        profile="critic-v12",
        index_policy="bounded_tables_v2",
        planned=1,
        attempted=1,
        delivered=1,
        results=[raw],
    )
    (tmp_path / "demo-1").mkdir()
    (tmp_path / "demo-1" / "report.json").write_bytes(report.encode(raw))
    (tmp_path / "report.json").write_bytes(report.encode(summary))

    def audited(*args, **kwargs):
        return dict(
            label="first",
            planned=1,
            delivered=1,
            results=[deepcopy(row)],
            manifest_sha256=report.PIN,
            total_usage=usage(3),
        )

    monkeypatch.setattr(report.base, "audit", audited)
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        batch = report.audit_batch(z, tmp_path, set())
    with zipfile.ZipFile(buf) as z:
        for key in ("critic", "critic_budget"):
            assert json.loads(z.read(f"first/demo-1/{key}.json")) == raw[key]
    assert batch["total_usage"] == usage(3)
    assert batch["critic"]["usage"] == usage(1)
    assert batch["critic"]["combined_usage"] == usage(4)
    monkeypatch.setattr(report.base, "section", lambda *args, **kwargs: "")
    html = report.render([batch])
    assert "v1.1.66" in html and "合计调用 4 次" in html
