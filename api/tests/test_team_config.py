"""Team configuration must be unambiguous before the API accepts a bearer token."""

import json
import traceback
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from repomind import config
from repomind.api import create_app

TOKEN = "a" * 32
DEV = {"workspace": "研发 一组", "actor": "李 明", "role": "developer"}
REVIEW = {**DEV, "actor": "王", "role": "reviewer"}
ERROR = "Invalid REPOMIND_KEYS for team mode"


@pytest.fixture
def env(tmp_path, monkeypatch):
    values = {
        "REPOMIND_DEMO": "0",
        "REPOMIND_EMBEDDED": "0",
        "REPOMIND_DATABASE": "sqlite:///" + (tmp_path / "team.db").as_posix(),
    }
    monkeypatch.setattr(config, "os", SimpleNamespace(environ=values))
    return values


def reject(env, raw):
    env["REPOMIND_KEYS"] = raw
    with pytest.raises(RuntimeError) as err:
        config.Config.load()
    assert str(err.value) == ERROR
    rendered = "".join(traceback.format_exception(err.value))
    assert TOKEN not in rendered and "PRIVATE_FIELD" not in rendered


def test_team_sessions_and_rotated_key(env):
    keys = {TOKEN: DEV, "b" * 512: DEV, "r-" * 20: REVIEW}
    env["REPOMIND_KEYS"] = json.dumps(keys)
    cfg = config.Config.load()
    with TestClient(create_app(cfg)) as client:
        for token, expected in keys.items():
            response = client.get("/api/session", headers={"Authorization": f"Bearer {token}"})
            assert response.status_code == 200
            assert {k: response.json()[k] for k in expected} == expected
            assert token not in response.text and token not in repr(cfg)
        assert client.get("/api/session").status_code == 401


def test_worker_and_demo_do_not_parse_team_keys(env):
    env["REPOMIND_KEYS"] = "{"
    assert not config.Config.load(worker=True).keys
    env["REPOMIND_DEMO"] = "1"
    assert not config.Config.load().keys


@pytest.mark.parametrize("mode", ["", "true", "false", "00", "1 ", "unexpected"])
def test_ambiguous_mode_cannot_enable_team_access(env, mode):
    env["REPOMIND_DEMO"] = mode
    env["REPOMIND_KEYS"] = json.dumps({TOKEN: DEV})
    for worker in (False, True):
        with pytest.raises(RuntimeError, match="^Set REPOMIND_DEMO to 0 or 1$"):
            config.Config.load(worker=worker)


def test_duplicate_tokens_and_escaped_fields_fail_closed(env):
    pair = json.dumps(TOKEN) + ":" + json.dumps(DEV)
    reject(env, "{" + pair + "," + json.dumps(TOKEN) + ":" + json.dumps(REVIEW) + "}")
    repeated = pair.replace('"role":', r'"r\u006fle":"reviewer","role":')
    reject(env, "{" + repeated + "}")


@pytest.mark.parametrize("raw", ["", "{", "null", "[]", "{}", "[" * 1500 + "]" * 1500])
def test_invalid_document(env, raw):
    reject(env, raw)


@pytest.mark.parametrize(
    "row",
    [
        None,
        [],
        {"workspace": "Lab", "actor": "A"},
        {**DEV, "PRIVATE_FIELD": "private"},
        {**DEV, "role": "admin"},
        {**DEV, "role": ["developer"]},
        {**DEV, "workspace": "Studio"},
    ],
)
def test_invalid_principal_shape_and_role(env, row):
    reject(env, json.dumps({TOKEN: row}))


@pytest.mark.parametrize(
    "token",
    ["t" * 31, "t" * 513, TOKEN + "é", TOKEN + " x", TOKEN + "\nx", TOKEN + "\x7f"],
)
def test_token_bounds_and_header_characters(env, token):
    reject(env, json.dumps({token: DEV}))


@pytest.mark.parametrize("field", ["workspace", "actor"])
@pytest.mark.parametrize(
    "value",
    [None, 1, "", " ", " A", "A ", "A\x00B", "A\nB", "A\u202eB", "\ud800", "中" * 91],
)
def test_identity_names_are_not_silently_normalized(env, field, value):
    reject(env, json.dumps({TOKEN: {**DEV, field: value}}))


def test_document_and_identity_boundaries(env):
    row = {**DEV, "workspace": "甲" * 90, "actor": "乙" * 90}
    raw = json.dumps({TOKEN: row}, ensure_ascii=False).ljust(65_536)
    env["REPOMIND_KEYS"] = raw
    assert config.Config.load().keys[TOKEN] == config.Principal(**row)
    reject(env, raw + " ")

    keys = {f"{i:032d}": DEV for i in range(512)}
    env["REPOMIND_KEYS"] = json.dumps(keys, ensure_ascii=False)
    assert len(config.Config.load().keys) == 512
    oversized = json.dumps({**keys, TOKEN: DEV}, ensure_ascii=False)
    assert len(oversized) < 65_536
    reject(env, oversized)
