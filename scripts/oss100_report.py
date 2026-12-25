"""Offline proof of the fixed Sol100 trial. No database, Docker, network, or key."""

import argparse
import json
import os
import sys
import tempfile
import zipfile
from collections import Counter
from contextlib import nullcontext
from hashlib import sha256
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oss50_report as base
from oss50_report import add, encode, read, require
from repomind.inference_budget import Allowance

PIN = "fa51e8eca30105c27bfff1adc715b5fec1aebab15dee03c1583dad64007be8b5"


CRITIC = "critic-v12"
POLICIES = ("policy-v11", CRITIC)
JUDGED = ("judge-v10", *POLICIES)
CONTRACTED = ("contract-v9", *JUDGED)
CHALLENGED = ("challenge-v8", *CONTRACTED)
EXECUTED = ("execute-v7", *CHALLENGED)
SCREENED = ("screen-v6", *EXECUTED)


def _critic_session(row, critic, budget):
    """The optional review call cannot draw from or amend the worker allowance."""
    if critic is None and budget is None:
        if row.get("profile") != CRITIC:
            return None
        critic, budget = row.get("critic"), row.get("critic_budget")
    require(type(critic) is dict and type(budget) is list and len(budget) <= 1, "critic budget")
    if not critic:
        require(not budget, "orphan critic budget")
        return critic
    status = critic.get("status")
    require(status in ("idle", "error", "sealed"), "critic status")
    if status == "idle":
        require(not budget, "idle critic budget")
    if status == "sealed":
        require(bool(budget), "missing critic call")
    if budget:
        event = budget[0]
        expected = Allowance().reserve("plan", policy=True)
        require(
            type(event) is dict
            and set(event) == set(expected)
            and type(event["limit"]) is int
            and all(event[k] == expected[k] for k in ("stage", "effort", "limit"))
            and event["status"]
            in ("unconfirmed", "model_mismatch", "truncated", "invalid", "complete")
            and (status != "sealed" or event["status"] == "complete"),
            "critic receipt",
        )
        x, y = event["input"], event["output"]
        require(
            (x is None and y is None)
            or (
                type(x) is type(y) is int
                and x >= 0
                and 0 <= y <= event["limit"]
                and event["status"] not in ("unconfirmed", "model_mismatch")
            ),
            "critic token counts",
        )
    return critic


def verify_trace(events, row, *, critic=None, critic_budget=None):
    _critic_session(row, critic, critic_budget)
    require(isinstance(events, list) and len(events) <= 4, "invalid event list")
    require(
        [e.get("stage") for e in events] == ["locate", "plan", "edit", "repair"][: len(events)],
        "stage sequence",
    )
    worker = Allowance()
    last = None
    for i, e in enumerate(events):
        require(
            set(e) == {"stage", "limit", "output", "effort", "status", "input"}
            and e["status"]
            in {"unconfirmed", "invalid", "complete", "truncated", "model_mismatch"},
            "unsafe event",
        )
        policy = worker if i else Allowance()
        r = policy.reserve(
            e["stage"],
            last == "truncated",
            semantic=row.get("profile") == "semantic-v5",
            policy=row.get("profile") in POLICIES,
        )
        require(
            type(e["limit"]) is int and (e["limit"], e["effort"]) == (r["limit"], r["effort"]),
            "different budget",
        )
        n = e["output"]
        require(n is None or (type(n) is int and 0 <= n <= e["limit"]), "invalid count")
        require(
            e["input"] is None if n is None else type(e["input"]) is int and e["input"] >= 0,
            "input count",
        )
        policy.settle(r, None if n is None else (e["input"], n))
        last = e["status"]
    for group, usage in [(events[:1], row["locator_usage"]), (events[1:], row["usage"])]:
        require(
            len(group) == usage["calls"]
            and sum(e["output"] is not None for e in group) == usage["reported_calls"]
            and sum(e["output"] or 0 for e in group) == usage["output_tokens"]
            and sum(e["input"] or 0 for e in group) == usage["input_tokens"],
            "usage mismatch",
        )
    if row["ok"]:
        require(
            len(events) in (3, 4)
            and all(
                e["status"] == "complete"
                or (len(events) == 4 and i == 2 and e["status"] == "truncated")
                for i, e in enumerate(events)
            ),
            "incomplete delivery",
        )


# Frozen screen-v6 weights, independent of future changes to the online ranker.
WEIGHTS = dict(
    no_effect=8,
    swallowed_error=6,
    api_break=6,
    constant_result=5,
    default_changed=4,
    branch_loss=2,
    broad_rewrite=2,
)


def verify_screen(decisions, events, success):
    """Check the recorded ranking arithmetic, not the counterfactual test outcome."""
    completed = sum(e["status"] == "complete" for e in events[2:])
    if len(events) > 2 and events[2]["status"] == "truncated":
        completed = 0  # compact single-proposal replay bypasses ranking
    require(
        isinstance(decisions, list)
        and len(decisions) <= completed
        and (not success or len(decisions) == completed),
        "screening count",
    )
    for decision in decisions:
        require(
            isinstance(decision, dict)
            and set(decision) == {"candidates", "selected", "reason"}
            and type(decision["selected"]) is int,
            "invalid decision",
        )
        alternatives = decision["candidates"]
        require(isinstance(alternatives, list) and 1 <= len(alternatives) <= 2, "candidate count")
        for item in alternatives:
            require(isinstance(item, dict), "invalid screen item")
            if item.get("state") in ("viable", "repeat"):
                require(
                    set(item) == {"state", "risk", "signals"}
                    and type(item["risk"]) is int
                    and isinstance(item["signals"], list),
                    "screen score",
                )
                tags = item["signals"]
                require(
                    tags == [key for key in WEIGHTS if key in tags]
                    and item["risk"] == sum(WEIGHTS[k] for k in tags),
                    "screen signals",
                )
            else:
                require(
                    set(item) == {"state"}
                    and item["state"]
                    in ("invalid", "anchor", "static", "multiple", "scope", "duplicate"),
                    "invalid screen state",
                )
        states = [c["state"] for c in alternatives]
        require(states[0] != "duplicate", "invalid primary")
        if (
            states == ["viable", "viable"]
            and alternatives[0]["risk"] - alternatives[1]["risk"] >= 4
        ):
            expected = (1, "risk")
        elif "viable" in states:
            index = states.index("viable")
            expected = (index, "primary" if index == 0 else "validity")
        else:
            index = (
                states.index("repeat")
                if "repeat" in states
                else next((i for i, s in enumerate(states) if s != "scope"), 0)
            )
            expected = (index, "fallback")
        require((decision["selected"], decision["reason"]) == expected, "wrong selection")
    return decisions


