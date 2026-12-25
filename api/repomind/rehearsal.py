"""Counterfactual editor budgets over one approved *preview*, never a planner override."""

from __future__ import annotations

from collections import defaultdict
from functools import cache
from itertools import permutations
from typing import Literal

from pydantic import BaseModel

from . import context_coverage as lookup
from . import context_scope as scope
from . import evidence, flow, wire
from .evidence_map import LineCoverage, span


class WindowRow(BaseModel):
    path: str
    pinned: bool
    source: int
    chosen: int
    start: int
    end: int
    state: Literal["whole", "window", "trimmed", "budget", "slots"]


class RehearsalTarget(BaseModel):
    mention: str
    path: str
    planning: lookup.Coverage
    editing: lookup.Coverage


class RehearsalPlan(BaseModel):
    characters: int
    payload: wire.PayloadBudget
    rows: list[WindowRow]
    targets: list[RehearsalTarget]


class RehearsalReport(BaseModel):
    digest: str
    permutations: int
    omitted: int
    unresolved: int
    baseline: RehearsalPlan
    alternative: RehearsalPlan | None


def report(prepared: scope.Prepared, prompt: str) -> RehearsalReport:
    """Test at most 6! orders. Never add files, change pinned windows or call a provider."""
    preview = prepared.preview
    files = prepared.files
    windows = preview.get("pinned_windows", [])
    pins = [w["path"] for w in windows]
    paths = list(dict.fromkeys(r["path"] for r in prepared.refs if r["path"] not in pins))[
        : scope.MAX_CONTEXT_FILES
    ]
    refs = lookup.mentions(prompt)
    inventory, _ = lookup.locations(prepared.graph)
    targets = []
    unresolved = 0
    for item, matches in lookup.resolved(inventory, refs):
        if item["state"] != "unique":
            unresolved += 1
            continue
        path, _, ranges = matches[0]
        targets.append((item["mention"], path, ranges))
    planner = defaultdict(list)
    for ref in evidence.planning(files, preview["evidence"], pins):
        planner[ref["path"]].append(ref)

    # The lead-in anchor is independent of the order. Pre-slice once, then pass
    # those exact windows to the same budget/slot allocator as a real task.
    offsets = {p: scope.window_offset(files[p], p, prepared.refs) for p in paths}
    for window in windows:
        p = window["path"]
        offsets[p] = scope.reserved_offset(files[p], p, prepared.refs, len(window["text"]))
    choices = {p: files[p][offsets[p] : offsets[p] + scope.MAX_FILE_CHARACTERS] for p in paths}

    split = defaultdict(list)
    for window in windows:
        if "parts" in window:
            path = window["path"]
            split[path] = evidence.editing(
                files, prepared.refs, {path: window["text"]}, pins, windows
            )

    @cache
    def interval(path, size):
        if not size:
            return None
        if path in split:
            return {"start": split[path][0]["start"], "end": split[path][-1]["end"]}
        start = offsets[path]
        return span(path, files[path], start, files[path][start : start + size], path in pins)

    @cache
    def assessment(i, size):
        mention, path, ranges = targets[i]
        section = interval(path, size)
        a, b = LineCoverage(
            files[path], planner[path], split.get(path, [section] if section else [])
        ).measure(ranges)
        return RehearsalTarget(mention=mention, path=path, planning=a, editing=b)

    def row(path, sizes):
        size = sizes.get(path, 0)
        section = interval(path, size)
        if path not in sizes:
            state = "slots" if len(sizes) >= scope.MAX_CONTEXT_FILES else "budget"
        elif size == len(files[path]):
            state = "whole"
        elif path not in pins and size < len(choices[path]):
            state = "trimmed"
        else:
            state = "window"
        return WindowRow(
            path=path,
            pinned=path in pins,
            source=len(files[path]),
            chosen=size,
            start=section["start"] if section else 0,
            end=section["end"] if section else 0,
            state=state,
        )

    def plan(order, sizes, grades, payload):
        return RehearsalPlan(
            characters=sum(sizes.values()),
            payload=payload,
            rows=[row(p, sizes) for p in [*pins, *order]],
            targets=grades,
        )

    sizer = wire.Sizer(prompt)
    best = None
    alternative = None
    for count, order in enumerate(permutations(paths), 1):
        selected = flow._context(choices, order, [], windows)
        sizes = {p: len(text) for p, text in selected.items()}
        grades = [assessment(i, sizes.get(p, 0)) for i, (_, p, _) in enumerate(targets)]
        payload = sizer.measure(selected)
        score = (
            payload.priority,
            sum(t.editing == "full" for t in grades),
            sum(t.editing == "partial" for t in grades),
            sum(sizes.get(p) == len(choices[p]) for p in order),
        )
        if best is None:
            best = score
            baseline = plan(order, sizes, grades, payload)
        elif score > best:
            best = score
            alternative = plan(order, sizes, grades, payload)
    return RehearsalReport(
        digest=preview["digest"],
        permutations=count,
        omitted=max(0, len(refs) - lookup.MAX_MENTIONS),
        unresolved=unresolved,
        baseline=baseline,
        alternative=alternative,
    )
