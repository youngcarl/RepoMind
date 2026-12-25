"""Verify references against a synthetic plan/edit/repair and an untouched replay."""

import argparse
import ast
import io
import json
import os
import secrets
import subprocess
import tempfile
import zipfile
from hashlib import sha256
from pathlib import Path

from browser_qa import ROOT, serve
from evidence_qa import PRICE, TEST, large_fixture, remote
from fastapi.testclient import TestClient
from repomind.api import create_app, seed
from repomind.config import Config, Principal
from repomind.sample import SAMPLE_FILES
from repomind.snapshots import digest
from repomind.store import EvidenceReceipt
from transplant_qa import persisted

ARCHIVE = "archive/pricing.py"
PROMPT = (
    "修改 `discount_for` 和 `shop/pricing.py`；区分 `pricing.py`。"
    "在 `tests/test_checkout.py` 补充 `CheckoutTests`，并保留 "
    "`CheckoutTests.test_receipt_records_total` 的既有行为。"
    "对照 `shop/refunds.py` 与 `missing_rule`。"
)


def expected_items(files, fixture):
    """Independent oracle: match character positions actually sent to MockTransport."""

    def candidate(path, symbol=None, hunks=()):
        source = files[path]
        lines = source.splitlines(keepends=True)
        start, end = 1, len(lines)
        if symbol:
            scope = ast.parse(source)
            for part in symbol.split("."):
                scope = next(node for node in scope.body if getattr(node, "name", None) == part)
            start, end = scope.lineno, scope.end_lineno
            if isinstance(scope, ast.ClassDef):
                # Only the header precedes the first method's separate index chunk.
                end = scope.body[0].lineno - 1
        offsets = [0]
        for line in lines:
            offsets.append(offsets[-1] + len(line))
        wanted = {i for i in range(offsets[start - 1], offsets[end]) if source[i] != "\n"}

        def grade(spans):
            sent = set()
            for span in spans:
                if span["path"] == path:
                    first = offsets[span["start"] - 1] + span["start_column"] - 1
                    sent.update(range(first, first + span["characters"]))
            if wanted <= sent:
                return "full"
            return "none" if wanted.isdisjoint(sent) else "partial"

        # evidence_qa.remote already asserted edit and repair sources were identical.
        return dict(
            path=path,
            symbol=symbol,
            start=start,
            end=end,
            pinned=path == PRICE,
            coverage=[
                grade(fixture["retrieval"]),
                grade(fixture["windows"]),
                grade(fixture["windows"]),
            ],
            hunks=list(hunks),
        )

    # The sample adds constants before the changed discount function; the test
    # insertion lies between the class header and the first method's own chunk.
    price = candidate(PRICE, hunks=[1, 2])
    targets = {
        "discount_for": [candidate(PRICE, "discount_for", [2])],
        PRICE: [price],
        "pricing.py": [candidate(ARCHIVE), price],
        TEST: [candidate(TEST, hunks=[1])],
        "CheckoutTests": [candidate(TEST, "CheckoutTests")],
        "CheckoutTests.test_receipt_records_total": [
            candidate(TEST, "CheckoutTests.test_receipt_records_total")
        ],
        "shop/refunds.py": [],
        "missing_rule": [],
    }
    return [
        dict(
            mention=k,
            kind="path" if k.endswith(".py") else "symbol",
            total=len(v),
            state=("missing", "unique", "ambiguous")[len(v)],
            candidates=v,
        )
        for k, v in targets.items()
    ]


def prepare(client, cfg):
    seed(cfg, client.app.state.sessions)
    (demo,) = client.get("/api/tasks").raise_for_status().json()
    replay = dict(
        task_id=demo["id"],
        repo=demo["repo_id"],
        mode="demo",
        revision=digest(SAMPLE_FILES),
        patch_sha256=sha256(demo["diff"].encode()).hexdigest(),
        items=[],
    )
    files = {**large_fixture(), ARCHIVE: "def archive_quote(n):\n    return n\n"}
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w", zipfile.ZIP_DEFLATED) as zip_file:
        for path, text in files.items():
            zip_file.writestr(path, text)
    response = client.post(
        "/api/repos", files={"file": ("shop-references.zip", payload.getvalue())}
    )
    repo = response.raise_for_status().json()
    assert repo["revision"] == digest(files)
    query = dict(
        repo_id=repo["id"], prompt=PROMPT, pinned_paths=[PRICE], excluded_paths=["shop/refunds.py"]
    )
    preview = client.post("/api/context/preview", json=query).raise_for_status().json()
    body = dict(**query, mode="remote", confirm_remote=True, context_digest=preview["digest"])
    recorded = remote(client, cfg, files, body, "references-recorded")
    recorded["items"] = expected_items(files, recorded)
    old = remote(client, cfg, files, body, "references-legacy")
    old.update(stages=[], items=[])
    with client.app.state.sessions.begin() as db:

        def frames(case):
            return db.get(EvidenceReceipt, case["task_id"]).frames

        (demo_frame,) = frames(replay)
        replay["stages"] = [
            dict(stage=name, seq=demo_frame["seq"]) for name in ("planning", "edit")
        ]
        recorded["stages"] = [dict(stage=f["stage"], seq=f["seq"]) for f in frames(recorded)]
        assert [f["stage"] for f in recorded["stages"]] == ["planning", "edit", "repair"]
        # Only this disposable synthetic copy predates evidence receipts.
        db.delete(db.get(EvidenceReceipt, old["task_id"]))
    cases = dict(recorded=recorded, replay=replay, unavailable=old)
    for case in cases.values():
        for key in ("retrieval", "windows", "attempts"):
            case.pop(key, None)
    return cases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / ".local/references-qa")
    out = parser.parse_args().out_dir.resolve()
    if not (ROOT / "web/dist/index.html").is_file():
        parser.error("Build web/dist before this check")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        db = Path(tmp) / "references.db"
        token = secrets.token_hex(24)
        cfg = Config(
            database="sqlite:///" + db.as_posix(),
            embedded=False,
            demo=False,
            keys={
                token: Principal("Studio", "Alex", "developer"),
            },
            provider="openai",
            model="fixture-references",
            base_url="https://fixture.invalid/v1",
        )
        with TestClient(create_app(cfg), headers={"Authorization": "Bearer " + token}) as client:
            cases = prepare(client, cfg)
        before = persisted(db)
        with serve(cfg) as url:
            subprocess.run(
                ["node", "qa/references.cjs", url, out],
                cwd=ROOT,
                check=True,
                timeout=100,
                env=dict(os.environ, TEMP=tmp, TMP=tmp, TMPDIR=tmp),
                input=json.dumps(dict(token=token, cases=cases)).encode(),
            )
        assert persisted(db) == before, "Opening references changed stored data"
    print("Replay + mock plan/edit/repair + missing receipt: no database changes.")


if __name__ == "__main__":
    main()