def screen_summary(rows):
    choices = [d for r in rows for d in r["screening"]]
    return dict(
        decisions=len(choices),
        alternatives=sum(len(d["candidates"]) == 2 for d in choices),
        signals=dict(
            Counter(t for d in choices for c in d["candidates"] for t in c.get("signals", []))
        ),
        reasons=dict(Counter(d["reason"] for d in choices)),
        alternative_chosen=sum(d["selected"] == 1 for d in choices),
        tasks_with_alternative=sum(any(d["selected"] == 1 for d in r["screening"]) for r in rows),
        delivered_with_alternative=sum(
            r["ok"] and any(d["selected"] == 1 for d in r["screening"]) for r in rows
        ),
    )


def challenge_summary(rows):
    details = [r["challenge"] for r in rows]
    rounds = [t for c in details for t in c.get("rounds", [])]
    mutants = [t["mutant"] for t in rounds if t["mutant"]]
    delta = [v for t in rounds for v in t["differential"]]
    return dict(
        mutants=len(mutants),
        killed=sum(m["outcome"] == "killed" for m in mutants),
        comparisons=sum(s != "unknown" for s in delta),
        drift=delta.count("drift"),
        branch_swaps=execution_summary(rows)["result_swaps"],
        repairs=sum(c.get("strategy") is not None for c in details),
    )


def contract_summary(rows):
    trials = [r["contract"] for r in rows if r["contract"]]
    return dict(
        tasks=len(trials),
        bridged=sum(bool(c["bridges"]) for c in trials),
        tests=2 * len(trials),
        swaps=sum(t["prior"] != t["selected"] for c in trials for t in c["rounds"]),
        repairs=sum(c["strategy"] is not None for c in trials),
    )


def judge_summary(rows):
    from repomind.test_judge import TRUST

    trials = [r["judge"] for r in rows if r["judge"]]
    return dict(
        tasks=len(trials),
        evidence=sum(len(j["evidence"]) for j in trials),
        grounded=sum(bool(j["evidence"]) for j in trials),
        tests=7 * len(trials),
        trusted=sum(w >= TRUST for j in trials for w in j["scores"]),
        swaps=sum(t["prior"] != t["selected"] for j in trials for t in j["rounds"]),
    )


def _digest(value):
    return type(value) is str and len(value) == 64 and set(value) <= set("0123456789abcdef")


def policy_summary(rows):
    from repomind.policy_rank import TRUST

    sessions = [r["policy"] for r in rows if r["policy"]]
    rounds = [t for p in sessions for t in p["rounds"]]
    return dict(
        tasks=len(sessions),
        tests=10 * len(sessions),
        trusted=sum(w >= TRUST for p in sessions for w in p["weights"]),
        swaps=sum(t["prior"] != t["selected"] for t in rounds),
        reasons=Counter(t["reason"] for t in rounds),
    )


def critic_summary(rows):
    sessions = [r["critic"] for r in rows if r["critic"]]
    rounds = [t for c in sessions for t in c["rounds"]]
    events = [event for r in rows for event in r["critic_budget"]]
    usage = dict(
        calls=len(events),
        reported_calls=sum(e["output"] is not None for e in events),
        input_tokens=sum(e["input"] or 0 for e in events),
        output_tokens=sum(e["output"] or 0 for e in events),
    )
    return dict(
        tasks=len(sessions),
        sealed=sum(c["status"] == "sealed" for c in sessions),
        errors=sum(c["status"] == "error" for c in sessions),
        idle=sum(c["status"] == "idle" for c in sessions),
        tests=sum(len(c["probes"]) for c in sessions),
        swaps=sum(t["prior"] != t["selected"] for t in rounds),
        reasons=Counter(t["reason"] for t in rounds),
        usage=usage,
        combined_usage={
            key: usage[key] + sum(row["usage"][key] + row["locator_usage"][key] for row in rows)
            for key in base.METRICS
        },
    )


def _states(values, count=2):
    from repomind.probe_rank import STATES

    return (
        type(values) is list
        and len(values) == count
        and all(type(v) is str and v in STATES for v in values)
    )


def _verify_contract(contract, trace, challenge):
    from repomind import contract_rules as rules

    require(type(contract) is dict and type(challenge) is dict, "missing contract")
    if trace == {}:
        require(contract == {}, "unbound contract")
        return
    require(
        set(contract) == {"bridges", "facets", "baseline", "probes", "rounds", "strategy"}
        and _states(contract["baseline"])
        and type(contract["rounds"]) is list
        and len(contract["rounds"]) == len(trace["rounds"]),
        "contract fields",
    )
    bridges, facets = contract["bridges"], contract["facets"]
    require(
        type(bridges) is list
        and len(bridges) <= 3
        and all(
            type(p) is str and p.endswith(".py") and base.indexer.is_safe_path(p) for p in bridges
        )
        and len(set(bridges)) == len(bridges),
        "contract paths",
    )
    require(
        type(facets) is list
        and 1 <= len(facets) <= 3
        and all(type(f) is str and f in rules.FACETS for f in facets)
        and len(set(facets)) == len(facets),
        "contract facets",
    )
    _verify_extra_probes(contract["probes"])


def _verify_extra_probes(probes, count=2):
    require(type(probes) is list and len(probes) == count, "missing transfer probes")
    for p in probes:
        require(
            type(p) is dict and set(p) == {"sha256", "source"} and _digest(p["sha256"]),
            "probe id",
        )
        src = p["source"]
        require(
            src is None
            or (
                type(src) is str
                and 0 < len(src) <= 1200
                and not base.indexer.is_sensitive(src)
                and sha256(src.encode()).hexdigest() == p["sha256"]
            ),
            "transfer probe mismatch",
        )


