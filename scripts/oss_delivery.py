"""Combine approved changes from ONE complete remote batch. Offline; never infer or score."""

from __future__ import annotations

import argparse
import difflib
import io
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "api"), str(ROOT)]
from scripts import oss_report as report  # noqa: E402
from scripts import oss_sandbox as box  # noqa: E402
from scripts.oss_sandbox import check, sha  # noqa: E402


def admitted(batch):
    """The one selected batch must contain a decision on every case."""
    rows = batch["results"]
    check(
        batch["delivery_rate"] is not None
        and [r["id"] for r in rows] == [c["id"] for c in box.CASES]
        and len({r["task"] for r in rows}) == len(rows)
        and len({r["model"] for r in rows}) == 1
        and all(r["mode"] == "openai" and r["task"].strip() for r in rows),
        "not_single_complete_batch",
    )
    projects = list(dict.fromkeys(c["project"] for c in box.CASES))
    return [p for p in projects if all(r["ok"] for r in rows if r["project"] == p)]


def combine(original, edits):
    """Reject conflicts, out-of-scope edits and order dependence, including same-path changes."""

    def replay(order):
        head = original.copy()
        for path, patch in order:
            check(path in head, "scope")
            head.update(box.apply({path: head[path]}, patch, [path]))
        return head

    head = replay(edits)
    check(head == replay(reversed(edits)), "order_dependent")
    diff = "".join(
        "".join(
            difflib.unified_diff(
                original[p].splitlines(True),
                head[p].splitlines(True),
                fromfile="a/" + p,
                tofile="b/" + p,
            )
        )
        for p in sorted(original)
    )
    check(box.apply(original, diff, sorted(original)) == head, "merged_checkout")
    return head, diff


def integrate(project, batch, evidence, target):
    cases = [c for c in box.CASES if c["project"] == project]
    first = cases[0]
    check(
        len(cases) == 2
        and all(
            (c["sha256"], c["revision"]) == (first["sha256"], first["revision"]) for c in cases
        ),
        "different_checkout",
    )
    paths = sorted({c["target"] for c in cases})
    with zipfile.ZipFile(box.source(first)[1]) as source:
        prefix = source.namelist()[0].split("/")[0] + "/"
        original = {p: source.read(prefix + p).decode("utf8") for p in paths}
    records = {r["id"]: r for r in batch["results"]}
    edits, components = [], []
    for case in cases:
        item, path = case["id"], case["target"]
        row = records[item]
        check(
            row["ok"] and row["mode"] == "openai" and row["stage"] == "verified",
            "not_remote_delivery",
        )
        prefix = batch["label"] + "/" + item + "/"
        raw = evidence.read(prefix + "candidate.patch")
        check(sha(raw) == row["patch"], "different_candidate")
        patch = raw.decode("utf8")
        single = box.apply({path: original[path]}, patch, [path])
        check(
            sha(single[path].encode()) == row["docker"]["overlay_sha256"][path], "single_checkout"
        )
        edits.append((path, patch))
        components.append(
            dict(id=item, task=row["task"], sha256=row["patch"], archive=row["archive"])
        )
        target.writestr("reviews/" + item + ".zip", evidence.read(prefix + "review.zip"))
    head, diff = combine(original, edits)
    checks = []
    for c in cases:
        result = box.test_combined(c, head)
        checks.append(dict(id=c["id"], **result))
        print(project, c["id"], result["native"], flush=True)
    dest = "patches/" + project.split("/")[1] + ".patch"
    target.writestr(dest, diff.encode())
    return dict(
        project=project,
        revision=first["revision"],
        changed=paths,
        patch=dest,
        sha256=sha(diff.encode()),
        order_independent=True,
        components=components,
        checks=checks,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trial", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    check(args.out.suffix.lower() == ".zip" and not args.out.exists(), "output_must_be_new_zip")
    source, buf = io.BytesIO(), io.BytesIO()
    with zipfile.ZipFile(source, "w") as archive:
        batch = report.audit(args.trial, True, archive, trial=1)
    selected = admitted(batch)
    check(selected, "no_complete_project")
    model = batch["results"][0]["model"]
    with (
        zipfile.ZipFile(source) as evidence,
        zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as dst,
    ):
        projects = [integrate(p, batch, evidence, dst) for p in selected]
        manifest = dict(
            kind="single_batch_integration",
            model=model,
            model_calls_during_merge=0,
            counts_toward_automatic_score=False,
            projects=projects,
        )
        dst.writestr("integration.json", json.dumps(manifest, indent=2))
        dst.writestr("trial.json", json.dumps(batch, indent=2))
        for f in (box.SUITE / "controls").glob("*LICENSE.txt"):
            dst.write(f, "licenses/" + f.name)
        notes = [
            "# RepoMind · 单批模型交付",
            "",
            f"模型：{model}。仅包含同一完整批次中两题都通过的项目；没有混入其他批次或外部补丁。",
            "每份合并补丁均验证正反两种应用顺序，并在原始版本离线重跑该项目的两组回归。不是上游完整测试套件。",
            "",
            "在对应版本的干净工作目录内，先 git apply --check <补丁绝对路径>。请分别应用，不针对最新分支。",
            "",
        ]
        notes.extend(f"- {p['project']} @ {p['revision']} → {p['patch']}" for p in projects)
        dst.writestr("README.md", "\n".join(notes).encode())
    args.out.parent.mkdir(parents=True, exist_ok=True)
    report.write(args.out, buf.getvalue())


if __name__ == "__main__":
    main()
