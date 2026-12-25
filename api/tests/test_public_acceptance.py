"""The opt-in public route is separate from any authenticated team or custom source."""

import json
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from repomind.config import Config
from repomind.flow import FlowError, investigate
from repomind.provider import PLAN, Remote, Selection
from repomind.sample import LIVE_PROMPT, SAMPLE_FILES


def public():
    return Config(
        demo=False,
        embedded=False,
        provider="openai",
        base_url="https://ai-gateway.kilo.ai/api/v1",
        model="nvidia/nemotron-3.5-super-vl:free",
        public_sample=True,
    )


@pytest.mark.parametrize(
    "override",
    [
        dict(provider="anthropic"),
        dict(key="must-not-leave"),
        dict(model="paid"),
        dict(model="another/model:free"),
        dict(demo=True),
        dict(base_url="https://other.invalid"),
        dict(bearer=True),
    ],
)
def test_anonymous_is_not_a_general_fallback(override):
    with pytest.raises(ValueError):
        replace(public(), **override)


def test_live_mode_omits_authorization_without_changing_normal_routes():
    config = public()
    private = replace(config, public_sample=False, key="synthetic")
    assert config.route_id != private.route_id
    seen = []

    def handle(req):
        assert "x-api-key" not in req.headers and "cookie" not in req.headers
        seen.append(req.headers.get("authorization"))
        body = json.loads(req.content)
        assert body["model"] == config.model
        if "authorization" not in req.headers:
            assert body["reasoning"] == {"enabled": False}
        else:
            assert "reasoning" not in body and "response_format" not in body
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": json.dumps(dict(plan=["test"], paths=["a.py"]))},
                    }
                ]
            },
        )

    for cfg in [config, private]:
        selection = Remote(cfg, lambda usage: None, httpx.MockTransport(handle)).ask(
            PLAN, {}, Selection
        )
        assert selection.paths == ["a.py"]
    assert seen == [None, "Bearer synthetic"]


@pytest.mark.parametrize(
    "task,files",
    [
        (LIVE_PROMPT, {"private.py": "no"}),
        ("user specific data", SAMPLE_FILES),
        (LIVE_PROMPT, {**SAMPLE_FILES, "extra.md": "notes"}),
    ],
)
def test_no_custom_submission_can_use_the_anonymous_fixture(task, files):
    cfg = public()
    job = SimpleNamespace(mode="remote", prompt=task, model=cfg.model, route_id=cfg.route_id)
    repo = SimpleNamespace(files=files)
    with pytest.raises(FlowError, match="公开验收"):
        investigate(cfg, job, repo, lambda *_: pytest.fail("event emitted"))


def test_environment_cannot_enable_free_route_implicitly(monkeypatch):
    monkeypatch.setenv("REPOMIND_DEMO", "1")
    monkeypatch.setenv("REPOMIND_PROVIDER", "off")
    monkeypatch.setenv("REPOMIND_PUBLIC_SAMPLE", "1")
    assert not Config.load().public_sample


def test_repeated_output_fields_are_rejected_without_reflecting_response(caplog):
    import logging

    from repomind.provider import ProviderError
    from repomind.provider_reply import PROTOCOL

    def handle(req):
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": '{"plan":"PRIVATE","plan":"other","paths":[]}'},
                    }
                ]
            },
        )

    caplog.set_level(logging.INFO, logger="repomind.acceptance")
    with pytest.raises(ProviderError, match=PROTOCOL):
        Remote(public(), lambda usage: None, httpx.MockTransport(handle)).ask(PLAN, {}, Selection)
    assert "DuplicateField" in caplog.text and "PRIVATE" not in caplog.text


SOURCES = {k: SAMPLE_FILES[k] for k in ("shop/pricing.py", "tests/test_checkout.py")}
CODE = """def discount_for(subtotal_cents: int, status: OrderStatus) -> int:
    return 42

class CheckoutTests(unittest.TestCase):
    def test_first(self):
        self.assertEqual(quote(basket(10)).discount_cents,42)
    def test_second(self):
        self.assertEqual(quote(basket(20)).discount_cents,42)
    def test_third(self):
        self.assertEqual(quote(basket(30)).discount_cents,42)
    def test_fourth(self):
        self.assertEqual(quote(basket(40)).discount_cents,42)
"""


