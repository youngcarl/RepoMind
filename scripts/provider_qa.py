"""Exercise terminal provider signals with real jobs and strictly local responses."""

import argparse
import json
import os
import secrets
import sqlite3
import subprocess
import tempfile
from collections import Counter
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import httpx
from browser_qa import ROOT, serve
from dependencies_qa import upload
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.worker import work_once
from transplant_qa import persisted

RAW = "PRIVATE_FIXTURE_RESPONSE"
EXCLUDED = "UNSENT_FIXTURE_SOURCE"
FILES = {
    "fees.py": "def charge(amount):\n    return amount\n",
    "excluded.py": f"label = '{EXCLUDED}'\n",
}
MATRIX = {
    "openai": [
        ("length", 1, "truncated"),
        ("content_filter", 2, "refused"),
        ("tool_calls", 3, "tool"),
        (RAW, 2, "protocol"),
        ("message.refusal", 3, "refused"),
    ],
    "anthropic": [
        ("max_tokens", 3, "truncated"),
        ("refusal", 1, "refused"),
        ("tool_use", 2, "tool"),
        (RAW, 1, "protocol"),
    ],
}


def envelope(adapter, stage, signal):
    # Even the terminal message carries schema-valid JSON. Ignoring its stop
    # signal would accept the private marker or continue to another request.
    label = RAW if signal else "核对金额范围"
    if stage == 1:
        payload = dict(paths=["fees.py"], plan=[label, "保持整数分。"])
    else:
        after = "return max(0, amount)" if signal else "return ("
        payload = dict(
            summary=label, edits=[dict(path="fees.py", before="return amount", after=after)]
        )
    text = json.dumps(payload)
    if adapter == "anthropic":
        blocks = [dict(type="text", text=text)]
        if signal == "tool_use":
            blocks.append(dict(type="tool_use", name=RAW, id="fixture", input={}))
        return dict(
            role="assistant",
            content=blocks,
            stop_reason=signal or "end_turn",
            usage=dict(input_tokens=13, output_tokens=2),
        )
    msg = dict(role="assistant", content=text)
    if signal == "message.refusal":
        msg["refusal"] = RAW
        signal = "stop"
    if signal == "tool_calls":
        msg["tool_calls"] = [
            dict(type="function", id="fixture", function=dict(name=RAW, arguments="{}"))
        ]
    return dict(
        choices=[dict(message=msg, finish_reason=signal or "stop")],
        usage=dict(prompt_tokens=13, completion_tokens=2),
    )


def usage(n):
    return dict(calls=n, reported_calls=n, input_tokens=13 * n, output_tokens=2 * n)


