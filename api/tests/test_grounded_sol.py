"""The grounded first pass sees only current inputs and never applies an approximate match."""

import json
from dataclasses import replace

import httpx
import pytest
from repomind import context_scope, evidence, grounded, rehearsal, snapshots, source_locator
from repomind.config import Config
from repomind.provider import EDIT, Proposal, Remote

from scripts import oss50_run as run


def cfg():
    return Config(
        demo=False,
        provider="openai",
        base_url=run.URL,
        model=run.MODEL,
        key="fixture",
        oss_benchmark=True,
        sol_grounded=True,
    )


def test_clean_profile_forbids_prior_knowledge():
    conf = cfg()
    assert conf.route_id not in {
        replace(conf, sol_grounded=False, sol_recovery=v).route_id for v in (True, False)
    }
    with pytest.raises(ValueError):
        source_locator.Locator(conf, {}, previous_path="x.py")
    with pytest.raises(ValueError):
        replace(conf, sol_recovery=True)
    with pytest.raises(ValueError):
        replace(conf, model="other")
    with pytest.raises(RuntimeError, match="expected_fresh_run"):
        run.run({"label": "retry"}, "fixture", 1, grounded=True)
    with pytest.raises(RuntimeError, match="expected_fresh_run"):
        run.run({"label": "first"}, "fixture", 1, previous="private", grounded=True)


def answer(body):
    return httpx.Response(
        200,
        json={
            "model": run.MODEL,
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(body)}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 2},
        },
    )


def test_protocol_and_grounded_names():
    record = {}

    def handle(req):
        data = json.loads(req.content)
        assert data["response_format"]["json_schema"]["strict"] is True
        assert data["reasoning_effort"] == "medium"
        assert str(req.url) == "https://api.openai.com/v1/chat/completions"
        payload = json.loads(data["messages"][1]["content"])
        assert set(payload) == {"question", "inventory"}
        return answer({"paths": ["a.py", "b.py"], "plan": ["Writer.render()", "no_such_symbol"]})

    loc = source_locator.Locator(cfg(), record, httpx.MockTransport(handle))
    assert loc("render", {"a.py": ["Writer", "render"], "b.py": ["render"]}) == ["a.py", "b.py"]
    assert record["focus"] == "render Writer"
    query = loc.query({"a.py": "pass", "b.py": "pass"}, "x" * 1300)
    assert len(query["prompt"]) <= 1500 and query["pinned_paths"] == ["a.py"]
    assert "no_such_symbol" not in query["prompt"] and "unsolved_path" not in record


def test_grounded_editor():
    def handle(req):
        data = json.loads(req.content)
        assert data["reasoning_effort"] == "medium" and data["store"] is False
        assert data["max_completion_tokens"] == 12000
        return answer(
            {"edits": [{"path": "a.py", "before": "a", "after": "b"}], "summary": "replace"}
        )

    agent = Remote(cfg(), lambda _: None, httpx.MockTransport(handle))
    assert agent.ask(EDIT, {"sources": {"a.py": "a"}}, Proposal).edits[0].after == "b"


def test_sparse_multi_window_spans_replay_and_disclosure():
    c = cfg()
    path = "model.py"
    pad = "# unrelated filler data\n" * 1150
    source = (
        "class Base:\n    def render(self): return 1\n"
        + pad
        + "class Child(Base):\n    def render(self): return 2\n"
        + pad
        + "class Leaf(Child):\n    def render(self): return 3\n"
    )
    files = {path: source, "excluded.py": "private_record = 1"}
    params = dict(
        files=files,
        revision=snapshots.digest(files),
        repo_id="demo",
        workspace="demo",
        actor="actor",
        provider=c.provider,
        model=c.model,
        route_id=c.route_id,
        excluded_paths=["excluded.py"],
        pinned_paths=[path],
        prompt="Focus: render Child\nCorrect inherited render methods.",
    )
    first = context_scope.prepare(**params)
    win = first.preview["pinned_windows"][0]
    assert 2 <= len(win["parts"]) <= 3 and len(win["text"]) <= 26_000
    assert "private_record" not in win["text"] and "return 2" in win["text"]
    assert grounded.GAP in win["text"]
    repeat = context_scope.prepare(**params)
    payload = {"sources": {path: win["text"]}}
    stage = evidence.capture(first, payload, "edit")
    assert stage == evidence.capture(repeat, payload, "edit")
    assert len(stage["windows"]) == len(win["parts"])
    assert all(s["pinned"] for s in stage["windows"])
    assert sum(s["characters"] for s in stage["windows"]) < len(win["text"])
    assert rehearsal.report(first, params["prompt"]).baseline.characters == len(win["text"])
    with pytest.raises(ValueError):
        evidence.capture(first, {"sources": {path: win["text"] + "!"}}, "repair")
    with pytest.raises(ValueError):
        grounded.segments(source, win["text"], list(reversed(win["parts"])))


@pytest.mark.parametrize(
    "old,new,expected",
    [
        ("left = 5", "x", "anchor_miss"),
        ("left", "z", "anchor_ambiguous"),
        ("left = 1", "left = 1", "anchor_unchanged"),
        ("result = left", "return 3", ""),
    ],
)
def test_anchor_diagnostics_are_not_replacements(old, new, expected):
    visible = "left = 1\nresult = left\n"
    problem = grounded.anchor_problem(
        {"a": visible + "withheld content"},
        {"a": visible},
        [{"path": "a", "before": old, "after": new}],
    )
    assert problem.split(":")[0] == expected and "withheld" not in problem


