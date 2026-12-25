import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from repomind import __version__, intake
from repomind.api import create_app
from repomind.config import Config, Principal

from scripts.check_compatibility import check


@pytest.fixture()
def caps():
    return intake.capabilities(None, can_submit=True)


def test_roles_and_policy_are_explicit(tmp_path):
    cfg = Config(
        database=f"sqlite:///{tmp_path}/caps.db",
        embedded=False,
        demo=False,
        keys={
            "dev": Principal("team", "dev", "developer"),
            "rev": Principal("team", "lee", "reviewer"),
        },
        gate_policy_json='{"schema":"repomind.gate-policy/v1","block_paths":["PRIVATE_PATH/"]}',
    )
    with TestClient(create_app(cfg)) as c:
        assert c.get("/api/capabilities").status_code == 401
        for who in ("dev", "rev"):
            resp = c.get("/api/capabilities", headers={"Authorization": "Bearer " + who})
            assert "PRIVATE_PATH" not in resp.text and resp.headers["cache-control"] == "no-store"
            data = resp.json()
            assert data["intake"]["can_submit"] is (who == "dev")
            assert data["release"] == __version__ == c.app.version
            assert (
                data["gate"]["policy_digest"]
                != intake.capabilities(None, can_submit=True)["gate"]["policy_digest"]
            )


@pytest.mark.parametrize(
    "section,field,value",
    [
        ("intake", "can_submit", 1),
        ("intake", "max_hunks", 100),
        ("intake", "max_bytes", 1),
        ("intake", "formats", ["unified"]),
        ("intake", "producers", ["codex"]),
        ("intake", "executes_source", True),
        ("intake", "invokes_model", True),
        ("gate", "policy_digest", "bad"),
        ("gate", "verdicts", ["pass"]),
        ("handoff", "external_anchor", "context"),
        ("handoff", "version", 1),
    ],
)
def test_negotiate_by_fields_not_version(caps, section, field, value):
    caps.update(release="2.3.4", future=True)
    check(caps, "cursor")
    other = deepcopy(caps)
    other[section][field] = value
    with pytest.raises(ValueError):
        check(other, "cursor")


def test_offline_profile_cli(tmp_path, caps):
    file = tmp_path / "profile.json"
    cli = Path(__file__).resolve().parents[2] / "scripts/check_compatibility.py"
    cmd = [sys.executable, "-I", "-S", str(cli), "--manifest", str(file), "--producer", "codex"]
    file.write_text(json.dumps(caps), encoding="utf8")
    assert json.loads(subprocess.check_output(cmd))["ok"]
    assert subprocess.run(cmd + ["--expect-policy", "0" * 64], capture_output=True).returncode == 1
    file.write_text('{"private":"PRIVATE_CANARY","private":0}', encoding="utf8")
    bad = subprocess.run(cmd, capture_output=True)
    assert bad.returncode == 1 and b"PRIVATE_CANARY" not in bad.stdout + bad.stderr