def _evidence_path(path):
    # Mirror the v10 evidence scope without importing the repository or online extractor.
    if type(path) is not str or not base.indexer.is_safe_path(path):
        return False
    item = PurePosixPath(path.lower())
    excluded = (
        "test tests __tests__ testing spec specs conftest fixtures examples docs benchmarks setup"
    )
    return (
        item.suffix == ".py"
        and not item.stem.startswith(("test_", "tests_", "benchmark_", "fixture_", "spec_"))
        and not item.stem.endswith(("_test", "_tests", "_spec", ".test", ".spec"))
        and set(excluded.split()).isdisjoint((*item.parts, item.stem))
    )


def _verify_receipts(receipts):
    from repomind.test_judge import KINDS

    require(type(receipts) is list and len(receipts) <= 6, "judge evidence count")
    seen, kinds = set(), Counter()
    spans = []
    for witness in receipts:
        require(
            type(witness) is dict
            and set(witness) == {"path", "start", "end", "kind", "sha256", "symbols"},
            "judge evidence fields",
        )
        path, start, end = witness["path"], witness["start"], witness["end"]
        kind, digest, symbols = witness["kind"], witness["sha256"], witness["symbols"]
        require(
            _evidence_path(path)
            and type(start) is type(end) is int
            and 1 <= start <= end <= start + 15
            and all(path != p or start > hi or end < lo for p, lo, hi in spans),
            "judge evidence span",
        )
        require(
            type(kind) is str
            and kind in KINDS
            and kinds[kind] < 2
            and _digest(digest)
            and digest not in seen
            and type(symbols) is list
            and len(symbols) <= 48
            and all(_digest(s) for s in symbols)
            and symbols == sorted(set(symbols)),
            "judge evidence identity",
        )
        seen.add(digest)
        kinds[kind] += 1
        spans.append((path, start, end))


def _verify_judge(judge, trace, challenge, contract):
    from repomind import test_judge
    from repomind.probe_rank import STATES

    require(
        type(judge) is dict
        and type(contract) is dict
        and set(judge)
        == {"baseline", "repeat", "scores", "snapshot", "probes", "evidence", "rounds"}
        and _states(judge["baseline"])
        and type(judge["rounds"]) is list
        and len(judge["rounds"]) == len(trace["rounds"]),
        "judge fields",
    )
    _verify_extra_probes(judge["probes"])
    _verify_receipts(judge["evidence"])
    again, snapshot = judge["repeat"], judge["snapshot"]
    baseline = trace["baseline"] + contract["baseline"] + judge["baseline"]
    require(
        type(again) is list
        and len(again) == 7
        and all(type(s) is str and s in STATES for s in again),
        "judge repeat",
    )
    require(
        (snapshot is None and again[6] != "pass")
        or (_digest(snapshot) and baseline[6] == again[6] == "pass"),
        "judge snapshot",
    )
    control = challenge["control"]
    require(
        control is None or (_digest(control) and baseline[2] == again[2] == "pass"),
        "judge control",
    )
    # Scoring sees the same public, redacted programs as the independent judge.
    sources = [None if base.indexer.is_sensitive(s) else s for s in trace["tests"]]
    sources += [p["source"] for p in contract["probes"] + judge["probes"]]
    weights = judge["scores"]
    require(
        type(weights) is list
        and len(weights) == 7
        and all(type(w) is int for w in weights)
        and weights == test_judge.scores(sources, baseline, again, judge["evidence"]),
        "judge scores",
    )
    return sources, baseline, again


def _verify_policy(policy, judge, inputs):
    from repomind import policy_rank

    require(
        type(policy) is dict
        and set(policy) == {"probes", "baseline", "repeat", "weights", "rounds"}
        and _states(policy["baseline"], 3)
        and _states(policy["repeat"], 3)
        and type(policy["rounds"]) is list
        and len(policy["rounds"]) == len(judge["rounds"]),
        "policy fields",
    )
    _verify_extra_probes(policy["probes"], 3)
    sources, baseline, repeat = inputs
    weights = policy["weights"]
    require(
        type(weights) is list
        and len(weights) == 10
        and all(type(w) is int for w in weights)
        and weights
        == policy_rank.weights(
            sources + [p["source"] for p in policy["probes"]],
            baseline + policy["baseline"],
            repeat + policy["repeat"],
            judge["evidence"],
        ),
        "policy weights",
    )


def _verify_critic(critic, policy, rounds):
    if not rounds:
        require(critic == {}, "critic without a trial")
        return
    require(
        type(policy) is dict
        and set(critic) == {"status", "target", "probes", "baseline", "repeat", "rounds"}
        and type(critic["rounds"]) is list
        and len(critic["rounds"]) == len(rounds),
        "critic fields",
    )
    if critic["status"] != "sealed":
        require(all(critic[k] == [] for k in ("probes", "baseline", "repeat")), "unsealed critic")
        return
    _verify_extra_probes(critic["probes"], 4)
    require(
        all(
            p["source"] and p["source"].strip() and len(p["source"].encode()) <= 4096
            for p in critic["probes"]
        )
        and _states(critic["baseline"], 4)
        and _states(critic["repeat"], 4),
        "critic probes and baselines",
    )


def _extra_results(extension, trial, index, prior, name):
    row = extension["rounds"][index]
    fields = {"results", "prior", "selected"}
    width = 2
    if name in ("policy", "critic"):
        fields.add("reason")
        width = 3 if name == "policy" else 4
    require(
        type(row) is dict
        and set(row) == fields
        and type(row["prior"]) is int
        and row["prior"] == prior
        and type(row["selected"]) is int
        and row["selected"] == trial["selected"]
        and type(row["results"]) is list
        and len(row["results"]) == 2,
        f"{name} ranking",
    )
    active = name != "critic" or extension["status"] == "sealed"
    for main, extra in zip(trial["results"], row["results"], strict=True):
        require(
            _states(extra, width) if active and main is not None else extra is None,
            f"{name} candidate mismatch",
        )
    return row["results"]


