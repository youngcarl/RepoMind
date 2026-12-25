"""Local-only Chrome acceptance of mention coverage before sharing any source."""

import argparse
import io
import json
import os
import secrets
import subprocess
import tempfile
import zipfile
from pathlib import Path

from browser_qa import ROOT, serve
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.sample import SAMPLE_FILES
from repomind.snapshots import digest
from transplant_qa import persisted

TARGET = "billing/policy.py"
ARCHIVE = "archive/policy.py"
PRIVATE = "audit/shadow.py"
METHOD = "ChargePolicy.quote_cents"
PROMPT = (
    "核对 `billing/policy.py` 中的 `ChargePolicy.quote_cents`，辨别同名 `policy.py` 和 "
    "`normalize_amount`。对照 `shop/pricing.py`，并检查 `audit/shadow.py`、`HiddenAudit` 与 `unknown_rule`。"
)
FILES = {
    **SAMPLE_FILES,
    TARGET: (
        "class ChargePolicy:\n"
        "    def quote_cents(self, units):\n"
        "        total = units\n"
        + "".join(f"        # 结算窗口 {i:03} · 保留金额边界和原始舍入规则。\n" for i in range(100))
        + "        return max(0, total)\n\n\ndef normalize_amount(n):\n    return max(0, n)\n"
    ),
    ARCHIVE: "def normalize_amount(n):\n    return abs(n)\n",
    PRIVATE: "class HiddenAudit:\n    note = 'SYNTHETIC_PRIVATE_MARKER'\n",
}


def prepare(client, token):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        for path, text in FILES.items():
            z.writestr(path, text)
    uploaded = client.post("/api/repos", files={"file": ("billing-scope.zip", archive.getvalue())})
    repo = uploaded.raise_for_status().json()
    assert repo["revision"] == digest(FILES)
    query = dict(repo_id=repo["id"], prompt=PROMPT, excluded_paths=[PRIVATE])
    first = client.post("/api/context/preview", json=query).raise_for_status().json()
    stale = dict(**query, context_digest=first["digest"], pinned_paths=[TARGET])
    assert client.post("/api/context/coverage", json=stale).status_code == 409
    return dict(
        token=token,
        query=query,
        target=TARGET,
        archive=ARCHIVE,
        hidden=PRIVATE,
        method=METHOD,
        digest=first["digest"],
        lines=len(FILES[TARGET].splitlines()),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / ".local/coverage-qa")
    out = parser.parse_args().out_dir.resolve()
    if not (ROOT / "web/dist/index.html").is_file():
        parser.error("Build web/dist before this check")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        db = Path(tmp) / "coverage.db"
        token = secrets.token_hex(24)
        cfg = Config(
            database="sqlite:///" + db.as_posix(),
            demo=False,
            embedded=False,
            keys={token: Principal("Engineering", "Alex", "developer")},
            provider="openai",
            model="fixture-coverage",
            base_url="https://fixture.invalid/v1",
        )
        auth = {"Authorization": "Bearer " + token}
        with TestClient(create_app(cfg), headers=auth) as c:
            data = prepare(c, token)
        before = persisted(db)
        # Neither a worker nor an inference credential is available to this API.
        with serve(cfg) as url:
            subprocess.run(
                ["node", "qa/coverage.cjs", url, out],
                cwd=ROOT,
                check=True,
                timeout=95,
                input=json.dumps(data).encode(),
                env=dict(os.environ, TMP=tmp, TEMP=tmp, TMPDIR=tmp),
            )
        assert persisted(db) == before, "Coverage changed stored records"
        with TestClient(create_app(cfg), headers=auth) as c:
            assert c.get("/api/tasks").raise_for_status().json() == []
            assert c.get("/api/quota").raise_for_status().json()["used"] == 0
    print(
        "Chrome coverage: stale digest blocked, zero submissions, zero calls, no database writes."
    )


if __name__ == "__main__":
    main()
