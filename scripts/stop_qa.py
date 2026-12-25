"""Exercise business JSON size stops with real jobs and strictly local responses."""

import argparse
import json
import os
import secrets
import subprocess
import tempfile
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

PATHS = ("alpha.md", "beta.md", "gamma.md")
PROMPT = "核对结算规则 alpha.md、beta.md 和 gamma.md 的边界。"
HIDDEN = "private/rules.md"
SECRET = "EXCLUDED_RECORD_MUST_NOT_LEAK"
MARKER = "SYNTHETIC_EDITOR_ONLY"
STEPS = ["核"]
AFTER = '"' * 850


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def sample(minimum):
    # Swapping 中 for a quote increases JSON length, not window length.
    files = {p: f"# {p}\n{MARKER}\n" + ("中" * 160 + "\n") * 72 for p in PATHS}
    files[HIDDEN] = SECRET + "\n"
    sizes = dict(zip(PATHS, (11000, 11000, 4000), strict=True))

    def payload():
        return dict(
            task=PROMPT, plan=STEPS, sources={p: files[p][:size] for p, size in sizes.items()}
        )

    remaining = minimum - len(encode(payload()))
    for path, size in sizes.items():
        n = min(remaining, files[path][:size].count("中"))
        files[path] = files[path].replace("中", '"', n)
        remaining -= n
    assert remaining == 0 and len(encode(payload())) == minimum
    return files, payload()


def usage(n):
    return dict(calls=n, reported_calls=n, input_tokens=13 * n, output_tokens=2 * n)


def submit(c, cfg, repo, body, label):
    repair = label == "repair"
    n = 2 if repair else 1
    query = dict(
        repo_id=repo["id"], prompt=PROMPT, pinned_paths=list(PATHS[:2]), excluded_paths=[HIDDEN]
    )
    view = c.post("/api/context/preview", json=query).raise_for_status().json()
    signed = dict(**query, mode="remote", context_digest=view["digest"], confirm_remote=True)
    job = c.post("/api/tasks", json=signed, headers={"Idempotency-Key": secrets.token_hex(16)})
    tid = job.raise_for_status().json()["id"]
    url = "/api/tasks/" + tid
    calls = []

    def respond(req):
        assert req.url.host == "fixture.invalid"
        msg = json.loads(req.content)["messages"][-1]["content"]
        calls.append(msg)
        assert len(calls) <= n and len(msg) <= 48000 and HIDDEN not in msg and SECRET not in msg
        if len(calls) == 1:
            answer = dict(paths=list(PATHS), plan=STEPS)
        else:
            assert msg == encode(body)
            answer = dict(
                summary="修订规则", edits=[dict(path=PATHS[0], before="absent_anchor", after=AFTER)]
            )
        return httpx.Response(
            200,
            json=dict(
                choices=[dict(message=dict(content=encode(answer)), finish_reason="stop")],
                usage=dict(prompt_tokens=13, completion_tokens=2),
            ),
        )

    worker = replace(cfg, keys={}, key="fixture-only")
    assert work_once(worker, c.app.state.sessions, httpx.MockTransport(respond))
    assert len(calls) == n
    task = c.get(url).raise_for_status().json()
    events = c.get(url + "/events").raise_for_status().json()
    record = c.get(url + "/attempts").raise_for_status().json()
    assert task["status"] == "failed" and not task["diff"] and not task.get("retry_id")
    assert task["usage"] == usage(n)
    assert record["context_digest"] == view["digest"]
    assert [r["stage"] for r in record["attempts"]] == ["planning", "edit"][:n]
    kinds = [e["kind"] for e in events]
    assert kinds.count("model") == kinds.count("usage") == n
    assert kinds.count("repair") == int(repair)
    assert kinds[-1] == "failed" and kinds.count("failed") == 1 and "ready" not in kinds
    assert task["diagnosis"]["code"] == "context_budget"
    blocked = body
    if repair:
        blocked = dict(
            **body,
            diagnostic=task["checks"][0]["detail"],
            previous_edits=[dict(path=PATHS[0], after=AFTER)],
        )
    size = len(encode(blocked))
    assert size > 48000
    expected = dict(
        limit=48000,
        characters=size,
        over_by=size - 48000,
        source_json=len(encode(body["sources"])),
        repair_extra=size - len(encode(body)),
    )
    assert task["diagnosis"]["budget"] == expected
    assert task["diagnosis"]["stage"] == ("repair" if repair else "edit")
    if label == "legacy":
        # Disposable history predating the separate stop receipt.
        from repomind.store import BudgetStop

        with c.app.state.sessions.begin() as db:
            db.delete(db.get(BudgetStop, tid))
        task = c.get(url).raise_for_status().json()
        assert task["diagnosis"]["code"] == "context_budget"
        assert not ({"stage", "budget"} & task["diagnosis"].keys())
    assert MARKER not in encode([task["diagnosis"], events, record])
    return dict(
        id=tid,
        repo=repo["id"],
        label=label,
        calls=n,
        diagnosis=task["diagnosis"],
        messages=[e["message"] for e in events],
        scope=view["digest"],
        revision=repo["revision"],
    )


def prepare(cfg, token):
    rows = []
    with TestClient(create_app(cfg), headers={"Authorization": "Bearer " + token}) as c:
        for minimum, labels in [(48001, ["edit", "legacy", "mismatch"]), (47000, ["repair"])]:
            files, body = sample(minimum)
            repo = upload(c, "结算规则 · " + ("修正" if minimum == 47000 else "编辑"), files)
            for label in labels:
                rows.append(submit(c, cfg, repo, body, label))
        assert c.get("/api/quota").raise_for_status().json()["used"] == 5
    return dict(rows=rows, raw=SECRET)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / ".local/stop-qa")
    out = parser.parse_args().out_dir.resolve()
    if not (ROOT / "web/dist/index.html").is_file():
        parser.error("Build web/dist before this check")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        db = Path(tmp) / "stop.db"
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
        before = persisted(db)
        with serve(cfg) as url:
            subprocess.run(
                ["node", "qa/stop.cjs", url, out],
                cwd=ROOT,
                check=True,
                input=json.dumps(dict(token=token, **fixtures)).encode(),
                timeout=100,
                env=dict(os.environ, TEMP=tmp, TMP=tmp, TMPDIR=tmp),
            )
        assert persisted(db) == before
    print("Budget stops, old receipt and invalid UI data passed. No writes during inspection.")


if __name__ == "__main__":
    main()
