"""Measure browser-side rehearsal decisions without queueing any actual work."""

import argparse
import json
import os
import secrets
import subprocess
import tempfile
from pathlib import Path

from browser_qa import ROOT, serve
from dependencies_qa import upload
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.snapshots import digest
from transplant_qa import persisted

TARGET = "payments/guard.py"
PROMPT = "梳理支付流程：复核 库存数量（allocate reserve stock quantities）与结算状态（settlement capture payment status），保证 `final_guard` 按规则拦截无效交易。"


def policy(name, lines):
    # One function spanning several index fragments. Vary the lines to
    # distinguish genuine source windows without shipping any real corpus.
    return (
        f"def {name}(amount):\n"
        + "".join(
            f"    # Rule {i:03d}: reject invalid amounts; preserve all boundary cases. \n"
            for i in range(lines)
        )
        + "    return amount > 0\n"
    )


FILES = {
    "stock/reserve_stock.py": policy("allocate_reserve_stock_quantities", 155),
    "payments/capture_payment.py": policy("settlement_capture_payment_status", 155),
    TARGET: policy("final_guard", 105),
}


def prepare(client, token):
    repo = upload(client, "结算保障服务", FILES)
    assert repo["revision"] == digest(FILES)
    query = dict(repo_id=repo["id"], prompt=PROMPT, excluded_paths=[])
    preview = client.post("/api/context/preview", json=query).raise_for_status().json()
    order = list(dict.fromkeys(ref["path"] for ref in preview["evidence"]))
    assert len(order) == 3 and order[-1] == TARGET, order
    stale = dict(**query, context_digest=preview["digest"], pinned_paths=[TARGET])
    assert client.post("/api/context/rehearsal", json=stale).status_code == 409
    return dict(
        token=token,
        query=query,
        target=TARGET,
        digest=preview["digest"],
        order=order,
        lengths={p: len(s) for p, s in FILES.items()},
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / ".local/rehearsal-qa")
    out = parser.parse_args().out_dir.resolve()
    if not (ROOT / "web/dist/index.html").is_file():
        parser.error("Build web/dist before this check")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        db = Path(tmp) / "rehearsal.db"
        token = secrets.token_hex(24)
        cfg = Config(
            database="sqlite:///" + db.as_posix(),
            demo=False,
            embedded=False,
            keys={token: Principal("Engineering", "Alex", "developer")},
            provider="openai",
            model="fixture-rehearsal",
            base_url="https://fixture.invalid/v1",
        )
        auth = {"Authorization": "Bearer " + token}
        with TestClient(create_app(cfg), headers=auth) as c:
            data = prepare(c, token)
        before = persisted(db)
        # Neither a worker nor an inference credential is available to this API.
        with serve(cfg) as url:
            subprocess.run(
                ["node", "qa/rehearsal.cjs", url, out],
                cwd=ROOT,
                check=True,
                timeout=95,
                input=json.dumps(data).encode(),
                env=dict(os.environ, TMP=tmp, TEMP=tmp, TMPDIR=tmp),
            )
        assert persisted(db) == before, "Rehearsal changed stored records"
        with TestClient(create_app(cfg), headers=auth) as c:
            assert c.get("/api/tasks").raise_for_status().json() == []
            assert c.get("/api/quota").raise_for_status().json()["used"] == 0
    print(
        "Chrome rehearsal: stale digest blocked, zero submissions, zero calls, no database writes."
    )


if __name__ == "__main__":
    main()
