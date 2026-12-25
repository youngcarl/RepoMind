"""Measure browser-side business JSON budgets without queueing any actual work."""

import argparse
import json
import os
import secrets
import subprocess
import tempfile
from itertools import permutations
from pathlib import Path

from browser_qa import ROOT, serve
from dependencies_qa import upload
from fastapi.testclient import TestClient
from repomind.api import create_app
from repomind.config import Config, Principal
from transplant_qa import persisted

PINS = ["alpha.md", "beta.md"]
PROMPT = "请同步核对以下三个规则表 " + ", ".join(chr(96) + p + chr(96) for p in (*PINS, "gamma.md"))


def files_for(lines):
    return {
        p: "# " + p[:-3] + "\n" + (line + "\n") * 72
        for p, line in zip([*PINS, "gamma.md", "zeta.md"], lines, strict=False)
    }


ASCII = "x" * 160
QUOTES = '"' * 160
CASES = [
    ("ascii", [ASCII] * 3, "fits"),
    ("chinese", ["中" * 160] * 3, "fits"),
    ("quotes", [QUOTES] * 3, "over"),
    ("mixed", ['"' * 110 + "x" * 50] * 3, "depends"),
    ("rescue", [QUOTES, QUOTES, '"' * 50 + "x" * 110, ASCII], "over"),
]


def compact_length(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def bounds(files, paths, prompt):
    # These fixtures have all retrieval anchors on their first line. Their
    # selected source windows are exact prefixes of 11k, 11k and 4k.
    sources = {p: files[p][:n] for p, n in zip(paths, [11000, 11000, 4000], strict=False)}
    assert sum(map(len, sources.values())) == 26000
    minimum = compact_length(dict(task=prompt, plan=["a"], sources=sources))
    maximum = compact_length(dict(task=prompt, plan=["\x01" * 300] * 6, sources=sources))
    repair = dict(
        task=prompt,
        plan=["a"],
        sources=sources,
        diagnostic="\x01" * 950,
        previous_edits=[dict(path=max(sources, key=len), after="\x01" * 850)] * 6,
    )
    extra = compact_length(repair) - minimum
    state = "over" if minimum > 48000 else "fits" if maximum <= 48000 else "depends"
    return dict(
        source_json=compact_length(sources),
        edit_min=minimum,
        edit_max=maximum,
        state=state,
        limit=48000,
        repair_extra_max=extra,
    )


def prepare(client, token):
    cases = []
    for name, lines, expected in CASES:
        files = files_for(lines)
        repo = upload(client, "支付规则-" + name, files)
        query = dict(repo_id=repo["id"], prompt=PROMPT, excluded_paths=[])
        if name == "rescue":
            query["prompt"] = "复核支付规则表 alpha beta alpha beta alpha beta gamma zeta。"
        else:
            query["pinned_paths"] = PINS
        pre = client.post("/api/context/preview", json=query).raise_for_status().json()
        order = list(
            dict.fromkeys([*query.get("pinned_paths", []), *(r["path"] for r in pre["evidence"])])
        )
        assert order == list(files), order
        assert all(next(r for r in pre["evidence"] if r["path"] == p)["start"] == 1 for p in files)
        baseline = bounds(files, order, query["prompt"])
        assert baseline["state"] == expected
        # Compare the displayed alternative against an independently serialized
        # payload for whichever permutation was actually selected by the server.
        alternatives = {}
        if name == "rescue":
            for seq in permutations(order):
                limits = bounds(files, seq, query["prompt"])
                if limits["state"] == "fits":
                    alternatives[",".join(seq)] = limits
            assert alternatives
        cases.append(
            dict(
                name=name,
                query=query,
                digest=pre["digest"],
                baseline=baseline,
                alternatives=alternatives,
                order=order,
            )
        )
    assert cases[0]["baseline"] == cases[1]["baseline"]
    return dict(token=token, cases=cases)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / ".local/payload-qa")
    out = parser.parse_args().out_dir.resolve()
    if not (ROOT / "web/dist/index.html").is_file():
        parser.error("Build web/dist before this check")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        db = Path(tmp) / "payload.db"
        token = secrets.token_hex(24)
        cfg = Config(
            database="sqlite:///" + db.as_posix(),
            demo=False,
            embedded=False,
            keys={token: Principal("Engineering", "Alex", "developer")},
            provider="openai",
            model="fixture-payload",
            base_url="https://fixture.invalid/v1",
        )
        auth = {"Authorization": "Bearer " + token}
        with TestClient(create_app(cfg), headers=auth) as c:
            data = prepare(c, token)
        before = persisted(db)
        # Neither a worker nor an inference credential is available to this API.
        with serve(cfg) as url:
            subprocess.run(
                ["node", "qa/payload.cjs", url, out],
                cwd=ROOT,
                check=True,
                timeout=95,
                input=json.dumps(data).encode(),
                env=dict(os.environ, TMP=tmp, TEMP=tmp, TMPDIR=tmp),
            )
        assert persisted(db) == before, "Payload inspection changed stored records"
        with TestClient(create_app(cfg), headers=auth) as c:
            assert c.get("/api/tasks").raise_for_status().json() == []
            assert c.get("/api/quota").raise_for_status().json()["used"] == 0
    print(
        "Chrome payload: invalid payload blocked, zero submissions, zero calls, no database writes."
    )


if __name__ == "__main__":
    main()
