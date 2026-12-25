"""Trace explicit task references to verified inputs and actual baseline edits."""

from collections import defaultdict
from typing import Literal

from pydantic import BaseModel

from . import context_coverage as lookup
from . import indexer
from .evidence_map import LineCoverage


class Stage(BaseModel):
    stage: Literal["planning", "edit", "repair"]
    seq: int


class ReferenceCandidate(BaseModel):
    path: str
    symbol: str | None
    start: int
    end: int
    pinned: bool
    coverage: list[lookup.Coverage]
    hunks: list[int]


class ReferenceItem(BaseModel):
    mention: str
    kind: Literal["path", "symbol"]
    state: Literal["missing", "unique", "ambiguous"]
    total: int
    candidates: list[ReferenceCandidate]


class TaskReferences(BaseModel):
    task_id: str
    mode: Literal["demo", "remote", "external"]
    revision: str
    patch_sha256: str
    status: Literal["recorded", "replay", "unavailable"]
    reason: str | None
    stages: list[Stage]
    omitted: int
    items: list[ReferenceItem]


def project(common, prompt, prepared, frames, touches):
    """Only called after full receipt verification. Never query the repository graph."""
    demo = common["mode"] == "demo"
    if demo:
        (frame,) = frames
        # One local plan event carries both retrieval and source windows.
        groups = [
            ("planning", frame["seq"], frame["retrieval"]),
            ("edit", frame["seq"], frame["windows"]),
        ]
    else:
        groups = [
            (f["stage"], f["seq"], f["retrieval"] if f["stage"] == "planning" else f["windows"])
            for f in frames
        ]
    refs = lookup.mentions(prompt)
    report = TaskReferences(
        **common,
        status="replay" if demo else "recorded",
        reason=None,
        stages=[Stage(stage=name, seq=seq) for name, seq, _ in groups],
        omitted=max(0, len(refs) - lookup.MAX_MENTIONS),
        items=[],
    )
    if not refs:
        return report
    if demo:
        from .sample import SAMPLE_FILES

        files = SAMPLE_FILES
        graph = indexer.build_index(files)
        pins = ()
    else:
        files = prepared.files
        graph = prepared.graph
        pins = prepared.preview.get("pinned_paths", ())
    inventory, _ = lookup.locations(graph)
    stages = []
    for _, _, spans in groups:
        by_path = defaultdict(list)
        for span in spans:
            by_path[span["path"]].append(span)
        stages.append(by_path)

    coverage = {}
    for item, matches in lookup.resolved(inventory, refs):
        candidates = []
        for path, symbol, ranges in matches:
            if path not in coverage:
                coverage[path] = LineCoverage(files[path], *(stage[path] for stage in stages))
            candidates.append(
                ReferenceCandidate(
                    path=path,
                    symbol=symbol,
                    start=ranges[0][0] if ranges else 0,
                    end=ranges[-1][1] if ranges else 0,
                    pinned=path in pins,
                    coverage=list(coverage[path].measure(ranges)),
                    hunks=touches.matches(path, symbol, ranges),
                )
            )
        report.items.append(ReferenceItem(**item, candidates=candidates))
    return report
