from hashlib import sha256

import pytest
from repomind import contract_rules as rules

from scripts.oss100_report import contract_summary, verify_execution

OK = ["pass"] * 3


@pytest.mark.parametrize(
    ("text", "label"),
    [
        ("Serialize objects without a lossy conversion", "roundtrip"),
        ("Warning for a legal name", "validation"),
        ("Avoid duplicates in sequences", "ordering"),
        ("Expand supported argument set", "dispatch"),
        ("CRLF in files", "representation"),
        ("Invalidate cached state", "state"),
        ("Unknown operation", "interface"),
        ("Preserve time units", "boundary"),
    ],
)
def test_contract_evidence_is_bounded(text, label):
    assert label in rules.facets(text)
    assert 1 <= len(rules.facets(text)) <= 3


@pytest.mark.parametrize(
    "s",
    [
        "",
        "try:",
        "assert 1",
        "import f\nassert f.x",
        "import lib\nx=lib.run()\nassert x==x",
        "import f\ndef dormant():\n assert f.api()",
    ],
)
def test_vacuous_or_dormant(s):
    assert rules.fingerprint(s) is None


def test_literal_repetition():
    shape = rules.fingerprint("import f\nassert f.encode('x')=='x'")
    assert shape and shape == rules.fingerprint("import f\nassert f.encode('y')=='y'")
    assert shape != rules.fingerprint("import f\nassert f.decode(f.encode('y'))=='y'")


def example():
    trace = dict(
        tests=["one", "two", "three"],
        baseline=["assertion", "assertion", "pass"],
        rounds=[dict(hashes=["a" * 64, "b" * 64], static=0, selected=1, results=[OK, OK])],
    )
    challenge = dict(
        category="independent",
        strategy="reinterpret",
        control=None,
        rounds=[dict(observed=[None, None], differential=["unknown", "unknown"], mutant=None)],
    )
    contract = dict(
        bridges=["lib/peer.py"],
        facets=["interface"],
        strategy="missing_requirement",
        baseline=["assertion", "pass"],
        probes=[dict(source=x, sha256=sha256(x.encode()).hexdigest()) for x in ("four", "five")],
        rounds=[dict(results=[["assertion", "pass"], ["pass", "pass"]], prior=0, selected=1)],
    )
    return trace, challenge, contract


def audit(trace, challenge, contract):
    screening = [dict(candidates=[dict(state="viable")] * 2, selected=0)]
    return verify_execution(
        trace, screening, dict(ok=False), challenge=challenge, contract=contract
    )


def test_replay():
    t, c, v = example()
    assert audit(t, c, v)["rounds"][0]["selected"] == 1
    assert contract_summary([dict(contract=v)]) == dict(
        tasks=1, bridged=1, tests=2, repairs=1, swaps=1
    )
    v["rounds"][0]["results"][0] = ["pass"] * 2
    assert rules.escalation("independent", t, v) == "shared_assumption"


@pytest.mark.parametrize(
    "field",
    [
        "digest",
        "source",
        "identity",
        "candidate",
        "old",
        "result",
        "strategy",
        "paths",
        "facets",
        "extra",
        "baseline",
    ],
)
def test_ledger_rejects_tampering(field):
    trace, challenge, v = example()
    row = v["rounds"][0]
    if field == "digest":
        v["probes"][0]["sha256"] = "e" * 64
    elif field == "source":
        v["probes"][0]["source"] += "!"
    elif field == "identity":
        row["results"][1] = None
    elif field == "candidate":
        row["selected"] = 0
    elif field == "old":
        row["prior"] = 1
    elif field == "result":
        row["results"][0] = ["pass"] * 2
    elif field == "strategy":
        v["strategy"] = "shared_assumption"
    elif field == "paths":
        v["bridges"] = ["../wrong.py"]
    elif field == "facets":
        v["facets"] = ["unknown"]
    elif field == "extra":
        v["raw"] = "rejected"
    else:
        v["baseline"] = ["invalid"]
    with pytest.raises(ValueError):
        audit(trace, challenge, v)


@pytest.mark.parametrize(
    ("test", "expected"),
    [
        (["error", "pass"], 0),
        (["invalid", "pass"], 0),
        (["assertion", "pass"], 1),
        (["exception", "pass"], 1),
        (["pass", "assertion"], 1),
        (["pass", "pass"], 0),
    ],
)
def test_extra_checks_rank_measurable_results_only(test, expected):
    assert (
        rules.contract_rank(
            OK, [OK, OK], 0, ["unknown", "unknown"], ["assertion", "pass"], [test, ["pass", "pass"]]
        )
        == expected
    )


def test_locator_boilerplate_cannot_invent_a_contract():
    assert rules.facets("Missing value\nEdit ONE implementation file only; preserve ordering.") == [
        "validation"
    ]