def _contract_rank(contract, trace, index, delta, prior):
    from repomind.contract_rules import contract_rank

    trial = trace["rounds"][index]
    extra = _extra_results(contract, trial, index, prior, "contract")
    return contract_rank(
        trace["baseline"],
        trial["results"],
        trial["static"],
        delta,
        contract["baseline"],
        extra,
    )


def _judge_rank(judge, contract, trace, index, prior, policy, delta, critic=None):
    from repomind.test_judge import decide

    trial = trace["rounds"][index]
    extra = _extra_results(judge, trial, index, prior, "judge")
    results = [
        main + paired + last if main is not None else None
        for main, paired, last in zip(
            trial["results"], contract["rounds"][index]["results"], extra, strict=True
        )
    ]
    baseline = trace["baseline"] + contract["baseline"] + judge["baseline"]
    winner = decide(results, judge["scores"], baseline, prior)
    if policy is None:
        return winner
    from repomind import policy_rank

    # v9 and v10 retain the final selected index. Their intermediate choices
    # are not recorded there; recompute each before checking the next prior.
    suffix = _extra_results(policy, trial, index, winner, "policy")
    combined = [
        row + tail if row is not None else None for row, tail in zip(results, suffix, strict=True)
    ]
    final, reason = policy_rank.decide(
        combined, policy["weights"], baseline + policy["baseline"], trial["static"], winner, delta
    )
    require(policy["rounds"][index]["reason"] == reason, "policy reason")
    if critic is not None:
        return _critic_rank(critic, trial, index, final, combined, policy["weights"])
    return final


def _critic_rank(critic, trial, index, prior, combined, weights):
    from repomind.critic_rank import decide, loses

    if index == 0:
        # Bind to the provisional first patch, not the reviewer-selected winner
        # or a later repair. No second review is generated on retry.
        available = trial["results"][prior] is not None
        require(
            (
                available
                and critic["status"] != "idle"
                and critic["target"] == trial["hashes"][prior]
            )
            or (
                not available
                and not any(trial["results"])
                and critic["status"] == "idle"
                and critic["target"] is None
            ),
            "critic target",
        )
    checks = _extra_results(critic, trial, index, prior, "critic")
    selected, reason = decide(
        prior,
        critic["baseline"],
        critic["repeat"],
        checks,
        protected=loses(prior, combined, weights),
    )
    require(critic["rounds"][index]["reason"] == reason, "critic reason")
    return selected


def _challenge_rank(
    challenge, trace, index, outcomes, contract=None, judge=None, policy=None, critic=None
):
    from repomind import probe_rank as rules

    control = challenge["control"]
    require(control is None or (_digest(control) and trace["baseline"][2] == "pass"), "control")
    trial = trace["rounds"][index]
    event = challenge["rounds"][index]
    require(
        type(event) is dict and set(event) == {"observed", "differential", "mutant"},
        "challenge fields",
    )
    values = event["observed"]
    require(type(values) is list and len(values) == 2, "observations")
    for runs, value in zip(trial["results"], values, strict=True):
        require(
            value is None or (runs and runs[2] == "pass" and _digest(value)), "unbound observation"
        )
    delta = [rules.differential(control, h) for h in values]
    require(delta == event["differential"], "delta mismatch")
    winner = rules.challenge_rank(trace["baseline"], trial["results"], trial["static"], delta)
    if contract is not None:
        winner = _contract_rank(contract, trace, index, delta, winner)
    if judge is not None:
        winner = _judge_rank(judge, contract, trace, index, winner, policy, delta, critic)
    mutant = event["mutant"]
    if mutant is not None:
        selected = trial["results"][winner]
        require(
            index == 0
            and selected
            and "pass" in selected
            and type(mutant) is dict
            and set(mutant) == {"kind", "hash", "results", "outcome"}
            and mutant["kind"] in ("comparison", "condition", "boolean", "return", "arithmetic")
            and _digest(mutant["hash"])
            and mutant["hash"] not in trial["hashes"]
            and outcomes(mutant["results"])
            and mutant["outcome"] == rules.mutation_outcome(selected, mutant["results"]),
            "mutant mismatch",
        )
    return winner


