"""Register source positions at the model boundary, never store another copy of the text."""

from __future__ import annotations

from hashlib import sha256

from . import context_scope, evidence_map
from .snapshots import digest
from .store import EvidenceReceipt

STAGES = ("planning", "edit", "repair")


def planning(files, refs, pins=()):
    result = []
    for ref in refs:
        path = ref["path"]
        source = files[path]
        offset = sum(map(len, source.splitlines(keepends=True)[: ref["start"] - 1]))
        result.append(evidence_map.span(path, source, offset, ref["snippet"], path in pins))
    return result


def editing(files, refs, sources, pins=(), windows=()):
    from .grounded import segments

    parts = {w["path"]: w["parts"] for w in windows if "parts" in w}
    offsets = {w["path"]: w["offset"] for w in windows if "offset" in w}
    spans = []
    for path, text in sources.items():
        if path in offsets:
            spans.append(evidence_map.span(path, files[path], offsets[path], text, False))
            continue
        if path in parts:
            spans.extend(
                evidence_map.span(path, files[path], i, s, True)
                for i, s in segments(files[path], text, parts[path])
            )
            continue
        spans.append(
            evidence_map.span(
                path,
                files[path],
                context_scope.reserved_offset(files[path], path, refs, len(text))
                if path in pins
                else context_scope.window_offset(files[path], path, refs),
                text,
                path in pins,
            )
        )
    return spans


def capture(prepared, payload, stage):
    """Use the actual planner snippets / editor sources, not an inventory or guessed range."""
    preview = prepared.preview
    pins = preview.get("pinned_paths", ())
    planner = stage == "planning"
    return dict(
        revision=preview["revision"],
        scope=preview["digest"],
        stage=stage,
        retrieval=planning(prepared.files, payload["evidence"], pins) if planner else [],
        windows=[]
        if planner
        else editing(
            prepared.files,
            prepared.refs,
            payload["sources"],
            pins,
            (*preview.get("pinned_windows", ()), *preview.get("bridge_windows", ())),
        ),
    )


def replay(files, refs, sources):
    return dict(
        revision=digest(files),
        scope=None,
        stage="replay",
        retrieval=planning(files, refs),
        windows=editing(files, refs, sources),
    )


def checksum(task, row):
    # Tamper detection for accidental corruption, not a signature. Mutable approval
    # and discussion metadata never change what an attempt saw before verification.
    bound = bool(row.patch_sha256)
    return digest(
        [
            1,
            task.workspace,
            task.id,
            task.repo_id,
            task.requested_by,
            task.mode,
            task.model,
            task.prompt,
            row.frames,
            row.patch_sha256,
            task.plan if bound else None,
            task.refs if bound else None,
        ]
    )


def register(db, task, kind, frame):
    """In append's transaction: same lease, sequence and commit as the event."""
    row = db.get(EvidenceReceipt, task.id)
    if row is not None and (row.patch_sha256 or checksum(task, row) != row.seal):
        raise ValueError("inconsistent evidence record")
    if frame is not None:
        if row is None:
            row = EvidenceReceipt(task_id=task.id, frames=[])
            db.add(row)
        if task.mode == "demo" and kind == "plan" and frame["stage"] == "replay":
            # A demo interrupted by process loss may restart after its lease expires.
            row.frames = []
        elif not (
            task.mode == "remote"
            and kind == "model"
            and len(row.frames) < len(STAGES)
            and frame["stage"] == STAGES[len(row.frames)]
            and task.usage["calls"] == len(row.frames) + 1
        ):
            raise ValueError("inconsistent evidence sequence")
        row.frames = [*row.frames, {**frame, "seq": task.seq}]
    else:
        if row is None:
            return  # Pre-feature tasks have no evidence; never invent it.
        row.patch_sha256 = sha256(task.diff.encode()).hexdigest()
    row.seal = checksum(task, row)
