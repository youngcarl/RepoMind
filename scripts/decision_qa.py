"""Chrome acceptance for the demo-only assessment. Never run the sample programs."""

import argparse
import ast
import json
import os
import secrets
import subprocess
import tempfile
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from agentbench.cases import CASES
from browser_qa import ROOT, serve
from repomind.config import Config, Principal
from repomind.sandbox import _patch
from transplant_qa import persisted


def tests(source):
    return sum(
        isinstance(n, ast.FunctionDef) and n.name.startswith("test_")
        for n in ast.walk(ast.parse(source))
    )


def load_cases():
    """Independently reconstruct all ten patches from the fixed source fixture."""
    data = json.loads((ROOT / "web/src/decision-lab.json").read_text(encoding="utf8"))
    oracle = json.loads(
        (ROOT / "scripts/agentbench/decision-oracle.json").read_text(encoding="utf8")
    )
    encoded = json.dumps(
        [asdict(case) for case in CASES], ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    assert oracle["dataset_sha256"] == sha256(encoded.encode()).hexdigest()
    assert data["version"] == 1 and len(data["cases"]) == len(CASES) == 5
    for i, (row, case) in enumerate(zip(data["cases"], CASES, strict=True)):
        for attr in ("slug", "title", "target"):
            assert row[attr] == getattr(case, attr), attr
        symbol = row["symbol"]
        assert f"def {symbol}(" in case.before
        assert row["prompt"] == case.prompt + f" 修改 `{case.target}` 的 `{symbol}`。"
        expected = ("reject", "approve") if i % 2 == 0 else ("approve", "reject")
        visible = sum(tests(src) for path, src in case.files.items() if path.startswith("tests/"))
        hidden = tests(case.hidden)
        assert visible > 0 and hidden >= 3
        for decision, choice in zip(expected, row["choices"], strict=True):
            assert choice["decision"] == decision
            approved = decision == "approve"
            saved = oracle["cases"][case.slug]["gold" if approved else "near_miss"]
            assert {
                k: choice[k] for k in ("visible", "visible_failed", "hidden", "hidden_failed")
            } == saved
            assert choice["visible"] == visible and choice["visible_failed"] == 0
            assert choice["hidden"] == hidden and choice["hidden_failed"] == int(not approved)
            source = case.files[case.target]
            assert source.count(case.before) == 1
            result = source.replace(case.before, case.after if approved else case.near_miss)
            files, patch = _patch(case.files, {**case.files, case.target: result})
            assert files == [case.target] and choice["patch"] == patch
            assert choice["patch_sha256"] == sha256(patch.encode()).hexdigest()
            stages = choice["stages"]
            names = [step["stage"] for step in stages]
            assert names in (["planning", "edit"], ["planning", "edit", "repair"])
            assert (
                bool(choice["diagnostic"]) == bool(choice["rejected_edit"]) == ("repair" in names)
            )
            seqs = [step["seq"] for step in stages]
            assert seqs == sorted(set(seqs))
            assert choice["hunks"]
    return data["cases"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / ".local/decision-qa")
    out = parser.parse_args().out_dir.resolve()
    if not (ROOT / "web/dist/index.html").is_file():
        parser.error("Build web/dist before this check")
    out.mkdir(parents=True, exist_ok=True)
    cases = load_cases()
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        db, team_db = (Path(tmp) / name for name in ("demo.db", "team.db"))
        token = secrets.token_hex(24)
        demo = Config(database="sqlite:///" + db.as_posix(), embedded=False)
        team = Config(
            database="sqlite:///" + team_db.as_posix(),
            embedded=False,
            demo=False,
            keys={token: Principal("Quality", "Reviewer", "reviewer")},
        )
        with serve(demo) as url, serve(team) as control:
            before = persisted(db), persisted(team_db)
            subprocess.run(
                ["node", "qa/decision.cjs", url, control, out],
                cwd=ROOT,
                check=True,
                timeout=100,
                input=json.dumps(dict(cases=cases, token=token)).encode(),
                env=dict(os.environ, TEMP=tmp, TMP=tmp, TMPDIR=tmp),
            )
        assert (persisted(db), persisted(team_db)) == before, "Assessment changed stored data"
    print("Demo + team: ten source patches matched; both databases remained unchanged.")


if __name__ == "__main__":
    main()