def verify_execution(
    trace,
    screening,
    row,
    *,
    challenge=None,
    contract=None,
    judge=None,
    policy=None,
    critic=None,
    critic_budget=None,
):
    from repomind.probe_rank import rank

    def outcomes(v):
        return _states(v, 3)

    require(
        type(trace) is dict and (not trace or type(trace.get("rounds")) is list),
        "bad execution shape",
    )
    critic = _critic_session(row, critic, critic_budget)
    if critic is not None:
        _verify_critic(critic, policy, trace.get("rounds", []))
    if challenge is not None:
        require(
            type(challenge) is dict
            and (
                (trace == {} and not challenge)
                or (
                    set(challenge) == {"control", "rounds", "category", "strategy"}
                    and type(challenge["rounds"]) is list
                    and bool(trace)
                    and len(challenge["rounds"]) == len(trace["rounds"])
                )
            ),
            "challenge mismatch",
        )
    if contract is not None:
        _verify_contract(contract, trace, challenge)
    require(policy is None or type(judge) is dict, "missing judge for policy")
    if trace == {}:
        require(policy is None or policy == {}, "unbound policy")
        require(
            judge is None or (judge == {} and contract == {} and challenge == {}),
            "unbound judge",
        )
        require(not screening and not row["ok"], "missing calibrated probes")
        return {}
    require(
        isinstance(trace, dict)
        and set(trace) == {"tests", "baseline", "rounds"}
        and outcomes(trace["baseline"]),
        "bad baseline trace",
    )
    tests = trace["tests"]
    require(
        isinstance(tests, list)
        and len(tests) == 3
        and all(type(s) is str and 0 < len(s) <= 1200 for s in tests),
        "bad probes",
    )
    rounds = trace["rounds"]
    require(isinstance(rounds, list) and len(rounds) == len(screening), "mismatched trial count")
    if judge is not None:
        inputs = _verify_judge(judge, trace, challenge, contract)
        if policy is not None:
            _verify_policy(policy, judge, inputs)
    for index, (attempt, static) in enumerate(zip(rounds, screening, strict=True)):
        require(
            isinstance(attempt, dict)
            and set(attempt) == {"hashes", "static", "selected", "results"},
            "trial fields",
        )
        hashes, results = attempt["hashes"], attempt["results"]
        require(
            isinstance(hashes, list)
            and isinstance(results, list)
            and len(hashes) == len(results) == len(static["candidates"]) == 2,
            "not paired",
        )
        for digest, result, item in zip(hashes, results, static["candidates"], strict=True):
            viable = item["state"] == "viable"
            require(
                (not viable and result is None) or (viable and outcomes(result)),
                "untested candidate",
            )
            require(
                (
                    type(digest) is str
                    and len(digest) == 64
                    and set(digest) <= set("0123456789abcdef")
                )
                if item["state"] in ("viable", "duplicate", "repeat")
                else digest is None,
                "invalid candidate id",
            )
        if hashes[0] and hashes[0] == hashes[1]:
            require(static["candidates"][1]["state"] == "duplicate", "duplicate runnable patches")
        require(
            type(attempt["static"]) is int
            and attempt["static"] == static["selected"]
            and type(attempt["selected"]) is int
            and attempt["selected"]
            == (
                rank(trace["baseline"], results, attempt["static"])
                if challenge is None
                else _challenge_rank(
                    challenge, trace, index, outcomes, contract, judge, policy, critic
                )
            ),
            "ranking mismatch",
        )
    if challenge is not None:
        from repomind.probe_rank import repair_strategy

        category = challenge["category"]
        require(
            (category is None and challenge["strategy"] is None and len(rounds) <= 1)
            or (
                category in ("independent", "upstream", "scope", "invalid")
                and rounds
                and challenge["strategy"] == repair_strategy(category, trace, challenge)
            ),
            "repair strategy mismatch",
        )
    if contract is not None:
        from repomind.contract_rules import escalation

        expected = (
            escalation(challenge["category"], trace, contract) if challenge["category"] else None
        )
        require(contract["strategy"] == expected, "contract repair mismatch")
    if row["ok"] and rounds:
        require(row["patch"] == rounds[-1]["hashes"][rounds[-1]["selected"]], "winner mismatch")
    return dict(
        baseline=trace["baseline"],
        rounds=rounds,
        probes=[
            dict(
                sha256=sha256(script.encode()).hexdigest(),
                source=None if base.indexer.is_sensitive(script) else script,
            )
            for script in tests
        ],
    )


def execution_summary(rows):
    from repomind.probe_rank import RED

    batches = [r["execution"] for r in rows if r["execution"]]
    trials = [t for b in batches for t in b["rounds"]]
    return dict(
        tasks=len(batches),
        tests=len(batches) * 3,
        red=sum(s in RED for b in batches for s in b["baseline"][:2]),
        green=sum(b["baseline"][2] == "pass" for b in batches),
        rounds=len(trials),
        parallel=sum(all(t["results"]) for t in trials),
        selected_alt=sum(t["selected"] == 1 for t in trials),
        result_swaps=sum(t["selected"] != t["static"] for t in trials),
    )


