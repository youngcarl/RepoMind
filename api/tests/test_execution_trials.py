import json
import threading
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from repomind import context_scope, flow, screening, snapshots
from repomind import execution_trials as et
from repomind.config import Config
from repomind.probe_rank import rank

from scripts.oss100_report import execution_summary, verify_execution

PLAN = dict(
    paths=["core.py"],
    trigger="choose(0)",
    expected="zero",
    control="choose(None)",
    unchanged="None",
    constraint="falsey values",
    witness="return x or None",
    reproduction="from core import choose\nassert choose(0)==0",
    boundary="from core import choose\nassert choose('')==''",
    preservation="from core import choose\nassert choose(None) is None",
)
SOURCE = "def choose(x):\n    return x or None\n"


@pytest.mark.parametrize(
    "left,right,fallback,expected",
    [
        (["assertion", "pass", "pass"], ["pass", "pass", "pass"], 0, 1),
        (["pass", "pass", "pass"], ["pass", "pass", "exception"], 1, 0),
        (["pass", "exception", "pass"], ["assertion", "pass", "pass"], 1, 0),
        (["error", "error", "pass"], ["pass", "pass", "pass"], 0, 0),
        (["pass", "invalid", "pass"], ["pass", "pass", "pass"], 0, 0),
        (["pass"] * 3, ["pass"] * 3, 1, 1),
        (None, ["pass"] * 3, 1, 1),
    ],
)
def test_rank(left, right, fallback, expected):
    assert rank(["assertion", "exception", "pass"], [left, right], fallback) == expected


def test_exceptions_never_disclose_or_fake_a_pass():
    def runner(*args):
        raise RuntimeError("private")

    trace = {}
    with et.bind(runner, trace):
        trial = et.current()
        plan = et.TrialPlan(**PLAN)
        assert "private" not in trial.calibrate(plan)
        assert trace["baseline"] == ["error"] * 3
        with pytest.raises(ValueError):
            trial.calibrate(plan)
    assert et.current() is None
    with pytest.raises(ValueError):
        verify_execution({}, [], dict(ok=True))


def test_real_graph_parallel_independent_rank_before_oracle():
    c = Config(
        provider="openai",
        base_url="https://api.openai.com/v1",
        model="gpt-6.2-sol",
        key="fixture",
        demo=False,
        oss_benchmark=True,
        sol_grounded=True,
        sol_screen=True,
        sol_execute=True,
    )
    assert c.route_id != replace(c, sol_execute=False).route_id
    with pytest.raises(ValueError):
        replace(c, sol_screen=False)
    files = {"core.py": SOURCE, "excluded.py": "private_constant=1"}
    task = SimpleNamespace(
        mode="remote",
        id="task",
        repo_id="r",
        workspace="w",
        requested_by="a",
        prompt="Preserve zero",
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
    with pytest.raises(flow.FlowError, match="隔离"):
        flow.investigate(c, task, repo, lambda *a, **kw: None)

    def proposal(after):
        return dict(
            summary="fix", edits=[dict(path="core.py", before="return x or None", after=after)]
        )

    calls = []

    def handler(req):
        body = json.loads(req.content)
        assert "private_constant" not in str(body)
        calls.append(body)
        answers = [PLAN, dict(primary=proposal("return x or 0"), alternative=proposal("return x"))]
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

    checked = []
    rendezvous = threading.Barrier(2, timeout=4)
    calls_to_runner = []

    def runner(visible, diff, probes):
        assert tuple(PLAN[k] for k in et.KINDS) == probes
        calls_to_runner.append(diff)
        if diff is None:
            assert not visible
            return ("assertion", "assertion", "pass")
        assert visible == {"core.py": SOURCE}
        rendezvous.wait()
        return ("pass", "assertion", "assertion") if "return x or 0" in diff else ("pass",) * 3

    trace = {}
    decisions = []
    with et.bind(runner, trace), screening.observe(decisions):
        result = flow.investigate(
            c,
            task,
            repo,
            lambda *a, **kw: None,
            httpx.MockTransport(handler),
            candidate_check=checked.append,
        )
    assert len(checked) == 1 and result["diff"] == checked[0] and "return x or 0" not in checked[0]
    assert len(calls_to_runner) == 3 and calls_to_runner[0] is None
    assert [b["response_format"]["json_schema"]["name"] for b in calls] == [
        "TrialPlan",
        "PairedCandidates",
    ]
    assert "reproduction=assertion" in calls[1]["messages"][-1]["content"]
    assert "from core import" not in calls[1]["messages"][-1]["content"]
    row = dict(ok=True, patch=trace["rounds"][0]["hashes"][1])
    valid = verify_execution(trace, decisions, row)
    summary = execution_summary([dict(execution=valid)])
    assert summary == dict(
        tasks=1, tests=3, red=2, green=1, parallel=1, rounds=1, selected_alt=1, result_swaps=1
    )
    for tamper in [
        dict(selected=0),
        dict(static=1),
        dict(hashes=[None, None]),
        dict(results=[None, None]),
    ]:
        invalid = deepcopy(trace)
        invalid["rounds"][0].update(tamper)
        with pytest.raises(ValueError):
            verify_execution(invalid, decisions, row)
    with pytest.raises(ValueError):
        verify_execution(trace, decisions, dict(ok=True, patch="0" * 64))
