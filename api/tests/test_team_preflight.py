"""Probe the isolated CLI with synthetic inputs only; never import server code."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

CLI = Path(__file__).resolve().parents[2] / "api/repomind/preflight.py"
SPACE = "private-space-641"
DEV = dict(workspace=SPACE, actor="private-dev-641", role="developer")
REVIEW = dict(workspace=SPACE, actor="private-review-641", role="reviewer")
TOKEN = "private-team-641-" + "a" * 32
SECRET = "private-service-641-" + "b" * 32
URL = "https://private-route-641.invalid/v1"


def team(*members):
    return json.dumps({TOKEN + str(i): member for i, member in enumerate(members)})


def probe(tmp_path, *argv, success=False, **changes):
    # In particular, don't copy environ then attempt to remove known credentials.
    env = {"SystemRoot": os.environ["SystemRoot"]} if sys.platform == "win32" else {}
    config = dict(
        DEMO="0", EMBEDDED="0", PROVIDER="openai", BASE_URL=URL, MODEL="private-model-641"
    )
    if argv[:1] == ("worker",):
        config["API_KEY"] = SECRET
    else:
        config["KEYS"] = team(DEV, REVIEW)
    config.update(changes)
    env.update({"REPOMIND_" + k: v for k, v in config.items() if v is not None})
    p = subprocess.run(
        [sys.executable, "-I", "-B", "-S", str(CLI), *argv],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        timeout=10,
        check=False,
    )
    output = (p.stdout + p.stderr).lower()
    for forbidden in (
        b"private-",
        b"traceback",
        b".invalid",
        b"repomind_keys",
        b"repomind_api_key",
    ):
        assert forbidden not in output
    assert (p.returncode == 0) is success
    assert (b"TEAM_PREFLIGHT_OK" in p.stdout) is success
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("role", ["api", "worker"])
@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_separated_roles(tmp_path, role, provider):
    probe(tmp_path, role, PROVIDER=provider, success=True)


def test_rotations_and_independent_spaces(tmp_path):
    second = {"workspace": "private-other-641"}
    keys = team(DEV, DEV, REVIEW, dict(DEV, **second), dict(REVIEW, **second))
    probe(tmp_path, "api", KEYS=keys, success=True)


@pytest.mark.parametrize(
    "keys",
    [
        None,
        "{}",
        "[]",
        "{",
        team(DEV),
        team(REVIEW),
        team(DEV, DEV),
        team(DEV, dict(REVIEW, actor=DEV["actor"])),
        team(DEV, REVIEW, dict(DEV, actor=REVIEW["actor"])),
        team(DEV, REVIEW, dict(REVIEW, workspace="private-other-641")),
        team(DEV, REVIEW, dict(DEV, workspace="private-other-641")),
        team(dict(DEV, **{"private-field-641": "private-value-641"}), REVIEW),
        team(DEV, REVIEW, DEV).replace(TOKEN + "2", TOKEN + "0"),
        team(DEV, REVIEW).replace('"role":', '"role":"developer","role":', 1),
    ],
)
def test_invalid_teams(tmp_path, keys):
    probe(tmp_path, "api", KEYS=keys)


@pytest.mark.parametrize(
    "role, changes",
    [
        ("api", {"API_KEY": SECRET}),
        ("worker", {"KEYS": team(DEV, REVIEW)}),
        ("worker", {"API_KEY": None}),
        ("worker", {"API_KEY": "  "}),
        ("worker", {"API_KEY": SECRET + " "}),
        ("worker", {"API_KEY": " " + SECRET}),
        ("api", {"MODEL": "private-model "}),
        ("api", {"MODEL": "private-\nmodel"}),
        ("worker", {"BASE_URL": URL + "?"}),
        ("api", {"BASE_URL": URL + "#"}),
        ("api", {"BASE_URL": "https://@private-route.invalid"}),
        ("api", {"BASE_URL": "https://private-route.invalid:private-port"}),
        ("api", {"DEMO": None}),
        ("worker", {"DEMO": "1"}),
        ("api", {"EMBEDDED": "1"}),
        ("worker", {"EMBEDDED": None}),
        ("worker", {"EMBEDDED": "1"}),
        ("api", {"DEMO": "false"}),
        ("api", {"PROVIDER": "off"}),
        ("worker", {"PROVIDER": "private-provider"}),
        ("api", {"MODEL": "  "}),
        ("worker", {"MODEL": None}),
        ("api", {"BASE_URL": None}),
        ("worker", {"BASE_URL": URL.replace("https:", "http:")}),
        ("api", {"BASE_URL": URL + "?private-field=1"}),
        ("worker", {"BASE_URL": "https://private-user:private-password@private-route.invalid"}),
        ("api", {"BASE_URL": URL + "#private-fragment"}),
        ("api", {"BASE_URL": "https://private-route.invalid:99999"}),
        ("worker", {"BASE_URL": "https://private-route.invalid:0"}),
        ("worker", {"BASE_URL": "https://private route.invalid"}),
    ],
)
def test_bad_deployment(tmp_path, role, changes):
    probe(tmp_path, role, **changes)


@pytest.mark.parametrize(
    "args", [(), ("private-arg",), ("api", "--private-arg"), ("worker", "api")]
)
def test_usage_does_not_echo_argv(tmp_path, args):
    probe(tmp_path, *args)