def audit_batch(z, folder, seen, initial=None, *, guard=False):
    restore = initial is not None and initial["label"] == "retry"
    label = "recovery" if restore else "first" if initial is None else "retry"
    if guard:
        label = "guard"
    todo = (
        None
        if initial is None
        else {
            r["id"]: base.select(r, base.CASE + base.OPTIONAL)
            for r in initial["results"]
            if not r["ok"]
            and (not guard or r.get("diagnosis") == "python_syntax")
            and (
                not restore
                or (
                    not r.get("http")
                    and r["budget"]
                    and r["budget"][-1]["status"] == "unconfirmed"
                    and (
                        r.get("diagnosis") == "provider_timeout"
                        or r.get("failure") == "ProviderError"
                    )
                )
            )
        }
    )
    # The sealed 100, retry and transport runs predate the table fix.
    # Pick a single protocol by batch, never retry a failed integrity check.
    root = base.blob(folder / "report.json", 32 << 20)
    overall = json.loads(root.decode("utf8"), object_pairs_hook=base.unique)
    # Only archived trials omit the policy field. All new trials record it.
    profile = overall.get("profile")
    require(
        profile in (None, "semantic-v5", *SCREENED),
        "unknown profile",
    )
    semantic = profile is not None
    require(
        not semantic or (label == "first" and overall.get("index_policy") == "bounded_tables_v2"),
        "invalid semantic trial",
    )
    policy = overall.get("index_policy", "bounded_tables_v2" if guard else "classic_v1")
    require(policy in ("bounded_tables_v2", "classic_v1"), "unknown index protocol")
    with nullcontext() if policy == "bounded_tables_v2" else base.indexer.classic_index():
        result = base.audit(z, folder, label, seen, todo, PIN if todo else None, expected=100)
    result["index_policy"] = policy
    if semantic:
        result["profile"] = profile
    if todo is None:
        require(result["manifest_sha256"] == PIN, "unrecognized hundred")
    else:
        require(set(todo) == {r["id"] for r in result["results"]}, "incomplete retry")
        if guard:
            require(initial["label"] == "first", "wrong guard parent")
        elif not restore:
            result.update(base.combined_coverage(initial, result))
        else:
            ids = set(initial["cumulative_ids"]) | {r["id"] for r in result["results"] if r["ok"]}
            result.update(
                cumulative_ids=sorted(ids),
                cumulative_delivered=len(ids),
                cumulative_rate=len(ids) / 100,
                cumulative_usage={
                    k: initial["cumulative_usage"][k] + result["total_usage"][k]
                    for k in base.METRICS
                },
            )
    result["report_sha256"] = sha256(root).hexdigest()
    require(
        overall["planned"] == overall["attempted"] == len(overall["results"]) == result["planned"]
        and overall["delivered"] == result["delivered"],
        "incomplete run",
    )
    if initial is not None:
        require(
            read(folder / "manifest.json").get("parent_sha256") == PIN
            and read(folder / "parent.json") == dict(report_sha256=initial["report_sha256"]),
            "different parent run",
        )
        result["parent_report_sha256"] = initial["report_sha256"]
    for item in result["results"]:
        if item.get("diagnosis") == "python_syntax" and item["status"] == "failed":
            item["outcome"] = "语法或复杂度检查"
    result["outcomes"] = dict(Counter(r["outcome"] for r in result["results"]))
    all_events = []
    direct = 0
    for idx, r in enumerate(result["results"]):
        raw = read(folder / r["id"] / "report.json")
        require(raw == overall["results"][idx], "mismatched run record")
        require(
            raw.get("profile")
            == (profile if semantic else "budget-v3" if label == "first" else "refine-v4")
            and raw["stage"] != "not_attempted",
            "wrong route",
        )
        events = raw["budget"]
        if profile == CRITIC:
            r["critic"] = raw.get("critic")
            r["critic_budget"] = raw.get("critic_budget")
        verify_trace(events, r, critic=r.get("critic"), critic_budget=r.get("critic_budget"))
        r["budget"] = events
        if profile in SCREENED:
            r["screening"] = verify_screen(raw["screening"], events, r["ok"])
            add(z, f"{label}/{r['id']}/screening.json", encode(r["screening"]))
        if profile in POLICIES:
            require(type(raw.get("policy_trial")) is dict, "missing policy")
            r["policy"] = raw["policy_trial"]
        if profile in JUDGED:
            require(type(raw.get("judge")) is dict, "missing judge")
            r["judge"] = raw["judge"]
        if profile in CONTRACTED:
            require(type(raw["contract"]) is dict, "missing contract")
            r["contract"] = raw["contract"]
            add(z, f"{label}/{r['id']}/contract.json", encode(r["contract"]))
        if profile in CHALLENGED:
            require(type(raw["challenge"]) is dict, "missing challenge")
            r["challenge"] = raw["challenge"]
            add(z, f"{label}/{r['id']}/challenge.json", encode(r["challenge"]))
        if profile in EXECUTED:
            r["execution"] = verify_execution(
                raw["execution"],
                r["screening"],
                r,
                challenge=r.get("challenge"),
                contract=r.get("contract"),
                judge=r.get("judge"),
                policy=r.get("policy"),
                critic=r.get("critic"),
                critic_budget=r.get("critic_budget"),
            )
            add(z, f"{label}/{r['id']}/execution.json", encode(r["execution"]))
            if profile in JUDGED:
                add(z, f"{label}/{r['id']}/judge.json", encode(r["judge"]))
            if profile in POLICIES:
                add(z, f"{label}/{r['id']}/policy.json", encode(r["policy"]))
            if profile == CRITIC:
                for key in ("critic", "critic_budget"):
                    add(z, f"{label}/{r['id']}/{key}.json", encode(r[key]))
        all_events.extend(events)
        if r["ok"] and not r["repaired"]:
            direct += 1
        add(z, f"{label}/{r['id']}/budget.json", encode(events))
    result.update(
        first_edit_deliveries=direct,
        trace_counts=dict(Counter(e["status"] for e in all_events)),
        truncated_calls=sum(e["status"] == "truncated" for e in all_events),
        truncated_tasks=sum(
            any(e["status"] == "truncated" for e in r["budget"]) for r in result["results"]
        ),
    )
    if profile == CRITIC:
        result["critic"] = critic_summary(result["results"])
    if profile in POLICIES:
        result["policy"] = policy_summary(result["results"])
    if profile in JUDGED:
        result["judge"] = judge_summary(result["results"])
    if profile in CONTRACTED:
        result["contract"] = contract_summary(result["results"])
    if profile in CHALLENGED:
        result["challenge"] = challenge_summary(result["results"])
    if profile in EXECUTED:
        result["execution"] = execution_summary(result["results"])
    if profile == "screen-v6":
        result["screening"] = screen_summary(result["results"])
    return result


def panel(b):
    count = b["total_usage"]
    scope = "主流程" if b.get("profile") == CRITIC else ""
    return f"""<div class="panel metrics">
    <div>无需内部修正即交付<b>{b["first_edit_deliveries"]} / {b["planned"]}</b></div>
    <div>经内部修正交付<b>{b["delivered"] - b["first_edit_deliveries"]} 题</b></div>
    <div>{scope}输出截断 / 全部请求<b>{b["truncated_calls"]} / {count["calls"]}</b></div>
    <div>{scope}未取得用量回执<b>{count["calls"] - count["reported_calls"]} 次</b></div></div>"""


def stability(source, first, run):
    raw = read(source)
    item = next((r for r in run["results"] if r["id"] == raw["id"]), None)
    require(
        item
        and not item["ok"]
        and item["fixture_sha256"] == raw["fixture_sha256"]
        and item["sha256"] == raw["base_sha256"]
        and item["control_sha"] == raw["reference_patch_sha256"]
        and item["test_patch_sha"] == raw["test_patch_sha256"]
        and item.get("patch") == raw["patch_sha256"],
        "stability fixture",
    )
    require(
        sha256((first / item["id"] / "report.json").read_bytes()).hexdigest()
        == raw["report_sha256"],
        "stability report",
    )
    attempts = []
    states = {"baseline": "expected_red_green", "candidate": "all_green", "reference": "all_green"}
    for e in raw["runs"]:
        kind = e["kind"]
        require(
            kind in states
            and e["category"] in {"expected_red_green", "all_green", "upstream", "independent"}
            and e["ok"] is (states[kind] == e["category"]),
            "stability category",
        )
        attempts.append(base.select(e, ("kind", "category", "ok")))
    summary = {}
    for name in states:
        group = [t for t in attempts if t["kind"] == name]
        summary[name] = dict(matched=sum(t["ok"] for t in group), attempts=len(group))
        require(
            group and summary[name] == base.select(raw["summary"][name], ("attempts", "matched")),
            "stability counts",
        )
    return dict(id=item["id"], patch_sha256=item["patch"], attempts=attempts, summary=summary)


