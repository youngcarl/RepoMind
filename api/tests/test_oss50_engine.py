"""The public locator consumes only declarations; grading inputs never enter its payload."""

import json
from dataclasses import replace

import httpx
import pytest
from repomind import source_locator
from repomind.config import Config
from repomind.provider import PLAN, ProviderError, Remote, Selection

from scripts import oss50_box as box
from scripts import oss50_run as run


def cfg():
    return Config(
        demo=False,
        oss_benchmark=True,
        provider="openai",
        model="gpt-6.2-sol",
        base_url="https://api.openai.com/v1",
        key="fixture",
    )


def completion(model):
    return httpx.Response(
        200,
        json={
            "model": model,
            "choices": [
                dict(
                    finish_reason="stop",
                    message=dict(
                        content=json.dumps(
                            dict(paths=["invented.py", "code.py"], plan=["find", "not_from_source"])
                        )
                    ),
                )
            ],
            "usage": {"prompt_tokens": 90, "completion_tokens": 12},
        },
    )


def test_only_official_sol_and_existing_symbols():
    record = {}

    def handle(request):
        body = json.loads(request.content)
        assert str(request.url) == "https://api.openai.com/v1/chat/completions"
        assert body["model"] == box.MODEL
        assert body["store"] is False and body["reasoning_effort"] == "low"
        assert "temperature" not in body and "max_tokens" not in body
        assert set(json.loads(body["messages"][1]["content"])) == {"question", "inventory"}
        return completion(box.MODEL)

    locator = source_locator.Locator(cfg(), record, httpx.MockTransport(handle))
    assert locator("resolve query", {"code.py": ["find", "update"]}) == ["code.py"]
    assert record["focus"] == "find" and record["usage"]["reported_calls"] == 1
    query = locator.query({"code.py": "def find(): pass"}, "a" * 1300)
    assert len(query["prompt"]) <= 1500 and "not_from_source" not in query["prompt"]
    assert query["pinned_paths"] == ["code.py"]


def test_refuse_mismatched_model_and_non_official_route():
    with pytest.raises(ValueError):
        source_locator.Locator(Config(), {})
    client = Remote(cfg(), lambda u: None, httpx.MockTransport(lambda req: completion("other")))
    with pytest.raises(ProviderError, match="mismatch"):
        client.ask(PLAN, {}, Selection)


@pytest.mark.parametrize(
    "bad", ["skip", "missing", "extra", "error", "wrong_exit", "fail", "baseline_pass"]
)
def test_require_all_exact_nodes_without_skips(bad):
    c = dict(fail=["new"], keep=["old"])
    base = dict(code=1, items=dict(new="failed", old="passed"))
    assert box.verdict(c, base, baseline=True)["native"] == 2
    success = dict(code=0, items=dict(old="passed", new="passed"))
    assert box.verdict(c, success)["native"] == 2
    if bad == "baseline_pass":
        with pytest.raises(RuntimeError):
            box.verdict(c, success, baseline=True)
        return
    if bad == "wrong_exit":
        success["code"] = 1
    elif bad == "missing":
        del success["items"]["old"]
    elif bad == "extra":
        success["items"]["other"] = "passed"
    else:
        success["items"]["new"] = bad
    with pytest.raises(RuntimeError):
        box.verdict(c, success)


def test_first_run_cannot_shrink_or_duplicate():
    for entries in ([dict(id=str(i)) for i in range(49)], [dict(id="same")] * 50, []):
        with pytest.raises(RuntimeError):
            run.load_cases(dict(label="first", model=box.MODEL, cases=entries))


def test_case_filter_cannot_silently_change_controls():
    m = dict(
        fail=["issue"],
        keep=["regression"],
        baseline=dict(outcomes=dict(issue="failed", regression="passed")),
        reference=dict(outcomes=dict(issue="passed", regression="passed")),
    )
    assert run.controls(m)
    for bad in (dict(keep=[]), dict(fail=[]), dict(keep=["issue"]), dict(reference=m["baseline"])):
        with pytest.raises(RuntimeError):
            run.controls({**m, **bad})


def test_sol_strict_schema_and_separate_route():
    from repomind.provider import Proposal, structured_format

    strict = replace(cfg(), sol_recovery=True)
    assert strict.route_id != cfg().route_id
    with pytest.raises(ValueError):
        replace(strict, model="gpt-5.4")

    def handle(req):
        body = json.loads(req.content)
        assert body["store"] is False
        assert body["model"] == "gpt-6.2-sol" and body["reasoning_effort"] == "medium"
        assert body["response_format"] == structured_format(Selection)
        return completion(strict.model)

    Remote(strict, lambda u: None, httpx.MockTransport(handle)).ask(PLAN, {}, Selection)
    spec = structured_format(Proposal)["json_schema"]
    assert spec["strict"] and spec["schema"]["additionalProperties"] is False
    assert spec["schema"]["properties"]["edits"]["minItems"] == 1
    assert spec["schema"]["$defs"]["Edit"]["additionalProperties"] is False


