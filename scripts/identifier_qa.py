"""Real browser test for the diagnostic-only identifier mode, with offline fixtures."""

import argparse
import io
import json
import os
import subprocess
import tempfile
import zipfile
from pathlib import Path

from browser_qa import ROOT, serve
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config
from repomind.snapshots import digest
from transplant_qa import persisted

TARGET = "src/payments/settlement.ts"
TYPESCRIPT = {
    TARGET: (
        "// Business calendar\n"
        "export function calculateInvoiceDueDate(day: number, terms: number): number {\n"
        "  return day + terms;\n"
        "}\n"
    ),
    "src/payments/post.ts": (
        'import { calculateInvoiceDueDate } from "./settlement";\n'
        "export const due = calculateInvoiceDueDate(12, 3);\n"
    ),
    "examples/settlement.ts": "export function displayInvoice(): string { return 'invoice'; }\n",
    "README.md": "# Calendar example\n",
}
QUERIES = ("discount_for", "discountfor", "discunt_for", "退款")


def normal(c, repo):
    return {
        query: c.get(f"/api/repos/{repo}/search", params={"q": query}).raise_for_status().json()
        for query in QUERIES
    }


def prepare(c):
    (demo,) = c.get("/api/tasks").raise_for_status().json()
    assert demo["mode"] == "demo" and demo["usage"]["calls"] == 0
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as z:
        for path, text in TYPESCRIPT.items():
            z.writestr(path, text)
    response = c.post("/api/repos", files={"file": ("invoice-library.zip", data.getvalue())})
    repo = response.raise_for_status().json()
    assert repo["revision"] == digest(TYPESCRIPT)
    return dict(
        sample=demo["repo_id"],
        task=demo["id"],
        typescript=repo["id"],
        target=TARGET,
        baseline=normal(c, demo["repo_id"]),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / ".local/identifier-qa")
    out = parser.parse_args().out_dir.resolve()
    if not (ROOT / "web/dist/index.html").exists():
        parser.error("Build web/dist before this check")
    report = ROOT / "web/public/identifier-lab.html"
    assert (ROOT / "web/dist" / report.name).read_bytes() == report.read_bytes(), "Outdated report"
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        db = Path(tmp) / "identifier.db"
        cfg = Config(database="sqlite:///" + db.as_posix(), embedded=False, verify_sample=False)
        with TestClient(create_app(cfg)) as client:
            fixture = prepare(client)
        checksum = persisted(db)
        with serve(cfg) as url:
            subprocess.run(
                ["node", "qa/identifier.cjs", url, out, report],
                cwd=ROOT,
                check=True,
                input=json.dumps(fixture).encode(),
                timeout=95,
                env=dict(os.environ, TMP=tmp, TEMP=tmp, TMPDIR=tmp),
            )
        assert persisted(db) == checksum, "Search diagnostics altered stored records"
        with TestClient(create_app(cfg)) as client:
            assert normal(client, fixture["sample"]) == fixture["baseline"]
    print("Identifier diagnostics: unchanged database and ordinary search after restart.")


if __name__ == "__main__":
    main()