def notes(batches):
    stability_note = ""
    if record := batches[0].get("stability"):
        stats = record["summary"]

        def ratio(name):
            return f"{stats[name]['matched']}/{stats[name]['attempts']}"

        stability_note = f"""<p class="note">复验波动：{record["id"]}。基线符合预期 {ratio("baseline")}，参考补丁通过 {ratio("reference")}，同一候选通过 {ratio("candidate")}。为确认不一致追加复跑，首次再次失败即停止；不是通过率估计，不更改原判。</p>"""
    if len(batches) == 1:
        if batches[0].get("profile") in EXECUTED:
            s = batches[0]["execution"]
            version = "v1.1.61"
            more = ""
            if batches[0].get("profile") in CHALLENGED:
                version = "v1.1.62"
                c = batches[0]["challenge"]
                more = f"""<p>独立测试 Agent 先出题，补丁 Agent 不读脚本。实际运行 {c["mutants"]} 个变异，其中 {c["killed"]} 个使原本通过的探针失败；兼容值比较 {c["comparisons"]} 次，发现 {c["drift"]} 次变化。按失败轨迹调整修复策略 {c["repairs"]} 次。</p>"""
            if batches[0].get("profile") in CONTRACTED:
                version = "v1.1.63"
                details = batches[0]["contract"]
                more += f"""<p>额外生成 {details["tests"]} 个跨入口及兼容探针，{details["bridged"]} 道引用其他模块证据。新增检查让 {details["swaps"]} 轮的选择与原三探针排序不同。以下校准与变异保持原三项口径。</p>"""
            if batches[0].get("profile") in JUDGED:
                version = "v1.1.64"
                j = batches[0]["judge"]
                more += f"""<p>独立裁判在生成补丁前复测原版，结合 {j["grounded"]} 道题的 {j["evidence"]} 条仓库证据评估七项检查。{j["tasks"]} 道共 {j["tests"]} 个探针，{j["trusted"]} 个达到可信阈值；相对五项排序换选 {j["swaps"]} 轮。可信分是筛选权重，并非正确概率。</p>"""
            if batches[0].get("profile") in POLICIES:
                version = "v1.1.65"
                p = batches[0]["policy"]
                reasons = p["reasons"]
                more += f"""<p>十项策略裁判：{p["tasks"]} 道共 {p["tests"]} 个探针，按新规则 {p["trusted"]} 个达到可信阈值。相对原七项选择换选 {p["swaps"]} 轮。交叉印证 {reasons.get("corroborated", 0)} 轮，保护既有行为 {reasons.get("protection", 0)} 轮；证据冲突 {reasons.get("conflict", 0)} 轮、竞争解释 {reasons.get("rival", 0)} 轮、证据不足 {reasons.get("abstain", 0)} 轮、未成对 {reasons.get("unpaired", 0)} 轮。</p>"""
            if batches[0].get("profile") == CRITIC:
                version = "v1.1.66"
                review = batches[0]["critic"]
                usage = review["usage"]
                combined = review["combined_usage"]
                more += f"""<p>独立补丁审查：{review["tasks"]} 道进入候选筛选，{review["sealed"]} 道封存 {review["tests"]} 条检查，{review["errors"]} 道审查未完成，{review["idle"]} 道无首轮可审补丁。相对十项初选，审查使 {review["swaps"]} 轮换选；另有 {review["reasons"].get("protected", 0)} 轮因备选丢失可信项而保留初选。各层的换选均将最终结果与相应初选比较，不可相加。</p>
                <p>每题最多一次额外审查，独立上限 6,000 输出 token。审查调用 {usage["calls"]} 次，有用量回执 {usage["reported_calls"]} 次，输入 {usage["input_tokens"]:,} / 输出 {usage["output_tokens"]:,} token。下方主流程不含审查；合计调用 {combined["calls"]} 次，有用量回执 {combined["reported_calls"]} 次，输入 {combined["input_tokens"]:,} / 输出 {combined["output_tokens"]:,} token。仅汇总实际回报的用量。</p>"""
            return f"""<div class="panel"><b>{version} · 同题复测，非新题盲测</b>{more}{stability_note}
            <p>在原始基线上校准 {s["tests"]} 个自生成探针，覆盖 {s["tasks"]} 道：故障或边界在原版失败 {s["red"]} 个，兼容对照在原版通过 {s["green"]} 个。脚本假设不等于评分标准。</p>
            <p>{s["rounds"]} 轮筛选，其中 {s["parallel"]} 轮并行验证两份独立补丁，选用备选 {s["selected_alt"]} 次；执行结果改变静态选择 {s["result_swaps"]} 次。只把胜出方案交给上游评分；落选方案未经评分，换选不是净增分。</p></div>"""
        if batches[0].get("profile") == "screen-v6":
            stats = batches[0]["screening"]
            return f"""<div class="panel"><b>v1.1.60 · 同题复测，不是独立盲测</b>
            <p>编辑前检查调用与源码依据。每次编辑最多两份候选，最多一份进入上游验证；每题至多一次内部修正。旧答案与评分细节不进提示。</p>
            <p>静态筛选 {stats["decisions"]} 次，其中双候选 {stats["alternatives"]} 次，选用备选 {stats["alternative_chosen"]} 次（有效性或避免重复 {stats["reasons"].get("validity", 0)}，风险差 {stats["reasons"].get("risk", 0)}）。使用过备选的 {stats["tasks_with_alternative"]} 道中交付 {stats["delivered_with_alternative"]} 道。未测试落选方案，不能据此推算净增分。</p></div>"""
        if batches[0].get("profile") == "semantic-v5":
            return '<div class="panel">v1.1.59 · 同题集重新运行。解题时不提供旧补丁、旧成绩、上游答案或评分用例。首轮编辑使用高推理强度，修正仍有独立预算。该题集曾用于产品改进，并非未见测试集。</div>'
        return stability_note
    trial = batches[1]
    followup = ""
    if len(batches) > 2 and batches[2]["label"] == "recovery":
        restore = batches[2]
        followup = f"""<p>复测中无回执的 {restore["planned"]} 道题单独从头补跑，新增 {restore["delivered"]} 道交付。前三批去重交付 {restore["cumulative_delivered"]} / 100，不是首轮成绩。</p>"""
    if batches[-1]["label"] == "guard":
        guard = batches[-1]
        followup += f"""<p>修正宽表复杂度判断后，首轮被 Python 检查拦截的题目从头复测，交付 {guard["delivered"]} / {guard["planned"]}。全部批次去重交付 {guard["cumulative_delivered"]} / 100。未将旧补丁重放计为成功。</p>"""
    return f"""<div class="panel"><h3>首轮交付 {batches[0]["delivered"]} / 100 · 未交付的 {trial["planned"]} 道题复测通过 {trial["delivered"]} 道</h3>{followup}
<p>复测从原始基线重新开始，补充修正时的原文位置、替换文本首尾及反例检查。首轮不回填，复测增量不等于改动的纯因果效果。</p>{stability_note}</div>"""


