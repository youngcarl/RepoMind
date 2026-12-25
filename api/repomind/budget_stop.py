"""Minimal, local-only facts for an editor message rejected before registration."""

from __future__ import annotations

from dataclasses import dataclass

from . import wire
from .snapshots import digest

MESSAGE = "上下文超出预算，请缩小任务范围"


@dataclass(frozen=True)
class Stop:
    stage: str
    characters: int
    limit: int
    source_json: int
    repair_extra: int

    def checksum(self, task_id):
        # Detect accidentally transposed rows or changed numeric metadata. Not a signature.
        return digest(
            [
                "budget-stop-v1",
                task_id,
                self.stage,
                self.characters,
                self.limit,
                self.source_json,
                self.repair_extra,
            ]
        )

    def matches(self, task):
        if (
            task.mode != "remote"
            or task.status != "failed"
            or task.error != MESSAGE
            or task.diff
            or not isinstance(task.usage, dict)
            or self.stage not in ("edit", "repair")
        ):
            return False
        calls = task.usage.get("calls")
        if any(
            type(n) is not int
            for n in (calls, self.characters, self.limit, self.source_json, self.repair_extra)
        ):
            return False
        base = self.characters - self.repair_extra
        if not (
            self.limit == wire.LIMIT
            and self.limit < self.characters <= 1_048_576
            and 2 <= self.source_json < base
        ):
            return False
        # Stage comes from the attempted graph node. Prior calls only check consistency.
        if self.stage == "edit":
            return calls == 1 and self.repair_extra == 0
        return calls == 2 and self.repair_extra > 0 and base <= self.limit


def capture(stage, payload, characters):
    if stage not in ("edit", "repair"):
        return None
    sources = payload["sources"]
    extra = 0
    if stage == "repair":
        initial = wire.edit_payload(payload["task"], payload["plan"], sources)
        extra = characters - len(wire.encode(initial))
    return Stop(stage, characters, wire.LIMIT, len(wire.encode(sources)), extra)


def enrich(task, record, result):
    """Do not infer a stop from the error string, event order or quota alone."""
    if result["code"] != "context_budget" or record is None or record.task_id != task.id:
        return result
    stop = Stop(
        record.stage, record.characters, record.limit, record.source_json, record.repair_extra
    )
    if not stop.matches(task) or record.seal != stop.checksum(task.id):
        return result
    stage = "首次编辑" if stop.stage == "edit" else "修正"
    return dict(
        result,
        stage=stop.stage,
        title=f"{stage}请求在发送前超限",
        action="请新建任务，调整外发范围后重新预览并试算编辑预算。原样重试会沿用原范围，仍可能超限。",
        budget=dict(
            characters=stop.characters,
            limit=stop.limit,
            over_by=stop.characters - stop.limit,
            source_json=stop.source_json,
            repair_extra=stop.repair_extra,
        ),
    )
