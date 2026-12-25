import io
import json
import subprocess
import zipfile
from dataclasses import replace
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.sample import SAMPLE_FILES
from repomind.worker import work_once


def test_handoff_approval_reproducible_and_applicable(tmp_path):
    with TestClient(create_app(Config(database=f"sqlite:///{tmp_path}/a.db", embedded=False))) as c:
        t = c.get("/api/tasks").json()[0]
        url = "/api/tasks/" + t["id"]
        assert c.get(url + "/handoff").status_code == 409
        c.post(
            url + "/review",
            json=dict(decision="approve", comment="确认\n\n![untrusted](x)"),
            headers={"X-Demo-Role": "reviewer"},
        ).raise_for_status()
        res = c.get(url + "/handoff")
        assert res.status_code == 200
        assert res.content == c.get(url + "/handoff").content
        z = zipfile.ZipFile(io.BytesIO(res.content))
        assert len(z.namelist()) == len(SAMPLE_FILES) + 4
        meta = json.loads(z.read("verification.json"))
        assert meta["impact"] == c.get(url + "/impact").json()
        assert "## 变更影响" in z.read("PR.md").decode()
        assert meta["patch_sha256"] == sha256(z.read("change.patch")).hexdigest()
        assert "\n    ![untrusted]" in z.read("PR.md").decode()
        assert z.read("source/shop/pricing.py").decode() == SAMPLE_FILES["shop/pricing.py"]
        z.extractall(tmp_path)
        subprocess.run(
            ["git", "apply", "--check", "../change.patch"], cwd=tmp_path / "source", check=True
        )


def test_split_credentials_and_no_paid_demo(monkeypatch):
    monkeypatch.setenv("REPOMIND_DEMO", "1")
    monkeypatch.setenv("REPOMIND_PROVIDER", "anthropic")
    monkeypatch.setenv("REPOMIND_BASE_URL", "https://provider.invalid")
    monkeypatch.setenv("REPOMIND_MODEL", "unit-test")
    monkeypatch.setenv("REPOMIND_API_KEY", "test-value")
    monkeypatch.setenv("REPOMIND_EMBEDDED", "0")
    with pytest.raises(RuntimeError, match="team authentication"):
        Config.load()
    monkeypatch.setenv("REPOMIND_DEMO", "0")
    user = {"workspace": "QA", "actor": "alex", "role": "reviewer"}
    monkeypatch.setenv("REPOMIND_KEYS", json.dumps({"s" * 32: user}))
    assert Config.load().key == ""
    worker = Config.load(worker=True)
    assert worker.keys == {} and worker.key == "test-value"
    user["workspace"] = "Studio"
    monkeypatch.setenv("REPOMIND_KEYS", json.dumps({"s" * 32: user}))
    with pytest.raises(RuntimeError):
        Config.load()


def test_provider_drift_fails_without_sending(tmp_path):
    config = Config(
        demo=False,
        database=f"sqlite:///{tmp_path}/j.db",
        embedded=False,
        provider="openai",
        model="unit",
        base_url="https://original.invalid",
        keys={"d" * 32: Principal("A", "dev", "developer")},
    )
    headers = {"Authorization": "Bearer " + "d" * 32, "Idempotency-Key": "unit-test"}
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        z.writestr("shop.py", "def total(): return 0\n")
    with TestClient(create_app(config)) as c:
        r = c.post("/api/repos", files={"file": ("t.zip", data.getvalue())}, headers=headers).json()
        source = {"repo_id": r["id"], "prompt": "请修改 total 函数"}
        preview = (
            c.post("/api/context/preview", json=source, headers=headers).raise_for_status().json()
        )
        t = c.post(
            "/api/tasks",
            json=dict(
                **source, mode="remote", context_digest=preview["digest"], confirm_remote=True
            ),
            headers=headers,
        ).json()
        work_once(replace(config, base_url="https://drift.invalid"), c.app.state.sessions)
        result = c.get("/api/tasks/" + t["id"], headers=headers).json()
        assert result["usage"]["calls"] == 0 and "配置" in result["error"]