def submit(c, cfg, repo, case):
    signal, stage, code = case
    adapter = cfg.provider
    category = {
        "length": "订单结算",
        "content_filter": "跨店清分",
        "tool_calls": "附加费用",
        "message.refusal": "运费减免",
        "max_tokens": "退货运费",
        "refusal": "补开发票",
        "tool_use": "余额抵扣",
        RAW: "账单调账",
    }[signal]
    query = dict(
        repo_id=repo["id"],
        prompt=f"{category}：调整 fees.py 中的 charge 计费规则，负金额按零计算。",
        excluded_paths=["excluded.py"],
    )
    digest = c.post("/api/context/preview", json=query).raise_for_status().json()["digest"]
    body = dict(**query, mode="remote", confirm_remote=True, context_digest=digest)
    job = c.post("/api/tasks", json=body, headers={"Idempotency-Key": secrets.token_hex(16)})
    tid = job.raise_for_status().json()["id"]
    url = "/api/tasks/" + tid
    calls = []

    def respond(req):
        calls.append(req.url.host)
        assert req.url.host == "fixture.invalid" and EXCLUDED.encode() not in req.content
        n = len(calls)
        assert n <= stage
        data = json.loads(json.loads(req.content)["messages"][-1]["content"])
        assert ("sources" in data) == (n > 1) and ("diagnostic" in data) == (n == 3)
        return httpx.Response(200, json=envelope(adapter, n, signal if n == stage else None))

    worker = replace(cfg, keys={}, key="fixture-only")
    assert work_once(worker, c.app.state.sessions, httpx.MockTransport(respond))
    assert calls == ["fixture.invalid"] * stage
    task = c.get(url).raise_for_status().json()
    events = c.get(url + "/events").raise_for_status().json()
    assert RAW not in json.dumps([task, events])
    assert task["status"] == "failed" and not task["diff"]
    assert task["usage"] == usage(stage) and not task.get("retry_id")
    assert bool(task["checks"]) == (stage == 3)
    assert task["diagnosis"]["code"] == "provider_" + code, task["diagnosis"]["code"]
    assert task["diagnosis"]["stage"] == ("planning", "edit", "repair")[stage - 1]
    kinds = [e["kind"] for e in events]
    assert kinds.count("model") == kinds.count("usage") == stage
    assert kinds[-1] == "failed" and kinds.count("failed") == 1 and "ready" not in kinds
    assert kinds.count("repair") == int(stage == 3)
    assert events[-1]["message"].startswith(("规划", "编辑", "修正")[stage - 1] + "阶段")
    assert c.get(url + "/dependencies").status_code == 409
    assert c.get(url + "/snapshot").raise_for_status().json()["repo"] is None
    return dict(
        id=tid,
        repo=repo["id"],
        adapter=adapter,
        stage=stage,
        diagnosis=task["diagnosis"],
        messages=[e["message"] for e in events],
    )


def prepare(config, token):
    rows = []
    auth = {"Authorization": "Bearer " + token}
    for adapter, cases in MATRIX.items():
        cfg = replace(config, provider=adapter, model="fixture-" + adapter)
        with TestClient(create_app(cfg), headers=auth) as c:
            repo = upload(c, "计费服务 · " + adapter, FILES)
            for case in cases:
                rows.append(submit(c, cfg, repo, case))
    with TestClient(create_app(config), headers=auth) as c:
        stats = c.get("/api/insights").raise_for_status().json()
        assert RAW not in json.dumps(stats)
        assert stats["total"] == stats["statuses"]["failed"] == len(rows)
        assert stats["retries"] == 0 and len(c.get("/api/repos").json()) == 2
        calls = sum(r["stage"] for r in rows)
        assert stats["usage"] == usage(calls)
        counts = Counter(r["diagnosis"]["code"] for r in rows)
        assert {d["code"]: d["count"] for d in stats["diagnoses"]} == counts
    return dict(rows=rows, counts=counts, raw=RAW, usage=usage(calls))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / ".local/provider-qa")
    out = parser.parse_args().out_dir.resolve()
    if not (ROOT / "web/dist/index.html").is_file():
        parser.error("Build web/dist before this check")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        db = Path(tmp) / "provider.db"
        token = secrets.token_hex(24)
        cfg = Config(
            database="sqlite:///" + db.as_posix(),
            embedded=False,
            demo=False,
            keys={token: Principal("Engineering", "Author", "developer")},
            provider="openai",
            model="fixture-openai",
            base_url="https://fixture.invalid",
        )
        with patch.object(
            httpx.HTTPTransport, "handle_request", side_effect=AssertionError("network disabled")
        ):
            fixtures = prepare(cfg, token)
        # Inspect actual persisted rows without printing source or trace bodies.
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
            assert not any(RAW in line for line in conn.iterdump())
        before = persisted(db)
        with serve(cfg) as url:
            subprocess.run(
                ["node", "qa/provider.cjs", url, out],
                cwd=ROOT,
                check=True,
                input=json.dumps(dict(token=token, **fixtures)).encode(),
                timeout=100,
                env=dict(os.environ, TEMP=tmp, TMP=tmp, TMPDIR=tmp),
            )
        assert persisted(db) == before
    print(
        "Nine failed tasks, two adapters; usage preserved, no retries, no patch, no database writes during inspection."
    )


if __name__ == "__main__":
    main()
