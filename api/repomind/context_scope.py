"""Deterministic disclosure preview for one immutable snapshot and one model route."""

from __future__ import annotations

from bisect import bisect_right
from copy import deepcopy
from dataclasses import dataclass

from . import (
    behavior_evidence,
    behavior_probe,
    challenges,
    contract_trials,
    contracts,
    execution_trials,
    impact,
    indexer,
    judged_trials,
    patch_critic,
    semantic_bridges,
    snapshots,
    wire,
)
from . import provider as templates
from .config import CONTEXT_VERSION, benchmark_route, sol_excerpt_route

MAX_PINNED_FILES = 2
MAX_CONTEXT_FILES = 6
MAX_CONTEXT_CHARACTERS = 26_000
MAX_FILE_CHARACTERS = 11_000
MAX_EVIDENCE_CHARACTERS = 1_100
MAX_PLANNING_CHARACTERS = wire.LIMIT

# Bump when selection, window placement or repair disclosure rules change.
_RULES_VERSION = CONTEXT_VERSION
_PLAN_FIELDS = ("inventory", "candidate_tests", "import_edges", "evidence")


@dataclass(frozen=True, slots=True)
class Prepared:
    files: dict[str, str]
    graph: dict
    refs: list[dict]
    preview: dict


def window_offset(value: str, path: str, refs: list[dict]) -> int:
    """Preserve the established 3,500-character lead-in for large source files."""
    if len(value) <= MAX_FILE_CHARACTERS:
        return 0
    anchor = next((r["start"] for r in refs if r["path"] == path), 1)
    pos = sum(map(len, value.splitlines(keepends=True)[: anchor - 1]))
    return max(0, pos - 3500)


