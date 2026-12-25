"""Offline .66 ten-probe calibration. Verify Critic traces but never pool their four tests."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import oss100_calibration_report_v11 as v11  # noqa: E402
from scripts import oss100_compare_v12 as paired  # noqa: E402

VERSION = "1.1.66"
RUNS = {"old": ".65 正式", "pre": ".66 预校准", "post": ".66 正式"}
# Canonical JSON pin of .65 Calibration, including the twenty historical patches.
OLD_PIN = "11a4cc6e28ec3fe0f1829f63f59073f70da64da6aff1746a7899666b8c03b4a9"
require, pin = paired.require, v11.pin


def validate(old, pre, post, scores):
    require(pin(old) == OLD_PIN, "changed .65 historical replay")
    controls = [(r["id"], r["control_sha"]) for r in old["results"]]
    require(pin(controls) == v11.v10.CONTROLS, "different controls")
    v11.validate_policy(old, controls, pre=False)
    v11.validate_runs(old, pre, post, scores, controls, verifier=paired)


def transitions(rows):
    """Matched old vs new formal detections, never using pre-calibration as a fallback."""
    counts = {"retained": [], "gained": [], "lost": [], "neither": []}
    for row in rows:
        if not row["patch_sha256"]:
            continue
        a, b = (bool(row["trials"][k]["hits"]) for k in ("old", "post"))
        name = ("retained" if b else "lost") if a else ("gained" if b else "neither")
        counts[name].append(row["id"])
    require(sum(map(len, counts.values())) == 20, "incomplete detection pairs")
    return counts


def build(old, pre, post, scores):
    validate(old, pre, post, scores)
    data = v11.assemble(old, pre, post, version=VERSION)
    data.update(
        profile=paired.PROFILE, scope="pre_edit_ten_only", transitions=transitions(data["results"])
    )
    return data


def render(data):
    changes = data["transitions"]
    note = (
        f"对比两版正式结果：两版均命中 {len(changes['retained'])} 份，新增命中 {len(changes['gained'])} 份，"
        f"不再命中 {len(changes['lost'])} 份，两版均未命中 {len(changes['neither'])} 份。"
        "本页只统计生成补丁前的十项检查。正式首轮的 Patch Critic 记录已交叉核验，"
        "但针对具体补丁生成的四项检查及独立的 30 份补丁复测均不计入此处。"
    )
    return v11.render(data, runs=RUNS, note=note)


def publish(old, pre, post, out):
    return v11.publish_report(old, pre, post, out, version=VERSION, builder=build, renderer=render)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old", type=Path, help=".65 Calibration JSON")
    parser.add_argument("pre", type=Path, help=".66 PreCalibration JSON")
    parser.add_argument("post", type=Path, help=".66 Calibration next to .66 Sol100 JSON")
    parser.add_argument("--out", required=True, type=Path, help="output prefix")
    try:
        data = publish(**vars(parser.parse_args()))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    for phase, trial in data["trials"].items():
        print(phase, trial["summary"])
