import json

import pytest
from repomind import change_gate
from repomind.snapshots import digest


def check(old, new, path="main.py"):
    return change_gate.assess({path: old}, {path: new})


def codes(report):
    return [issue["code"] for issue in report["findings"]]


def test_no_execution_and_identity():
    new = "raise Exception('DO NOT IMPORT')\n"
    report = check("x=1", new)
    assert report["verdict"] == "pass" and not report["executed_tests"]
    assert report["result_revision"] == digest({"main.py": new})
    assert report["schema"] == "repomind.gate/v1"
    assert report["total"] == report["omitted"] == 0
    assert "DO NOT IMPORT" not in json.dumps(report)


def test_unsupported_cannot_hide_block_and_never_leak_source():
    old = {"a.ts": "const x=0", "b.py": "x=1"}
    new = {"a.ts": "const x=1", "b.py": "x=1\nreturn private_data"}
    report = change_gate.assess(old, new)
    assert report == change_gate.assess(dict(reversed(old.items())), new)
    assert report["verdict"] == "block" and codes(report) == ["PY_INVALID", "UNSUPPORTED"]
    assert report["findings"][0]["line"] == 2
    assert "private_data" not in json.dumps(report)


@pytest.mark.parametrize(
    "source,target,expected",
    [
        ("x =", "x = 2", "review"),
        ("x=1", "x=eval(user_input)", "block"),
        ("x=eval(user_input)", "x=eval(other_input)", "pass"),
    ],
)
def test_difference_not_absolute(source, target, expected):
    assert check(source, target)["verdict"] == expected


def test_reject_nonproposals():
    with pytest.raises(ValueError):
        check("x=1", "x=1")
    with pytest.raises(ValueError):
        change_gate.assess({"ok.py": "x=1"}, {"renamed.py": "x=1"})


@pytest.mark.parametrize(
    "replacement,signal,verdict",
    [
        ("assert True", "TEST_TRIVIAL_ADDED", "block"),
        ("return; assert total == 2", "TEST_UNREACHABLE_ADDED", "block"),
        ("pytest.skip(); assert total == 2", "TEST_SKIP_ADDED", "review"),
        ("pass", "TEST_FEWER_ASSERTIONS", "review"),
        ("assert total == 3", None, "pass"),
    ],
)
def test_modified_assertions(replacement, signal, verdict):
    report = check("def test_calc(): assert total == 2", "def test_calc(): " + replacement)
    assert report["verdict"] == verdict
    assert codes(report) == ([signal] if signal else [])


def test_deleted_test_is_located_on_baseline():
    report = check("x=0\ndef test_x(): assert x==0\n", "x=1\n")
    finding = report["findings"][0]
    assert (finding["code"], finding["line"], finding["side"]) == ("TEST_REMOVED", 2, "before")


def test_analysis_limit_must_block():
    report = check("x=1", "\n".join(f"def test_{i}(): assert x" for i in range(81)))
    assert report["verdict"] == "block" and codes(report) == ["TEST_LIMIT"]


def test_public_class_method_and_async_regression():
    before = "class C:\n def f(self): pass\n def g(self): pass\n def _internal(self): pass"
    report = check(before, "class C:\n async def g(self): pass")
    assert codes(report) == ["API_KIND", "API_REMOVED"]
    assert report["findings"][1]["side"] == "before"
    assert report["verdict"] == "review"


def test_removing_class_does_not_multiply_findings():
    old = "class C:\n def f(self): pass\n def g(self): pass"
    assert codes(check(old, "x=0")) == ["API_REMOVED"]


def test_overloads_do_not_pick_last_definition():
    old = "def f(): pass\ndef f(): return 0"
    assert codes(check(old, old.replace("pass", "return 1"))) == ["API_OVERLOAD"]
    assert codes(check(old, old + "\n# note")) == []


def test_aggregate_limit_keeps_high_priority_results_first():
    before = "\n".join(f"def f{i}(): pass" for i in range(120))
    report = check(before, "exec(value)")
    assert report["total"] == 121 and report["omitted"] == 21
    assert len(report["findings"]) == 100
    assert codes(report)[0] == "PY_RISK"


@pytest.mark.parametrize(
    "old,new,signal",
    [
        ("a,b=1", "a,b", "API_REQUIRED"),
        ("a,*,b=1", "a,*,b", "API_REQUIRED"),
        ("a,b", "a,/,b", "API_KEYWORD"),
        ("a,b", "b,a", "API_ORDER"),
        ("a", "b=1,a=2", "API_ORDER"),
        ("a,b", "a,*,b", "API_POSITIONAL"),
        ("a,*more", "a", "API_VARIADIC"),
        ("a,**extra", "a", "API_VARIADIC"),
        ("a", "a,b=None", None),
        ("a", "a,*more,**extra", None),
        ("a,/,b", "a,b", None),
    ],
)
def test_signature_shape(old, new, signal):
    report = check(f"def f({old}): pass", f"def f({new}): pass")
    assert codes(report) == ([signal] if signal else [])


