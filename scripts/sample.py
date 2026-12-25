"""Export the synthetic sample. --live is explicit, opt-in and restricted to this fixture."""

import argparse
import io
import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))
from repomind.sample import SAMPLE_FILES, SAMPLE_PROMPT  # noqa: E402


def run_live():
    from repomind.config import Config
    from repomind.disclosure import sample_context
    from repomind.flow import execute
    from repomind.indexer import build_index

    cfg = Config.load(worker=True)
    if not cfg.remote or cfg.demo:
        raise SystemExit("Configure team mode, HTTPS model provider, key and model first.")
    if cfg.daily_call_limit is not None or cfg.workspace_call_limits:
        raise SystemExit("Workspace quota configured. Submit the sample through the API instead.")
    repo = SimpleNamespace(sample=True, files=SAMPLE_FILES, graph=build_index(SAMPLE_FILES))
    task = SimpleNamespace(
        prompt=SAMPLE_PROMPT, mode="remote", model=cfg.model, route_id=cfg.route_id
    )
    sample_context(cfg, repo, task)
    outcome = {}

    def emit(kind, message, paths=(), **updates):
        outcome.update(updates)
        print(f"{kind}: {message}", flush=True)

    execute(cfg, task, repo, emit)
    print(
        json.dumps(
            {k: outcome.get(k) for k in ("status", "usage", "checks")}, ensure_ascii=False, indent=2
        )
    )
    if outcome.get("status") != "pending_review":
        raise SystemExit(1)
    print("Patch preview only. No files written or commits created.")
    print(outcome["diff"])


def export_handoff(dest: Path):
    """Build a labelled synthetic review, not a substitute for a real human approval."""
    from hashlib import sha256

    from repomind import handoff, indexer, sandbox
    from repomind.sample import SAMPLE_EDITS, SAMPLE_PLAN, SAMPLE_SUMMARY
    from repomind.snapshots import digest

    if dest.suffix.lower() != ".zip" or dest.exists():
        raise SystemExit("Choose a new .zip path; existing files will not be overwritten.")
    files = SAMPLE_FILES.copy()
    base = digest(files)
    graph = indexer.build_index(files)
    updated, patch = sandbox.validate_edits(files, SAMPLE_EDITS)
    repo = SimpleNamespace(name="orbit-shop-fixture", revision=base, files=files, graph=graph)
    task = SimpleNamespace(
        id=digest(["synthetic-handoff", base])[:32],
        requested_by="Fixture Author",
        status="approved",
        mode="demo",
        model=None,
        prompt=SAMPLE_PROMPT,
        plan=SAMPLE_PLAN,
        summary=SAMPLE_SUMMARY,
        diff=patch,
        refs=indexer.search(files, graph, SAMPLE_PROMPT),
        checks=sandbox.verify(files, updated, run_tests=False),
        usage=dict(calls=0, input_tokens=0, output_tokens=0, reported_calls=0),
        review=dict(
            actor="Fixture Reviewer",
            decision="approve",
            at="2000-01-01T00:00:00+00:00",
            comment="合成样例，不代表真实人工审批。",
            handoff_version=2,
            base_revision=base,
            patch_sha256=sha256(patch.encode()).hexdigest(),
        ),
    )
    payload = handoff.package(task, repo)
    publish(dest, payload)
    print("Synthetic review only; no identity or provider involved.")
    print(f"task={task.id} base={base} result={digest(updated)}")
    print(dest)


def publish(dest, payload):
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
        ready = Path(temp) / "complete.zip"
        ready.write_bytes(payload)
        try:
            os.link(ready, dest)
        except FileExistsError:
            raise SystemExit("Output already exists.") from None


def export_drift(dest):
    """Reproducible target with an independent change outside both pricing hunks."""
    if dest.suffix.lower() != ".zip" or dest.exists():
        raise SystemExit("Choose a new .zip path; existing files will not be overwritten.")
    files = SAMPLE_FILES.copy()
    path = "shop/pricing.py"
    anchor = "    @property\n    def total_cents"
    if files[path].count(anchor) != 1:
        raise SystemExit("Sample changed, please update the preview target.")
    files[path] = "# 结账页展示优惠提示。\n\n" + files[path].replace(
        anchor,
        "    @property\n    def has_discount(self) -> bool:\n"
        "        return self.discount_cents > 0\n\n" + anchor,
    )
    files["README.md"] += "\n结账页可以通过 Quote.has_discount 展示优惠提示。\n"
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        for name, text in sorted(files.items()):
            z.writestr(zipfile.ZipInfo(name), text)
    publish(dest, data.getvalue())
    print(dest)


def main():
    cli = argparse.ArgumentParser()
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument(
        "--pair",
        action="store_true",
        help="Also export the second synthetic revision for local comparison.",
    )
    mode.add_argument(
        "--handoff",
        type=Path,
        metavar="OUTPUT.zip",
        help="Write a synthetic v2 review ZIP offline, without an API or external packages.",
    )
    mode.add_argument(
        "--drift",
        type=Path,
        metavar="OUTPUT.zip",
        help="Write the independent Orbit Shop target for the transplant preview.",
    )
    mode.add_argument(
        "--live",
        action="store_true",
        help="Send only the synthetic task to your configured API (up to 3 requests).",
    )
    opts = cli.parse_args()
    if opts.drift is not None:
        export_drift(opts.drift)
        return
    if opts.handoff is not None:
        export_handoff(opts.handoff)
        return
    if opts.live:
        run_live()
        return
    samples = {"orbit-shop": SAMPLE_FILES}
    if opts.pair:
        from repomind.snapshots import example_files

        samples["orbit-shop-v2"] = example_files()
    for label, files in samples.items():
        dest = ROOT / "release" / f"{label}.zip"
        dest.parent.mkdir(exist_ok=True)
        with zipfile.ZipFile(dest.with_suffix(".tmp"), "w", zipfile.ZIP_DEFLATED) as z:
            for name, src in sorted(files.items()):
                z.writestr(name, src)
        os.replace(dest.with_suffix(".tmp"), dest)
        print(dest)
    print(SAMPLE_PROMPT)


if __name__ == "__main__":
    main()