@pytest.mark.parametrize(
    "bad",
    [
        "import os\n" + CODE,
        CODE * 2,
        CODE[:-4],
        "explainer\n" + CODE,
        " " * 20000 + CODE,
        CODE.replace("discount_for", "price"),
        CODE.replace("status: OrderStatus", "state: OrderStatus"),
        CODE.replace("test_third", "test_second"),
        CODE.replace("test_first", "test_empty_order"),
        CODE.replace("test_first(self)", "test_first(self,x)"),
        CODE.replace("def test_first", "@skip\n    def test_first"),
        CODE.replace("unittest.TestCase", "object"),
        CODE.replace("-> int", "-> str"),
        CODE.replace("class CheckoutTests", "@decorate\nclass CheckoutTests"),
        CODE.replace("return 42", "return \u202e42"),
        CODE.split("    def test_fourth")[0],
    ],
    ids=[
        "import",
        "duplicate",
        "truncated",
        "prose",
        "length",
        "wrong_fn",
        "parameters",
        "duplicate_test",
        "existing_test",
        "test_args",
        "decorator",
        "base",
        "return_annotation",
        "class_decorator",
        "bidi",
        "missing_test",
    ],
)
def test_untrusted_module_is_not_a_proposal(bad):
    from repomind.sample_blocks import parse

    with pytest.raises(ValueError):
        parse(bad, SOURCES)


def test_exact_anchors_and_strict_completion():
    from repomind import sandbox
    from repomind.provider import Proposal, ProviderError
    from repomind.sample_blocks import parse

    valid = "```python\n" + CODE + "```"
    assert parse(valid, SOURCES) == parse(CODE, SOURCES)
    updated, _ = sandbox.validate_edits(SOURCES, parse(valid, SOURCES)["edits"])
    assert "return 42" in updated["shop/pricing.py"]
    assert "def test_empty_order" in updated["tests/test_checkout.py"]
    assert updated["tests/test_checkout.py"].count("def test_") == 9

    def handle(req):
        return httpx.Response(
            200, json={"choices": [{"finish_reason": "length", "message": {"content": valid}}]}
        )

    with pytest.raises(ProviderError):
        Remote(public(), lambda usage: None, httpx.MockTransport(handle)).ask(
            "edit", {"sources": SOURCES}, Proposal
        )


def test_authorized_source_must_contain_one_unique_target():
    from repomind.sample_blocks import parse

    with pytest.raises(ValueError):
        parse(CODE, {**SOURCES, "shop/pricing.py": SOURCES["shop/pricing.py"] * 2})
    with pytest.raises(ValueError):
        parse(CODE, {**SOURCES, "tests/test_checkout.py": ""})


def test_only_restore_exclusions_for_fixed_verification(monkeypatch):
    from repomind import flow, sandbox

    visible = {k: v for k, v in SAMPLE_FILES.items() if k != "README.md"}
    updated = {
        **visible,
        "shop/pricing.py": visible["shop/pricing.py"].replace("return 0", "return 42"),
    }
    calls = []

    def verify(base, head, run_tests):
        assert run_tests and base == SAMPLE_FILES and head["README.md"] == SAMPLE_FILES["README.md"]
        assert "return 42" in head["shop/pricing.py"]
        calls.append(1)
        return [dict(status="passed")]

    monkeypatch.setattr(sandbox, "verify", verify)
    flow.verify_public_sample(SAMPLE_FILES, visible, updated, True)
    assert "README.md" not in visible and "README.md" not in updated
    for args in (
        (SAMPLE_FILES, visible, updated, False),
        (visible, visible, updated, True),
        (SAMPLE_FILES, visible, {**updated, "README.md": "x"}, True),
        (SAMPLE_FILES, updated, visible, True),
    ):
        with pytest.raises(flow.FlowError):
            flow.verify_public_sample(*args)
    assert len(calls) == 1
    monkeypatch.setattr(sandbox, "verify", lambda *a, **k: [dict(status="skipped")])
    with pytest.raises(flow.FlowError):
        flow.verify_public_sample(SAMPLE_FILES, visible, updated, True)
