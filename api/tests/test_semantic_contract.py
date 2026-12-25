import json
from dataclasses import replace

import httpx
import pytest
from repomind import context_scope, contracts, evidence, snapshots
from repomind.config import Config
from repomind.flow import _context
from repomind.inference_budget import observe
from repomind.provider import EDIT, PLAN, Proposal, Remote, Selection

from scripts.oss100_report import verify_trace


def config():
    return Config(
        provider="openai",
        base_url="https://api.openai.com/v1",
        model="gpt-6.2-sol",
        key="dummy",
        demo=False,
        oss_benchmark=True,
        sol_grounded=True,
        sol_semantic=True,
    )


def test_semantic_wire_receipts():
    bodies = []

    def handle(req):
        body = json.loads(req.content)
        bodies.append(body)
        assert str(req.url) == "https://api.openai.com/v1/chat/completions"
        assert body["store"] is False and body["response_format"]["json_schema"]["strict"]
        messages = [
            dict(plan=["convert"], paths=["a.py"]),
            dict(
                entry="convert(1)",
                outcome="2",
                preserve="zero",
                boundary="empty",
                implementation="convert",
                paths=["a.py"],
            ),
            dict(summary="change", edits=[dict(path="a.py", before="x", after="y")]),
        ]
        return httpx.Response(
            200,
            json={
                "model": "gpt-6.2-sol",
                "choices": [
                    dict(
                        finish_reason="stop",
                        message=dict(content=json.dumps(messages[min(2, len(bodies) - 1)])),
                    )
                ],
                "usage": dict(prompt_tokens=100, completion_tokens=200),
            },
        )

    c = config()

    def client():
        return Remote(c, lambda _: None, httpx.MockTransport(handle))

    trace = []
    with observe(trace):
        locator = client()
        locator.ask("find", dict(question="convert", inventory={}), Selection)
        worker = client()
        plan = worker.ask(PLAN, dict(task="convert", inventory=["a.py"]), Selection)
        assert len(plan.plan) == 5 and "zero" in plan.plan[2]
        for _ in range(2):
            worker.ask(EDIT, dict(task="convert", plan=plan.plan, sources={"a.py": "x"}), Proposal)
    assert [b["response_format"]["json_schema"]["name"] for b in bodies] == [
        "Selection",
        "BehaviorPlan",
        "Proposal",
        "Proposal",
    ]
    assert [b["reasoning_effort"] for b in bodies] == ["medium", "medium", "high", "medium"]
    row = dict(ok=True, profile="semantic-v5", usage=worker.usage, locator_usage=locator.usage)
    verify_trace(trace, row)
    with pytest.raises(ValueError):
        verify_trace(trace, dict(row, profile="budget-v3"))


def test_plan_is_validated_not_only_prompted():
    fields = dict(
        entry="entry",
        outcome="out",
        preserve="x",
        boundary="y",
        implementation="change",
        paths=["src.py"],
    )
    for bad in [
        dict(outcome=" "),
        dict(paths=[]),
        dict(implementation="x" * 231),
        dict(extra="ignored"),
    ]:
        with pytest.raises(ValueError):
            contracts.BehaviorPlan.model_validate(fields | bad)
    c = config()
    with pytest.raises(ValueError):
        replace(c, sol_refine=True)
    with pytest.raises(ValueError):
        replace(c, sol_grounded=False)
    assert c.route_id != replace(c, sol_semantic=False).route_id
    team = replace(c, sol_grounded=False, oss_benchmark=False, sol_excerpts=True)
    assert team.route_id != c.route_id
    assert team.route_id != replace(team, sol_semantic=False).route_id


def test_semantic_cross_file_and_exact_replay():
    c = config()
    files = {
        "entry.py": "from support import convert\n"
        + "# comment line\n" * 2000
        + "def main(x):\n    return convert(x)\n",
        "support.py": "def convert(x): return x\n",
        "private.py": "def hidden(): return 3\n",
    }
    prepared = context_scope.prepare(
        files=files,
        revision=snapshots.digest(files),
        repo_id="case",
        workspace="qa",
        actor="A",
        prompt="Focus: main\nmain convert",
        provider=c.provider,
        model=c.model,
        route_id=c.route_id,
        excluded_paths=["private.py"],
        pinned_paths=["entry.py"],
    )
    sources = _context(
        prepared.files, ["support.py"], prepared.refs, prepared.preview["pinned_windows"]
    )
    assert "def main" in sources["entry.py"] and len(sources["entry.py"]) <= 20_000
    assert sources["support.py"] == files["support.py"] and "private.py" not in sources
    assert sum(map(len, sources.values())) <= 26_000
    record = evidence.capture(prepared, dict(sources=sources), "edit")
    assert {r["path"] for r in record["windows"]} == set(sources)


def test_hints_do_not_leak_private_helper_names():
    edits = [dict(before="return x", after="return self._secret_helper(x)")]
    hint = contracts.failure_hint(edits, {})
    assert "private helper" in hint and "_secret_helper" not in hint
    assert "private helper" not in contracts.failure_hint(
        edits, {"impl.py": "def _secret_helper(x): pass"}
    )