def reserved_offset(value, path, refs, size):
    """Preserve standard windows, but center a wider single pin without a short tail."""
    left = window_offset(value, path, refs)
    if size <= MAX_FILE_CHARACTERS:
        return left
    return min(max(0, len(value) - size), max(0, left - (size - MAX_FILE_CHARACTERS) // 2))


def _reserved_windows(
    files: dict[str, str], pins: list[str], refs: list[dict], size=MAX_FILE_CHARACTERS
) -> list[dict]:
    """The editor uses these exact spans. Never duplicate them into planner input or storage."""
    windows = []
    for path in pins:
        source = files[path]
        left = reserved_offset(source, path, refs, size)
        text = source[left : left + size]
        starts = []
        offset = 0
        for line in source.splitlines(keepends=True):
            starts.append(offset)
            offset += len(line)
        windows.append(
            dict(
                path=path,
                start=bisect_right(starts, left),
                end=bisect_right(starts, left + len(text) - 1),
                text=text,
                truncated=len(text) != len(source),
            )
        )
    if (
        len(windows) > MAX_CONTEXT_FILES
        or sum(len(w["text"]) for w in windows) > MAX_CONTEXT_CHARACTERS
    ):
        raise ValueError("固定文件的上下文超出预算，请减少固定文件。")
    return windows


def plan_template(preview: dict) -> str:
    return templates.PLAN + (templates.PIN_GUIDANCE if preview.get("pinned_paths") else "")


def planning_payload(prompt: str, preview: dict) -> dict:
    """Allowlist the fields handed to the planner, never forward preview metadata."""
    payload = {"task": prompt, **deepcopy({key: preview[key] for key in _PLAN_FIELDS})}
    if pins := preview.get("pinned_paths"):
        payload["pinned_paths"] = list(pins)
    # Use the same character count and escaping as Remote.ask, not UTF-8 byte size.
    serialized = wire.encode(payload)
    if len(serialized) > MAX_PLANNING_CHARACTERS:
        raise ValueError("规划上下文超出预算，请减少文件或缩小需求范围。")
    return payload


def _digest(value: dict) -> str:
    try:
        return snapshots.digest(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("快照或上下文格式无效，请重新选择。") from None


def _allowed_files(
    files: dict[str, str], revision: str, excluded_paths: list[str]
) -> dict[str, str]:
    if (
        not isinstance(files, dict)
        or not files
        or any(
            not isinstance(p, str) or not p or not isinstance(source, str)
            for p, source in files.items()
        )
    ):
        raise ValueError("仓库快照格式无效。")
    if _digest(files) != revision:
        raise ValueError("仓库快照与版本不匹配，请重新选择。")
    if not isinstance(excluded_paths, list) or any(
        not isinstance(p, str) or p not in files for p in excluded_paths
    ):
        raise ValueError("排除列表无效，请精确选择快照内的文件。")
    excluded = set(excluded_paths)
    if len(excluded) != len(excluded_paths):
        raise ValueError("排除列表不能包含重复文件。")
    if len(excluded) == len(files):
        raise ValueError("至少保留一个允许使用的文件。")
    return {path: files[path] for path in sorted(files) if path not in excluded}


def prepare(
    *,
    files: dict[str, str],
    revision: str,
    repo_id: str,
    workspace: str,
    actor: str,
    prompt: str,
    provider: str,
    model: str,
    route_id: str,
    excluded_paths: list[str],
    pinned_paths: list[str] | None = None,
) -> Prepared:
    """Validate the entire snapshot, then derive every retrieval signal from the subset."""
    fields = (revision, repo_id, workspace, actor, prompt, provider, model, route_id)
    if any(not isinstance(value, str) or not value.strip() for value in fields):
        raise ValueError("上下文身份、需求或模型信息无效。")
    if any("://" in label or indexer.is_sensitive(label) for label in (provider, model)):
        raise ValueError("模型标识不能包含服务地址或敏感信息。")

    allowed = _allowed_files(files, revision, excluded_paths)
    pins = [] if pinned_paths is None else pinned_paths
    if (
        not isinstance(pins, list)
        or len(pins) > MAX_PINNED_FILES
        or any(not isinstance(path, str) or path not in allowed for path in pins)
        or len(set(pins)) != len(pins)
    ):
        raise ValueError("最多固定两个不同的文件，须精确选择未排除的文件。")
    pins = sorted(pins)
    graph = indexer.build_index(allowed)
    refs = (
        indexer.pinned_evidence(allowed, graph, prompt, pins)
        if pins
        else indexer.search(allowed, graph, prompt)
    )
    recovery = (
        provider == "openai"
        and model == "gpt-6.2-sol"
        and route_id == benchmark_route(model, recovery=True)
    )
    critic = (
        provider == "openai"
        and model == "gpt-6.2-sol"
        and route_id == benchmark_route(model, critic=True)
    )
    policy = critic or (
        provider == "openai"
        and model == "gpt-6.2-sol"
        and route_id
        == benchmark_route(
            model,
            grounded=True,
            screen=True,
            execute=True,
            challenge=True,
            contract=True,
            judge=True,
            policy=True,
        )
    )
    judge = policy or (
        provider == "openai"
        and model == "gpt-6.2-sol"
        and route_id
        == benchmark_route(
            model,
            grounded=True,
            screen=True,
            execute=True,
            challenge=True,
            contract=True,
            judge=True,
        )
    )
    contract = judge or (
        provider == "openai"
        and model == "gpt-6.2-sol"
        and route_id
        == benchmark_route(
            model, grounded=True, screen=True, execute=True, challenge=True, contract=True
        )
    )
    challenge = (
        provider == "openai"
        and model == "gpt-6.2-sol"
        and route_id
        == benchmark_route(model, grounded=True, screen=True, execute=True, challenge=True)
    )
    execute = (
        provider == "openai"
        and model == "gpt-6.2-sol"
        and route_id == benchmark_route(model, grounded=True, screen=True, execute=True)
    )
    screen = (
        provider == "openai"
        and model == "gpt-6.2-sol"
        and route_id
        in (benchmark_route(model, grounded=True, screen=True), sol_excerpt_route(screen=True))
    )
    semantic = (
        provider == "openai"
        and model == "gpt-6.2-sol"
        and route_id
        in (benchmark_route(model, grounded=True, semantic=True), sol_excerpt_route(semantic=True))
    )
    grounded = judge or (
        provider == "openai"
        and model == "gpt-6.2-sol"
        and route_id
        in (
            benchmark_route(model, grounded=True),
            benchmark_route(model, grounded=True, legacy=True),
            benchmark_route(model, grounded=True, refine=True),
            benchmark_route(model, grounded=True, semantic=True),
            benchmark_route(model, grounded=True, screen=True),
            benchmark_route(model, grounded=True, screen=True, execute=True),
            benchmark_route(model, grounded=True, screen=True, execute=True, challenge=True),
            benchmark_route(
                model, grounded=True, screen=True, execute=True, challenge=True, contract=True
            ),
        )
    )
    team = (
        provider == "openai"
        and model == "gpt-6.2-sol"
        and route_id
        in (
            sol_excerpt_route(),
            sol_excerpt_route(legacy=True),
            sol_excerpt_route(semantic=True),
            sol_excerpt_route(screen=True),
        )
    )
    if len(pins) == 1 and (recovery or grounded or team):
        from .source_locator import refocus

        refs = refocus(allowed, graph, refs, pins[0], prompt)
    hints = impact.planning_hints(graph, refs)
    preview = {
        "revision": revision,
        "model": model,
        "provider": provider,
        "file_count": len(files),
        "excluded_paths": sorted(excluded_paths),
        **hints,
        "evidence": [{**ref, "snippet": ref["snippet"][:MAX_EVIDENCE_CHARACTERS]} for ref in refs],
        "limits": {
            "files": MAX_CONTEXT_FILES,
            "characters": MAX_CONTEXT_CHARACTERS,
            "per_file": MAX_FILE_CHARACTERS,
        },
    }
    if pins:
        preview["pinned_paths"] = pins
        size = MAX_FILE_CHARACTERS
        if (
            len(pins) == 1
            and provider == "openai"
            and (route_id == benchmark_route(model) or recovery or grounded)
            and len(allowed[pins[0]]) > size
        ):
            size = MAX_CONTEXT_CHARACTERS
            preview["limits"]["single_pin"] = size
        # Keep room for a directly related dependency selected by the planner.
        # The advertised single-pin maximum remains unchanged, and spans are
        # captured from these exact immutable windows in the approval digest.
        if (
            semantic
            and len(pins) == 1
            and size > MAX_FILE_CHARACTERS
            and any(
                pins[0] in pair and all(p in allowed and not impact.is_test_file(p) for p in pair)
                for pair in hints["import_edges"]
            )
        ):
            size = MAX_CONTEXT_CHARACTERS - 6000
        bridges = []
        if contract and len(pins) == 1:
            bridges = semantic_bridges.choose(
                allowed, graph, refs, prompt, pins, hints["inventory"]
            )
            if bridges:
                size = min(
                    size,
                    MAX_CONTEXT_CHARACTERS
                    - min(5400, sum(min(3600, len(allowed[p])) for p in bridges)),
                )
        preview["pinned_windows"] = _reserved_windows(allowed, pins, refs, size)
        if (grounded or team) and len(pins) == 1:
            from .grounded import split_window

            win = preview["pinned_windows"][0]
            source = allowed[pins[0]]
            if semantic:
                from .semantic_windows import focus

                focus(win, source, graph, refs, prompt, size)
            else:
                split_window(win, source, graph, refs, prompt, size)
            if team and "parts" in win:
                win["line_ranges"] = [
                    [1 + source.count("\n", 0, a), 1 + source.count("\n", 0, b - 1)]
                    for a, b in win["parts"]
                ]
        if bridges:
            primary = preview["pinned_windows"][0]["text"]
            preview["bridge_windows"] = []
            remaining = MAX_CONTEXT_CHARACTERS - len(primary)
            for i, path in enumerate(bridges):
                limit = min(4000, remaining // (len(bridges) - i))
                if limit < 450:
                    break
                source = allowed[path]
                piece = semantic_bridges.focus(source, prompt, primary, limit)
                start = source.find(piece)
                if not piece or start < 0 or len(piece) > limit:
                    continue
                remaining -= len(piece)
                preview["bridge_windows"].append(dict(path=path, text=piece, offset=start))
                # Expose an exact, line-aligned excerpt to the independent author too.
                origin = source.rfind("\n", 0, start) + 1
                if start - origin < 300 and not any(
                    r["path"] == path and piece[:100] in r["snippet"] for r in preview["evidence"]
                ):
                    snippet = source[origin : origin + MAX_EVIDENCE_CHARACTERS]
                    line = source.count("\n", 0, origin) + 1
                    preview["evidence"].append(
                        dict(path=path, start=line, end=line + snippet.count("\n"), snippet=snippet)
                    )
    if judge:
        # Budget on the exact escaped wire representation. Never truncate an observed pair.
        payload = planning_payload(prompt, preview)
        room = MAX_PLANNING_CHARACTERS - len(wire.encode(payload))
        for entry in behavior_evidence.extract(allowed, prompt, pins, hints["inventory"]):
            cost = len(wire.encode(entry)) + int(bool(preview["evidence"]))
            if cost <= room:
                preview["evidence"].append(entry)
                room -= cost
    planning_payload(prompt, preview)
    profile = execution_trials.policy_profile(critic) if policy else None
    preview["digest"] = _digest(
        {
            "rules_version": _RULES_VERSION,
            **({"critic_template": templates.BOUNDARY + patch_critic.PROMPT} if critic else {}),
            "plan_template": templates.BOUNDARY + profile.PLAN
            if policy
            else templates.BOUNDARY + judged_trials.PLAN
            if judge
            else templates.BOUNDARY + contract_trials.PLAN
            if contract
            else templates.BOUNDARY + challenges.PLAN
            if challenge
            else templates.BOUNDARY + execution_trials.PLAN
            if execute
            else templates.BOUNDARY + behavior_probe.PLAN
            if screen
            else templates.BOUNDARY + contracts.PLAN
            if semantic
            else plan_template(preview),
            "edit_template": templates.BOUNDARY + profile.EDIT
            if policy
            else templates.BOUNDARY + judged_trials.EDIT
            if judge
            else templates.BOUNDARY + contract_trials.EDIT
            if contract
            else templates.BOUNDARY + challenges.EDIT
            if challenge
            else templates.BOUNDARY + execution_trials.EDIT
            if execute
            else templates.BOUNDARY + behavior_probe.EDIT
            if screen
            else templates.EDIT + contracts.EDIT
            if semantic
            else templates.EDIT,
            "workspace": workspace,
            "actor": actor,
            "repo_id": repo_id,
            "route_id": route_id,
            "prompt": prompt,
            "preview": preview,
        }
    )
    return Prepared(files=allowed, graph=graph, refs=refs, preview=preview)