def render(batches):
    plan_limit = "6,000" if batches[0].get("profile") in POLICIES else "4,000"
    review_note = (
        "独立审查另见题面、相关原版上下文和首轮初选补丁，封存探针后不再请求审查；原版双跑与候选执行结果用于选择。"
        if batches[0].get("profile") == CRITIC
        else ""
    )
    sections = "".join(
        base.section(b, size=100).replace('<div class="hero">', panel(b) + '<div class="hero">', 1)
        for b in batches
    )
    nav = '<a href="#retry">失败复测 ↓</a>' if len(batches) > 1 else ""
    if any(b["label"] == "guard" for b in batches):
        nav += '<a href="#guard">宽表复测 ↓</a>'
    if any(b["label"] == "recovery" for b in batches):
        nav += '<a href="#recovery">中断补测 ↓</a>'
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'">
<title>RepoMind · 100 道真实 GitHub 问题</title><style>{base.STYLE}</style></head>
<body><main><header><div class="brand"><span class="mark">R/</span>RepoMind</div>
<small>SOL 100　/　工程实测</small><nav><a href="#first">首轮 ↓</a>{nav}<a href="#method">口径 ↓</a></nav></header>
<h1>从问题到可交付补丁</h1><p>固定 100 道 GitHub 历史问题 · OpenAI 官网 <code>{base.MODEL}</code> · 每题最多一次任务内修正</p>
{notes(batches)}
{sections}
<aside id="method"><h3>这份成绩衡量什么？</h3>
<p>取自 <a href="https://huggingface.co/datasets/nebius/SWE-rebench">SWE-rebench</a> 的问题与合并请求。按仓库分组，固定基线、题面、用例、依赖和 100 题分母。排除旧测仓库，限定短题面、可复现且原修复涉及单个 Python 实现文件的样本。不是排行榜，也不能推断模型训练时未见过公开题目。</p>
<p>解题时只提供题面和基线代码上下文。{review_note}评分文件、参考补丁、测试节点与测试输出不进提示；内部修正可见固定类别的失败反馈。首轮指一个完整任务，不是单次请求。失败题重测不回填。首轮完整交付率以全部 100 题为分母。</p>
<p>定位 4,000；任务内共享 28,000 输出 token（含推理），规划至多 {plan_limit}，编辑至多 12,000，修正最多 16,000。编辑耗用达到上限的 75% 或被截断时，修正降为低推理强度。截断只统计确有返回的截断信号；无回执不是零消耗。</p>
<p>入选前检查上游原版修复测试全红、选定回归全绿，参考修复后全绿。候选与交付复验用同一组节点，并非整个项目套件。交付还要求审批身份分离、浏览器下载、离线验包与新快照验证。审批为自动化验收，不代表上游采纳。证据包按轮次、题号列出补丁与记录。</p>
<p>冻结清单 SHA-256　<code>{PIN}</code></p></aside></main><script>{base.SCRIPT}</script></body></html>"""


def publish(first, out, retry=None, *, stability_log=None, recovery=None, guard=None):
    require(not guard or retry, "missing initial retry")
    require(not recovery or retry, "missing retry")
    out.parent.mkdir(parents=True, exist_ok=True)
    seen = set()
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        p = Path(tmp) / "scores"
        with zipfile.ZipFile(p.with_suffix(".zip"), "w") as z:
            batches = [audit_batch(z, first, seen)]
            if stability_log:
                record = stability(stability_log, first, batches[0])
                add(z, "stability.json", encode(record))
                batches[0]["stability"] = record
            if retry:
                batches.append(audit_batch(z, retry, seen, batches[0]))
                if recovery:
                    batches.append(audit_batch(z, recovery, seen, batches[1]))
                if guard:
                    checked = audit_batch(z, guard, seen, batches[0], guard=True)
                    prior = batches[-1]
                    ids = set(prior["cumulative_ids"]) | {
                        r["id"] for r in checked["results"] if r["ok"]
                    }
                    checked.update(
                        cumulative_ids=sorted(ids),
                        cumulative_delivered=len(ids),
                        cumulative_rate=len(ids) / 100,
                        cumulative_usage={
                            k: prior["cumulative_usage"][k] + checked["total_usage"][k]
                            for k in base.METRICS
                        },
                    )
                    batches.append(checked)
            for name, content in [
                ("index.html", render(batches).encode()),
                ("scores.json", encode(batches)),
            ]:
                add(z, name, content)
                p.with_suffix(Path(name).suffix).write_bytes(content)
        for ext in (".html", ".json", ".zip"):
            os.replace(p.with_suffix(ext), Path(str(out) + ext))
    for b in batches:
        if b.get("profile") == CRITIC:
            print("critic", b["critic"]["usage"], "combined", b["critic"]["combined_usage"])
        print(
            b["label"],
            b["delivered"],
            b["planned"],
            b["outcomes"],
            b["total_usage"],
            b["trace_counts"],
        )
    return batches


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first", type=Path)
    parser.add_argument("--retry", type=Path)
    parser.add_argument("--recovery", type=Path)
    parser.add_argument("--stability-log", type=Path)
    parser.add_argument("--guard", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    publish(
        args.first,
        args.out,
        args.retry,
        stability_log=args.stability_log,
        recovery=args.recovery,
        guard=args.guard,
    )