def test_overlapping_edits_and_gap_never_match():
    files = {"a": "a = 1\nb = 2"}
    first = {"path": "a", "before": "a = 1", "after": "a = 2"}
    assert grounded.anchor_problem(
        files, files, [first, {"path": "a", "before": "= 1", "after": "x"}]
    ).startswith("anchor_overlap:")
    shown = {"a": "a" + grounded.GAP + "1"}
    assert grounded.anchor_problem(files, shown, [first]).startswith("anchor_miss:")


def test_team_switch_is_off_by_default_and_tied_to_the_route(monkeypatch):
    monkeypatch.setenv("REPOMIND_PROVIDER", "openai")
    monkeypatch.setenv("REPOMIND_BASE_URL", run.URL)
    monkeypatch.setenv("REPOMIND_MODEL", run.MODEL)
    monkeypatch.setenv("REPOMIND_DEMO", "0")
    monkeypatch.setenv("REPOMIND_API_KEY", "fixture")
    monkeypatch.delenv("REPOMIND_SOL_EXCERPTS", raising=False)
    plain = Config.load(worker=True)
    assert not plain.sol_excerpts
    monkeypatch.setenv("REPOMIND_SOL_EXCERPTS", "1")
    active = Config.load(worker=True)
    assert active.sol_excerpts and active.route_id not in (plain.route_id, cfg().route_id)
    monkeypatch.setenv("REPOMIND_BASE_URL", "https://other.invalid")
    with pytest.raises(RuntimeError, match="EXCERPTS"):
        Config.load(worker=True)


def test_team_disclosure_repair_and_replay(tmp_path):
    import io
    import zipfile

    from fastapi.testclient import TestClient
    from repomind.api import create_app
    from repomind.handoff_check import verify
    from repomind.worker import work_once

    from api.tests.test_oss_feedback import configuration

    conf = replace(configuration(tmp_path), model=run.MODEL, oss_benchmark=False, sol_excerpts=True)
    path = "src/output.py"
    source = (
        "class First:\n    def show(self): return 'old'\n"
        + ("# alpha text\n" * 1210)
        + "class Last:\n    def show(self): return 'last'\n"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr(path, source)
        z.writestr("src/hidden.py", "def show(): return 'EXCLUDED_MARK'")
    calls = []

    def submit(req):
        payload = json.loads(json.loads(req.content)["messages"][1]["content"])
        assert "EXCLUDED_MARK" not in str(payload)
        calls.append(payload)
        if len(calls) == 1:
            return answer(dict(paths=[path], plan=["Update second implementation."]))
        text = payload["sources"][path]
        assert text == window["text"] and len(text) <= 11000 and grounded.GAP in text
        if len(calls) == 2:
            old = "return 'unknown_missing'"
        else:
            assert payload["diagnostic"].startswith("anchor_miss:")
            old = "return 'last'"
        return answer(
            dict(summary="Use new value", edits=[dict(path=path, before=old, after="return 'new'")])
        )

    with TestClient(create_app(conf), headers={"Authorization": "Bearer " + "a" * 32}) as api:
        repo = (
            api.post("/api/repos", files={"file": ("team.zip", buffer.getvalue())})
            .raise_for_status()
            .json()
        )
        query = dict(
            repo_id=repo["id"],
            prompt="Adjust Last.show not First.show",
            pinned_paths=[path],
            excluded_paths=["src/hidden.py"],
        )
        preview = api.post("/api/context/preview", json=query).raise_for_status().json()
        assert "single_pin" not in preview["limits"]
        window = preview["pinned_windows"][0]
        assert len(window["line_ranges"]) == len(window["parts"]) == 2
        for (a, b), (start, end) in zip(window["parts"], window["line_ranges"], strict=True):
            assert source[a:b] == "".join(source.splitlines(keepends=True)[start - 1 : end])
        body = dict(**query, mode="remote", confirm_remote=True, context_digest=preview["digest"])
        row = (
            api.post("/api/tasks", json=body, headers={"Idempotency-Key": "grounded-qa-001"})
            .raise_for_status()
            .json()
        )
        url = "/api/tasks/" + row["id"]
        assert work_once(
            replace(conf, key="fixture", keys={}),
            api.app.state.sessions,
            httpx.MockTransport(submit),
        )
        task = api.get(url).json()
        assert len(calls) == 3 and task["status"] == "pending_review"
        assert "unknown_missing" not in str(task)
        report = api.get(url + "/evidence").raise_for_status().json()
        assert report["status"] == "recorded"
        assert [[s["start"], s["end"]] for s in report["windows"]] == window["line_ranges"]
        api.post(
            url + "/review",
            json=dict(decision="approve", comment="fixture reviewed"),
            headers={"Authorization": "Bearer " + "b" * 32},
        ).raise_for_status()
        package = api.get(url + "/handoff").raise_for_status().content
        assert verify(package, expected={"context": preview["digest"]})["ok"]


def test_outages_are_not_selective_resampling():
    record = dict(
        id="fixture",
        ok=False,
        profile="grounded-v2",
        diagnosis="provider_timeout",
        usage=dict(calls=1, reported_calls=0),
        stage="failed",
        elapsed=4.0,
    )
    assert run.missing_receipt(record)
    for change in [
        dict(usage=dict(calls=1, reported_calls=1)),
        dict(diagnosis="test_failed"),
        dict(ok=True),
        dict(profile="v1"),
        dict(http=429),
        dict(candidate_checks=[dict(state="independent")]),
    ]:
        assert not run.missing_receipt({**record, **change})