def test_property_conversion():
    assert codes(
        check("class C:\n def status(self): pass", "class C:\n @property\n def status(self): pass")
    ) == ["API_BINDING"]


@pytest.mark.parametrize(
    "setup",
    [
        "from fastapi import APIRouter as Router\nrouter=Router()",
        "import fastapi as f\nrouter=f.FastAPI()",
        "from flask import Blueprint\nrouter=Blueprint('a',__name__)",
    ],
)
def test_http_route_identity(setup):
    source = setup + "\n@router.get('/internal/name')\nasync def read(): pass"
    report = check(source, source.replace(".get(", ".post("))
    assert codes(report) == ["API_ROUTE"]
    assert report["findings"][0]["line"] == 3
    assert "/internal/name" not in json.dumps(report)
    assert codes(check(source, source.replace(".get(", ".get(path="))) == []


def test_http_suppresses_unrelated_decorators_and_reassignments():
    before = (
        "import flask\nrouter=flask.Flask('x')\nrouter=cache\n@router.get('/v1')\ndef f(): pass"
    )
    assert codes(check(before, before.replace("v1", "v2"))) == []


@pytest.mark.parametrize(
    "raw", ['{"x":1,"x":2}', '{"x":NaN}', "[1,]", '{"x":Infinity}', "[1" + "[" * 2000]
)
def test_strict_json_rejects_ambiguous_input(raw):
    report = check("{}", raw, "schema.json")
    assert codes(report) == ["JSON_INVALID"] and report["verdict"] == "block"


def test_nested_json_contract():
    before = '{"item":{"properties":{"private":{"type":"integer"}},"old":0,"flag":true}}'
    after = '{"item":{"properties":{"private":{"type":"integer"}},"flag":1,"required":["private"]}}'
    report = check(before, after, "schema.json")
    assert codes(report) == ["JSON_REMOVED", "JSON_REQUIRED", "JSON_TYPE"]
    assert "private" not in json.dumps(report)
    assert codes(check('{"value":2}', '{"value":2.5,"new":false}', "config.json")) == []
    assert codes(check("{", "{}", "invalid.json")) == ["JSON_BASELINE"]


@pytest.mark.parametrize(
    "comment",
    [
        "# noqa: F401",
        "# type: ignore[arg-type]",
        "# pragma: no cover",
        "# pylint: disable=unused-argument",
        "# ruff: noqa",
        "# nosec B101",
    ],
)
def test_new_suppression_directive(comment):
    report = check("x=1", "x=1\nx=2 " + comment)
    assert codes(report) == ["PY_SUPPRESS"]
    assert report["findings"][0]["line"] == 2


def test_suppression_delta_is_multiset_not_substring():
    a = "x=1 # noqa"
    assert codes(check(a, "# doc\n" + a + "\ny='# noqa'")) == []
    assert codes(check(a, a + "\n" + a)) == ["PY_SUPPRESS"]
    assert codes(check(a, a.replace("x=1", "y=2"))) == ["PY_SUPPRESS"]


def test_monotone_policy_and_digest():
    a = {"core/api.py": "x=1", "core2/api.py": "x=1"}
    b = dict.fromkeys(a, "x=2")
    policy = {
        "schema": "repomind.gate-policy/v1",
        "review_paths": ["core/"],
        "block_paths": ["core/api.py"],
    }
    report = change_gate.assess(a, b, policy=policy)
    assert report["verdict"] == "block" and codes(report) == ["POLICY_PATH"]
    assert report["findings"][0]["path"] == "core/api.py"
    assert report["policy_digest"] != change_gate.assess(a, b)["policy_digest"]
    policy["review_paths"] *= 2
    assert change_gate.assess(a, b, policy=policy) == report
    policy.pop("block_paths")
    assert change_gate.assess(a, b, policy=policy)["verdict"] == "review"
    b["core/api.py"] = "return"
    assert change_gate.assess(a, b, policy=policy)["verdict"] == "block"


@pytest.mark.parametrize(
    "raw",
    [
        "null",
        '{"schema":"unknown"}',
        '{"schema":"repomind.gate-policy/v1","disable":[]}',
        '{"schema":"repomind.gate-policy/v1","block_paths":["../"]}',
        '{"schema":"repomind.gate-policy/v1","review_paths":["*"]}',
        '{"schema":"repomind.gate-policy/v1","block_paths":[],"block_paths":[]}',
        '{"schema":"repomind.gate-policy/v1","block_paths":"x"}',
    ],
)
def test_reject_malformed_policy(raw):
    from repomind import change_gate_policy

    with pytest.raises(ValueError):
        change_gate_policy.read(raw.encode())
