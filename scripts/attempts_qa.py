"""Audit request spans against the exact fixture HTTP bodies, without a provider."""

import argparse
import json
import os
import secrets
import subprocess
import tempfile
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

import httpx
from browser_qa import ROOT, serve
from dependencies_qa import upload
from evidence_qa import span
from fastapi.testclient import TestClient
from provider_qa import EXCLUDED, FILES, RAW, envelope, usage
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.store import EvidenceReceipt
from repomind.worker import work_once
from transplant_qa import persisted

PIN = "fees.py"
EMPTY = "empty.py"
# Deliberately cut a planner snippet within a non-ASCII line (including astral characters).
SOURCE = {
    **FILES,
    EMPTY: "",
    PIN: FILES[PIN].replace("    return", "    # " + "订单金额📦" * 271 + "\n    return"),
}
CASES = {
    "planning": ("订单结算", 1, "length"),
    "repair": ("跨店清分", 3, "message.refusal"),
    "success": ("运费减免", 3, None),
    "cancel": ("账单调账", 0, None),
    "legacy": ("补开发票", 1, "content_filter"),
}


def expected(body):
    if "sources" not in body:
        return [
            span(SOURCE, row["path"], row["snippet"], [PIN], row["start"])
            for row in body["evidence"]
        ]
    assert body["sources"] == {PIN: SOURCE[PIN], EMPTY: ""}
    spans = []
    for path, text in body["sources"].items():
        if text:
            spans.append(span(SOURCE, path, text, [PIN]))
        else:
            spans.append(
                dict(
                    path=path,
                    start=0,
                    end=0,
                    start_column=0,
                    end_column=0,
                    characters=0,
                    pinned=False,
                    sha256=sha256(b"").hexdigest(),
                )
            )
    return spans


def fixture(c, cfg, repo, name):
    subject, calls, failure = CASES[name]
    query = dict(
        repo_id=repo["id"],
        prompt=subject + "：在 fees.py 的 charge 函数中把负金额按零处理。",
        pinned_paths=[PIN],
        excluded_paths=["excluded.py"],
    )
    digest = c.post("/api/context/preview", json=query).raise_for_status().json()["digest"]
    job = c.post(
        "/api/tasks",
        headers={"Idempotency-Key": "attempt-" + name},
        json=dict(**query, mode="remote", context_digest=digest, confirm_remote=True),
    )
    tid = job.raise_for_status().json()["id"]
    url = "/api/tasks/" + tid
    sent = []

    def reply(req):
        assert req.url.host == "fixture.invalid" and EXCLUDED.encode() not in req.content
        sent.append(json.loads(json.loads(req.content)["messages"][-1]["content"]))
        n = len(sent)
        assert n <= calls
        data = envelope("openai", n, failure if n == calls else None)
        message = data["choices"][0]["message"]
        payload = json.loads(message["content"])
        if n == 1:
            payload["paths"].append(EMPTY)
        if n == 3 and not failure:
            payload["edits"][0]["after"] = "return max(0, amount)"
        message["content"] = json.dumps(payload)
        return httpx.Response(200, json=data)

    if not calls:
        c.post(url + "/cancel", json={"reason": "调整优先级"}).raise_for_status()
    else:
        worker = replace(cfg, keys={}, key="fixture-only")
        assert work_once(worker, c.app.state.sessions, httpx.MockTransport(reply))
    task = c.get(url).raise_for_status().json()
    assert task["status"] == (
        "cancelled" if not calls else "failed" if failure else "pending_review"
    )
    assert bool(task["diff"]) == (name == "success")
    assert task["usage"] == usage(calls)
    events = c.get(url + "/events").raise_for_status().json()
    assert RAW not in json.dumps([task, events])
    seq = [e["seq"] for e in events if e["kind"] == "model"]
    assert len(sent) == len(seq) == calls
    stages = ("planning", "edit", "repair")
    attempts = [
        dict(seq=seq[i], stage=stages[i], spans=expected(body)) for i, body in enumerate(sent)
    ]
    if calls:
        assert any(s["characters"] == 1100 for s in attempts[0]["spans"])
    status = "recorded" if calls else "none"
    if name == "legacy":
        # Remove exactly one disposable fixture's receipt to reproduce pre-feature history.
        with c.app.state.sessions.begin() as db:
            db.delete(db.get(EvidenceReceipt, tid))
        status, attempts = "unavailable", []
    return dict(
        task_id=tid,
        repo_id=repo["id"],
        revision=repo["revision"],
        context_digest=digest,
        status=status,
        attempts=attempts,
    )


def prepare(cfg, token):
    with TestClient(create_app(cfg), headers={"Authorization": "Bearer " + token}) as c:
        repo = upload(c, "计费服务", SOURCE)
        return {name: fixture(c, cfg, repo, name) for name in CASES}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / ".local/attempts-qa")
    out = parser.parse_args().out_dir.resolve()
    if not (ROOT / "web/dist/index.html").is_file():
        parser.error("Build web/dist before this check")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        db = Path(tmp) / "attempts.db"
        token = secrets.token_hex(24)
        cfg = Config(
            database="sqlite:///" + db.as_posix(),
            embedded=False,
            demo=False,
            keys={token: Principal("Engineering", "Author", "developer")},
            provider="openai",
            model="fixture-audit",
            base_url="https://fixture.invalid",
        )
        with patch.object(
            httpx.HTTPTransport, "handle_request", side_effect=AssertionError("network disabled")
        ):
            cases = prepare(cfg, token)
        before = persisted(db)
        with serve(cfg) as url:
            subprocess.run(
                ["node", "qa/attempts.cjs", url, out],
                cwd=ROOT,
                check=True,
                input=json.dumps(dict(token=token, cases=cases, raw=RAW)).encode(),
                timeout=100,
                env=dict(os.environ, TEMP=tmp, TMP=tmp, TMPDIR=tmp),
            )
        assert persisted(db) == before
    print("Five task histories from isolated workflows; database unchanged during inspection.")


if __name__ == "__main__":
    main()
