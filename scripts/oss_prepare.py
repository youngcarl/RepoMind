"""Fetch only hash-pinned public baselines and wheels. Does not import repository code."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))
sys.path.insert(0, str(ROOT / "scripts"))
from oss_sandbox import AREAS, CACHE, CASES, SUITE  # noqa: E402


def ensure(job):
    path, url, expected = job
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise RuntimeError(f"Cached file does not match manifest: {path.name}")
        return
    if not url.startswith(("https://codeload.github.com/", "https://files.pythonhosted.org/")):
        raise ValueError("unexpected download host")
    for attempt in range(3):
        try:
            with httpx.stream("GET", url, timeout=65, follow_redirects=False, trust_env=False) as r:
                r.raise_for_status()
                data = bytearray()
                for part in r.iter_bytes():
                    data.extend(part)
                    if len(data) > 64 * 1024**2:
                        raise ValueError("size")
            break
        except httpx.HTTPError:
            if attempt == 2:
                raise
    if hashlib.sha256(data).hexdigest() != expected:
        raise RuntimeError("Download digest mismatch")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        out.write(data)
    os.replace(out.name, path)


def prepare():
    jobs = {}
    for case in CASES:
        project, rev = case["project"], case["revision"]
        dest = CACHE / AREAS[project] / "base.zip"
        jobs[dest] = (dest, f"https://codeload.github.com/{project}/zip/{rev}", case["sha256"])
    for area, group in json.loads((SUITE / "dependencies.json").read_text("utf8")).items():
        for name, spec in group.items():
            dest = CACHE / area / "wheels" / name
            jobs[dest] = (dest, spec["url"], spec["sha256"])
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(ensure, jobs.values()))
    print(f"{len(jobs)} pinned public artifacts ready")


if __name__ == "__main__":
    prepare()