def test_scoped_recovery_resolves_owner_and_evidence():
    from repomind import context_scope, evidence, indexer, snapshots

    target = "module.py"
    code = (
        "class A:\n    def fix(self): return 0\n"
        + "# other path\n" * 2500
        + "class B:\n    def fix(self): return 1\n"
    )
    files = {target: code, "secret.py": "def fix(): return 9"}
    visible = {target: code}
    graph = indexer.build_index(visible)
    refs = indexer.pinned_evidence(visible, graph, "A.fix", [target])
    assert source_locator.refocus(visible, graph, refs, target, "Focus: fix\nissue") is refs
    assert source_locator.refocus(visible, graph, refs, target, "Focus: fix B 1000\nissue") is refs
    prompt = "Focus: fix B\nFix the second implementation."
    prepared = context_scope.prepare(
        files=files,
        revision=snapshots.digest(files),
        repo_id="demo",
        workspace="demo",
        actor="actor",
        prompt=prompt,
        provider="openai",
        model=cfg().model,
        route_id=replace(cfg(), sol_recovery=True).route_id,
        excluded_paths=["secret.py"],
        pinned_paths=[target],
    )
    assert prepared.refs[0]["symbol"] == "B.fix"
    item = prepared.preview["pinned_windows"][0]
    assert "return 0" not in item["text"] and "return 1" in item["text"]
    assert "secret.py" not in prepared.preview["inventory"]
    assert (
        evidence.editing(visible, prepared.refs, {target: item["text"]}, [target])[0]["path"]
        == target
    )


@pytest.mark.parametrize(
    "code,rows",
    [(2, {}), (3, {"a": "passed"}), (1, {"a": "error"}), (0, {"a": "skipped"}), (1, {})],
)
def test_non_behavioral_pytest_failure_is_unavailable(code, rows):
    with pytest.raises(RuntimeError, match="unavailable"):
        box.verdict(dict(fail=["a"], keep=[]), dict(code=code, items=rows))


def test_stopped_batch_accounts_for_never_started_rows(monkeypatch, tmp_path):
    from contextlib import nullcontext

    rows = [
        dict(id=str(i), project="fixture", revision=str(i), issue="public", fixture_sha256="hash")
        for i in range(3)
    ]
    monkeypatch.setattr(run, "B", tmp_path)
    monkeypatch.setattr(run, "load_cases", lambda m: [(x, x) for x in rows])
    monkeypatch.setattr(run.bench.live, "database", lambda: nullcontext("test"))

    def blocked(db, folder, public, c, key, alt, previous_path):
        record = dict(run.initial(public), http=429, elapsed=1.0)
        box.atomic(folder / "report.json", record)
        return record

    monkeypatch.setattr(run, "one", blocked)
    assert not run.run(dict(label="first"), "fake", 1)
    saved = run.read(next((tmp_path / "runs").glob("*/report.json")))
    assert saved["attempted"] == 1 and saved["planned"] == 3 and len(saved["results"]) == 3
    assert all(x["stage"] == "not_attempted" and "usage" not in x for x in saved["results"][1:])


@pytest.mark.parametrize("official", [True, False])
def test_regular_team_sol_uses_structured_protocol_only_on_official_route(official):
    base = cfg().base_url if official else "https://example.invalid/v1"
    conf = replace(cfg(), oss_benchmark=False, base_url=base)
    assert conf.route_id not in (cfg().route_id, replace(cfg(), sol_recovery=True).route_id)

    def handle(request):
        data = json.loads(request.content)
        assert str(request.url) == base + "/chat/completions"
        if official:
            assert data["response_format"]["type"] == "json_schema"
            assert data["store"] is False and data["reasoning_effort"] == "medium"
            assert "max_completion_tokens" in data and "max_tokens" not in data
        else:
            assert "response_format" not in data and "max_completion_tokens" not in data
        return completion(conf.model)

    Remote(conf, lambda _: None, httpx.MockTransport(handle)).ask(PLAN, {}, Selection)


def test_ungrounded_recovery_keeps_second_route_without_inventing_paths():
    files = {"one.py": "pass", "two.py": "pass"}
    rec = {"paths": ["one.py", "missing.py", "two.py"], "focus": ""}
    loc = source_locator.Locator(replace(cfg(), sol_recovery=True), rec, alternate=True)
    query = loc.query(files, "x" * 1300)
    assert len(query["prompt"]) <= 1500 and query["pinned_paths"] == list(files)
    rec["focus"] = "existing_method"
    assert loc.query(files, "short")["pinned_paths"] == ["one.py"]
    assert source_locator.Locator(cfg(), rec).query(files, "same")["pinned_paths"] == ["one.py"]


def test_negative_hint_is_bound_to_the_prior_patch_and_filtered(tmp_path):
    item = "check"
    folder = tmp_path / item
    patch = b"--- a/code.py\n+++ b/code.py\n@@ -1 +1 @@\n-a\n+b\n"
    trials = [dict(patch=box.sha(patch), state="independent")] * 2
    box.atomic(
        folder / "report.json", dict(ok=False, diagnosis="test_failed", candidate_checks=trials)
    )
    box.atomic(folder / "candidate.patch", patch)
    assert run.unsuccessful_path(tmp_path, item) == "code.py"
    box.atomic(folder / "candidate.patch", patch + b" ")
    with pytest.raises(RuntimeError, match="invalid_prior_patch"):
        run.unsuccessful_path(tmp_path, item)

    def handle(req):
        obj = json.loads(json.loads(req.content)["messages"][1]["content"])
        assert "unsolved_path" not in obj and "private.py" not in str(obj)
        return completion(cfg().model)

    loc = source_locator.Locator(
        replace(cfg(), sol_recovery=True),
        {},
        httpx.MockTransport(handle),
        alternate=True,
        previous_path="private.py",
    )
    assert loc("issue", {"code.py": ["find"]}) == ["code.py"]


def test_reject_changed_manifest_before_model_or_fixture_load(tmp_path):
    path = tmp_path / "manifest.json"
    box.atomic(path, dict(label="first", model="gpt-6.2-sol", cases=[]))
    with pytest.raises(RuntimeError, match="unrecognized_fifty"):
        run.frozen(path)
    with pytest.raises(RuntimeError, match="unrecognized_fifty"):
        run.retry_manifest(tmp_path)
