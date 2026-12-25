"""Pin RepoMind wire semantics in CI. No credentials, network or model provider needed."""

import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def check(data, producer):
    """Allow additive fields and newer releases but never assume incompatible semantics."""

    def require(value, code):
        if not value:
            raise ValueError(code)

    require(isinstance(data, dict) and data.get("schema") == "repomind.capabilities/v1", "schema")
    intake = data.get("intake")
    gate = data.get("gate")
    bundle = data.get("handoff")
    require(isinstance(intake, dict) and intake.get("schema") == "repomind.intake/v1", "intake")
    require(intake.get("can_submit") is True, "role")
    require(
        all(
            intake.get(k) is False
            for k in ("producer_verified", "executes_source", "invokes_model")
        )
        and intake.get("existing_only") is True,
        "boundary",
    )
    require(
        isinstance(intake.get("producers"), list) and producer in intake["producers"], "producer"
    )
    require(isinstance(intake.get("formats"), list) and "git-diff" in intake["formats"], "format")
    for key, minimum in (("max_bytes", 65536), ("max_files", 4), ("max_hunks", 1024)):
        require(type(intake.get(key)) is int and intake[key] >= minimum, key)
    require(
        isinstance(gate, dict)
        and gate.get("schema") == "repomind.gate/v1"
        and gate.get("policy_schema") == "repomind.gate-policy/v1"
        and isinstance(gate.get("policy_digest"), str)
        and re.fullmatch("[a-f0-9]{64}", gate["policy_digest"])
        and isinstance(gate.get("verdicts"), list)
        and sorted(gate["verdicts"]) == ["block", "pass", "review"],
        "gate",
    )
    require(
        isinstance(bundle, dict)
        and type(bundle.get("version")) is int
        and bundle["version"] == 2
        and bundle.get("external_anchor") == "intake_digest",
        "handoff",
    )


def local():
    sys.path.insert(0, str(ROOT / "api"))
    from fastapi.testclient import TestClient
    from repomind import __version__
    from repomind.api import create_app
    from repomind.config import Config

    with tempfile.TemporaryDirectory() as temp:
        cfg = Config(
            database="sqlite:///" + (Path(temp) / "contract.db").as_posix(),
            embedded=False,
            demo=True,
        )
        with TestClient(create_app(cfg)) as client:
            data = client.get("/api/capabilities").raise_for_status().json()
            if data["release"] != __version__:
                raise ValueError("release")
            version = json.loads((ROOT / "web/package.json").read_bytes())["version"]
            lock = json.loads((ROOT / "web/package-lock.json").read_bytes())
            if any(
                v != __version__
                for v in (version, lock["version"], lock["packages"][""]["version"])
            ):
                raise ValueError("release")
            return data


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate")
    return dict(pairs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--manifest", type=Path, help="Saved GET /api/capabilities response; do not make a request"
    )
    parser.add_argument(
        "--producer", default="other", choices=["cursor", "claude-code", "codex", "other"]
    )
    parser.add_argument("--expect-policy", help="Optional independently trusted policy digest")
    args = parser.parse_args()
    try:
        if args.manifest:
            with args.manifest.open("rb") as f:
                raw = f.read(32769)
            if len(raw) > 32768:
                raise ValueError("size")
            data = json.loads(raw.decode("utf8"), object_pairs_hook=_unique)
        else:
            data = local()
        check(data, args.producer)
        if args.expect_policy is not None and args.expect_policy != data["gate"]["policy_digest"]:
            raise ValueError("policy")
    except (ValueError, TypeError, LookupError, OSError, RecursionError):
        print('{"ok":false,"code":"incompatible"}')
        return 1
    print(
        json.dumps(
            {"ok": True, "policy_digest": data["gate"]["policy_digest"], "producer": args.producer}
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
