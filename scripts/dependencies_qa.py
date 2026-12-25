"""Read-only browser QA for dependency changes in synthetic Python/TS snapshots."""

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
from dependency_sample import BASE, HEAD
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from repomind.snapshots import digest
from transplant_qa import persisted


def mesh():
    """Fourteen disjoint two-way groups linked by one-way bridges: 54 edges."""
    files = {}
    edges = []
    for i in range(14):
        for j in (0, 1):
            source = f"lane_{i:02}_{j}"
            targets = [f"lane_{i:02}_{1 - j}"]
            if i:
                targets.append(f"lane_{i - 1:02}_{j}")
            path = f"mesh/{source}.py"
            files[path] = "".join(f"import mesh.{target}\n" for target in targets)
            edges.extend((path, f"mesh/{target}.py") for target in targets)
    assert len(edges) == 54
    return {**HEAD, **files}, sorted(edges)


def upload(client, name, files):
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, source in files.items():
            archive.writestr(path, source)
    r = client.post(
        "/api/repos", files={"file": ("sample.zip", payload.getvalue())}, data={"name": name}
    )
    repo = r.raise_for_status().json()
    assert repo["revision"] == digest(files)
    return dict(id=repo["id"], revision=repo["revision"], name=name)


def prepare(client):
    large, edges = mesh()
    unchanged = {**HEAD, "worker/retry.py": "# Retry policy\n" + HEAD["worker/retry.py"]}
    return dict(
        base=upload(client, "订单处理 · 1.0", BASE),
        head=upload(client, "订单处理 · 2.0", HEAD),
        stable=upload(client, "注释修订", unchanged),
        many=upload(client, "批次分片", large),
        mesh_edges=edges,
        sources={"worker/retry.py": HEAD["worker/retry.py"], "ui/panel.ts": BASE["ui/panel.ts"]},
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / ".local/dependencies-qa")
    out = parser.parse_args().out_dir.resolve()
    if not (ROOT / "web/dist/index.html").is_file():
        parser.error("Build web/dist before this check")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        db = Path(tmp) / "dependencies.db"
        author, reviewer = secrets.token_hex(24), secrets.token_hex(24)
        cfg = Config(
            database="sqlite:///" + db.as_posix(),
            embedded=False,
            demo=False,
            keys={
                author: Principal("Engineering", "Creator", "developer"),
                reviewer: Principal("Engineering", "Reviewer", "reviewer"),
            },
        )
        with TestClient(create_app(cfg), headers={"Authorization": "Bearer " + author}) as client:
            data = prepare(client)
        before = persisted(db)
        with serve(cfg) as url:
            subprocess.run(
                ["node", "qa/dependencies.cjs", url, out],
                cwd=ROOT,
                check=True,
                input=json.dumps(dict(token=reviewer, **data)).encode(),
                timeout=100,
                env=dict(os.environ, TEMP=tmp, TMP=tmp, TMPDIR=tmp),
            )
        assert persisted(db) == before, "Dependency inspection changed stored data"
    print("Four synthetic snapshots: read-only reviewer; database unchanged.")


if __name__ == "__main__":
    main()
