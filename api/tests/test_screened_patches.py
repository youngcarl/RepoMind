import json
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from repomind import behavior_probe as probe
from repomind import context_scope, flow, sandbox, screening, snapshots
from repomind.config import Config
from repomind.provider import Candidates

SOURCE = "def choose(x, flag=False):\n    return x or None\n"
FILES = {"core.py": SOURCE}
PLAN = dict(
    paths=["core.py"],
    trigger="choose(0)",
    expected="zero",
    control="choose(None)",
    unchanged="None",
    constraint="falsey numbers",
    witness="return x or None",
)


def proposal(after, before="return x or None", path="core.py"):
    return dict(summary="fix", edits=[dict(path=path, before=before, after=after)])


def config():
    return Config(
        provider="openai",
        base_url="https://api.openai.com/v1",
        model="gpt-6.2-sol",
        key="fixture",
        demo=False,
        oss_benchmark=True,
        sol_grounded=True,
        sol_screen=True,
    )


@pytest.mark.parametrize(
    "expr,out",
    [
        ("choose(0)", "shape fits; default flag"),
        ("choose(x=1, flag=True)", "shape fits"),
        ("choose()", "shape mismatch"),
        ("choose(x=0,unknown=1)", "shape mismatch"),
        ("choose(**opts)", "dynamic"),
        ("f(x)", "definition not visible"),
        ("broken[", "unknown"),
    ],
)
def test_static_calls(expr, out):
    assert probe.shape(expr, [SOURCE]) == out


def test_unknown_and_multiple_do_not_fabricate_evidence():
    p = probe.ProbePlan(**(PLAN | dict(witness="hidden()", control=PLAN["trigger"])))
    steps = probe.verify(p, {"a": SOURCE, "b": SOURCE})
    assert "hidden()" not in str(steps) and "not confirmed" in str(steps)
    assert "duplicate" in steps[-1] and "multiple definitions" in steps[-1]
    assert probe.shape("obj.a(1)", ["  def a(self,\n x, /, *, z):\n"]) == "shape mismatch"


@pytest.mark.parametrize(
    "bad,state",
    [
        (proposal("return ( "), "static"),
        (proposal("return 1", before="unknown"), "anchor"),
        (proposal("return 1", path="not_seen.py"), "scope"),
        (proposal("return x or None # noop"), "viable"),
    ],
)
def test_alternative_when_primary_is_defective(bad, state):
    opts = Candidates(primary=bad, alternative=proposal("return x"))
    rows = []
    with screening.observe(rows):
        winner, meta = screening.select(opts, FILES, FILES)
    assert winner == opts.alternative and meta["state"] == "viable"
    assert rows[0]["selected"] == 1 and rows[0]["candidates"][0]["state"] == state
    assert "return" not in str(rows)


def test_screening_gates_and_repeated_patch():
    opts = Candidates(
        primary=proposal("return x"), alternative=proposal("return x if x is not None else None")
    )
    assert screening.select(opts, FILES, FILES)[0] == opts.primary
    _, prev = sandbox.validate_edits(FILES, [x.model_dump() for x in opts.primary.edits])
    assert screening.select(opts, FILES, FILES, prior=prev)[0] == opts.alternative
    dupe = Candidates(primary=opts.primary, alternative=opts.primary)
    assert screening.select(dupe, FILES, FILES)[0] == opts.primary
    invalid = Candidates(primary=proposal("x", "miss"), alternative=None)
    assert screening.select(invalid, FILES, FILES)[1] == dict(state="anchor")


def test_isolated_routes():
    c = config()
    plain = replace(c, sol_screen=False)
    team = replace(c, oss_benchmark=False, sol_grounded=False, sol_excerpts=True)
    assert (
        len(
            {
                c.route_id,
                plain.route_id,
                replace(plain, sol_semantic=True).route_id,
                team.route_id,
                replace(team, sol_screen=False).route_id,
            }
        )
        == 5
    )
    for bad in [
        dict(sol_semantic=True),
        dict(sol_refine=True),
        dict(sol_grounded=False),
        dict(sol_legacy=True),
    ]:
        with pytest.raises(ValueError):
            replace(c, **bad)


def test_real_graph_one_verifier_call_per_round_and_no_hidden_disclosure():
    c = config()
    files = {**FILES, "excluded.py": "private_constant=5"}
    task = SimpleNamespace(
        mode="remote",
        id="task",
        repo_id="r",
        workspace="w",
        requested_by="a",
        prompt="Preserve zero for choose(0)",
        model=c.model,
        route_id=c.route_id,
    )
    repo = SimpleNamespace(
        sample=False, files=files, revision=snapshots.digest(files), workspace="w", id="r"
    )
    p = context_scope.prepare(
        files=files,
        revision=repo.revision,
        repo_id="r",
        workspace="w",
        actor="a",
        prompt=task.prompt,
        provider=c.provider,
        model=c.model,
        route_id=c.route_id,
        excluded_paths=["excluded.py"],
        pinned_paths=["core.py"],
    )
    task.scope = SimpleNamespace(
        task_id=task.id,
        provider=c.provider,
        excluded_paths=["excluded.py"],
        pinned_paths=["core.py"],
        digest=p.preview["digest"],
    )
    calls = []
    first = proposal("return x if x == 0 else (x or None)")

    def handler(req):
        body = json.loads(req.content)
        assert "private_constant" not in str(body)
        calls.append(body)
        answers = [
            PLAN,
            dict(primary=proposal("return ( "), alternative=first),
            dict(primary=first, alternative=proposal("return x")),
        ]
        return httpx.Response(
            200,
            json=dict(
                model=c.model,
                choices=[
                    dict(
                        finish_reason="stop",
                        message=dict(content=json.dumps(answers[len(calls) - 1])),
                    )
                ],
                usage=dict(prompt_tokens=50, completion_tokens=50),
            ),
        )

    tried = []

    def check(patch):
        tried.append(patch)
        return "independent" if len(tried) == 1 else None

    rows = []
    with screening.observe(rows):
        result = flow.investigate(
            c,
            task,
            repo,
            lambda *a, **kw: None,
            httpx.MockTransport(handler),
            candidate_check=check,
        )
    assert [r["reason"] for r in rows] == ["validity", "validity"]
    assert (
        len(set(tried)) == len(tried) == 2
        and result["diff"] == tried[1]
        and not result["diagnostic"]
    )
    assert [b["response_format"]["json_schema"]["name"] for b in calls] == [
        "ProbePlan",
        "Candidates",
        "Candidates",
    ]
    assert all(b["reasoning_effort"] == "medium" for b in calls)
    assert "shape fits" in calls[1]["messages"][-1]["content"]
