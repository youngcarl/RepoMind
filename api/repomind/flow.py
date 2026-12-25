"""Per-task graph: local retrieval → bounded planning → edit → verification → [repair once]."""

from __future__ import annotations

from collections.abc import Callable
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context

from . import (
    behavior_probe,
    benchmark_profile,
    budget_stop,
    challenges,
    context_scope,
    contract_trials,
    disclosure,
    evidence,
    execution_trials,
    grounded,
    impact,
    indexer,
    judged_trials,
    patch_critic,
    policy_trials,
    provider_reply,
    sandbox,
    screening,
    wire,
)
from .config import Config
from .provider import (
    BOUNDARY,
    EDIT,
    BudgetExceeded,
    Candidates,
    Proposal,
    ProviderError,
    Remote,
    Selection,
)
from .sample import (
    LIVE_PROMPT,
    SAMPLE_EDITS,
    SAMPLE_FILES,
    SAMPLE_PLAN,
    SAMPLE_PROMPT,
    SAMPLE_SUMMARY,
)


class State(TypedDict, total=False):
    refs: list[dict]
    context: dict[str, str]
    plan: list[str]
    summary: str
    edits: list[dict]
    diff: str
    checks: list[dict]
    attempts: int
    diagnostic: str
    risk: list[str]


class FlowError(Exception):
    """Sanitized user-facing error."""


def _context(files, paths, refs, windows=()):
    """Supply whole small files or a relevant window. Do not silently send the whole archive."""
    result = {window["path"]: window["text"] for window in windows}
    if len(paths) > context_scope.MAX_CONTEXT_FILES:
        raise FlowError("规划引用了未提供的文件路径")
    remaining = context_scope.MAX_CONTEXT_CHARACTERS - sum(map(len, result.values()))
    for path in dict.fromkeys(paths):
        if path in result:
            continue
        if path not in files:
            raise FlowError("规划引用了当前快照之外的文件")
        value = files[path]
        if len(value) > context_scope.MAX_FILE_CHARACTERS:
            left = context_scope.window_offset(value, path, refs)
            value = value[left : left + context_scope.MAX_FILE_CHARACTERS]
        if len(result) >= context_scope.MAX_CONTEXT_FILES or remaining < 250:
            break
        result[path] = value[:remaining]
        remaining -= len(result[path])
    return result


def verify_public_sample(original, visible, updated, enabled):
    """Keep disclosure exclusions out of model payloads, not out of the test baseline."""
    if (
        not enabled
        or original != SAMPLE_FILES
        or set(visible) != set(updated)
        or any(k not in original or original[k] != v for k, v in visible.items())
    ):
        raise FlowError("合成验收基线与授权快照不一致")
    complete = {**original, **updated}
    checks = sandbox.verify(original, complete, run_tests=True)
    if not any(c["status"] == "failed" for c in checks) and checks[-1]["status"] != "passed":
        raise FlowError("合成验收缺少容器测试结果")
    return checks


# In-process verifier results only: never forward test code, stdout, prompts or
# exception text from the independent checker to the model.
_RECHECK = {
    "independent": "The proposed change failed an independent behavioral check. Trace the actual input through all branches, especially boundaries and non-default modes. Correct the algorithm against the ORIGINAL sources. Do not change tests.",
    "upstream": "Existing project regression tests failed. Preserve all previous behaviors outside the request. Return a minimal replacement against the ORIGINAL sources; leave tests untouched.",
    "scope": "Change only the one existing implementation file responsible for this behavior. Do not edit tests or other files.",
}


_TRUNCATION_DIAGNOSTIC = (
    "The first edit exceeded the output limit and was discarded. Return one complete, "
    "compact JSON proposal against the ORIGINAL sources. Use short unique anchors and "
    "a brief summary. Do not continue a partial response."
)


def _check_candidate(callback, patch):
    result = callback(patch)
    if result is None:
        return ""
    if not isinstance(result, str) or result not in _RECHECK:
        raise FlowError("未获得可信的项目检查结果")
    return _RECHECK[result]


def investigate(
    config: Config, task, repo, emit: Callable, transport=None, *, candidate_check=None
) -> State:
    remote = task.mode == "remote"
    if candidate_check is not None and (
        not remote or not config.oss_benchmark or config.public_sample or repo.sample
    ):
        raise FlowError("独立项目检查仅适用于指定的远程任务")
    if not remote and (
        not repo.sample or repo.files != SAMPLE_FILES or task.prompt != SAMPLE_PROMPT
    ):
        raise FlowError("回放模式仅支持内置样例及其原始需求")
    if (
        remote
        and config.public_sample
        and (repo.files != SAMPLE_FILES or task.prompt != LIVE_PROMPT)
    ):
        raise FlowError("公开验收仅允许内置合成代码")
    if remote and (
        not config.remote or config.model != task.model or task.route_id != config.route_id
    ):
        raise FlowError("模型配置已变更，请重新创建任务")
    trial = execution_trials.current() if remote and config.sol_execute else None
    if remote and config.sol_execute and trial is None:
        raise FlowError("行为测试需要隔离执行器")
    if (
        remote
        and config.sol_execute
        and (
            config.sol_challenge != isinstance(trial, challenges.Session)
            or config.sol_contract != isinstance(trial, contract_trials.Session)
            or config.sol_judge != isinstance(trial, judged_trials.Session)
            or config.sol_policy != isinstance(trial, policy_trials.Session)
            or (
                config.sol_policy
                and type(trial) is not execution_trials.policy_profile(config.sol_critic).Session
            )
        )
    ):
        raise FlowError("独立测试需要隔离验证器")
    prepared = None
    if remote:
        try:
            receipt = getattr(task, "scope", None)
            prepared = disclosure.verified(task, repo, receipt, task.route_id)
            if receipt.provider != config.provider:
                raise ValueError(disclosure.CHANGED)
        except ValueError:
            raise FlowError(disclosure.CHANGED) from None
    files = prepared.files if prepared else repo.files
    repo_graph = prepared.graph if prepared else repo.graph

    pending = None

    def usage(data):
        if data["calls"] > last_call[0]:
            last_call[0] = data["calls"]
            emit("model", f"发起第 {data['calls']} 次远程请求", usage=data, evidence=pending)
        else:
            complete = data["reported_calls"] > last_reported[0]
            last_reported[0] = data["reported_calls"]
            emit(
                "usage",
                "记录模型返回的用量" if complete else "模型未返回完整用量，本次 Token 未计入汇总",
                usage=data,
            )

    last_call = [0]
    last_reported = [0]
    client = Remote(config, usage, transport)

    if remote and config.sol_critic:
        # The reviewer receives a single bounded patch payload. Its independent
        # allowance and receipts are managed by the trial, not by worker usage.
        trial.attach(
            lambda payload: Remote(config, lambda _: None, transport).ask(
                BOUNDARY + patch_critic.PROMPT, payload, patch_critic.Critique
            )
        )
    tester = client.independent() if remote and config.sol_challenge else None
    truncated_edit = object()

    def ask(template, payload, schema, **options):
        try:
            agent = tester if tester is not None and schema is Selection else client
            return agent.ask(template, payload, schema, **options)
        except BudgetExceeded as exc:
            exc.stop = budget_stop.capture(pending["stage"], payload, exc.characters)
            raise
        except ProviderError as exc:
            if (
                (config.official_sol or (config.oss_benchmark and config.model == "gpt-5.4"))
                and pending["stage"] == "edit"
                and str(exc) == provider_reply.TRUNCATED
                and client.usage["calls"] == client.usage["reported_calls"] == 2
            ):
                return truncated_edit
            if str(exc) in provider_reply.CODES:
                label = provider_reply.LABEL[pending["stage"]]
                raise ProviderError(f"{label}阶段：{exc}") from None
            raise

    def retrieve(_state):
        refs = prepared.refs if prepared else indexer.search(files, repo_graph, task.prompt)
        emit("retrieval", f"定位到 {len(refs)} 段代码上下文", [r["path"] for r in refs], refs=refs)
        return {"refs": refs}

    def plan(state):
        nonlocal pending
        if prepared:
            inventory = prepared.preview["inventory"]
            payload = context_scope.planning_payload(task.prompt, prepared.preview)
            pending = evidence.capture(prepared, payload, "planning")
            selection = ask(context_scope.plan_template(prepared.preview), payload, Selection)
            if tester is not None:
                # No test-authored text, paths or calibration outcomes enter the patcher.
                refs = dict.fromkeys(r["path"] for r in state["refs"] if r["path"] in inventory)
                paths = list(refs)[: context_scope.MAX_CONTEXT_FILES]
                if config.sol_contract:
                    bridges = [w["path"] for w in prepared.preview.get("bridge_windows", [])]
                    steps = contract_trials.describe(task.prompt, bridges)
                    if config.sol_judge:
                        trial.calibrate(
                            selection, task.prompt, bridges=bridges, evidence=payload["evidence"]
                        )
                    else:
                        trial.calibrate(selection, task.prompt, bridges=bridges)
                else:
                    steps = list(challenges.STEPS)
                    trial.calibrate(selection, task.prompt)
            else:
                paths, steps = selection.paths, selection.plan
            # Check every proposed path, even a tail displaced by the reserved windows.
            if not set(paths).issubset(inventory):
                raise FlowError("规划引用了未提供的文件路径")
            if any(not s or len(s) > wire.STEP_LENGTH for s in steps):
                raise FlowError("规划步骤长度异常")
        else:
            paths, steps = [e["path"] for e in SAMPLE_EDITS], SAMPLE_PLAN
        windows = prepared.preview.get("pinned_windows", ()) if prepared else ()
        if prepared and config.sol_contract:
            windows = (*windows, *prepared.preview.get("bridge_windows", ()))
        context = _context(files, paths, state["refs"], windows)
        if remote and config.sol_screen and tester is None:
            steps = behavior_probe.verify(selection, context)
            if trial is not None:
                steps.append(trial.calibrate(selection))
            if len(steps) > wire.PLAN_STEPS or any(len(s) > wire.STEP_LENGTH for s in steps):
                raise FlowError("行为核查超出计划长度")
        emit(
            "plan",
            f"生成 {len(steps)} 步计划，选取 {len(context)} 个文件",
            context.keys(),
            plan=steps,
            evidence=None if prepared else evidence.replay(files, state["refs"], context),
        )
        return {"plan": steps, "context": context}

    def propose(state):
        nonlocal pending
        attempts = state.get("attempts", 0) + 1
        risk = []
        note = ""
        if remote:
            payload = wire.edit_payload(
                task.prompt,
                state["plan"],
                state["context"],
                diagnostic=state["diagnostic"] if attempts > 1 else None,
                edits=state.get("edits", ()),
            )
            if attempts > 1 and tester is not None:
                reason = next(
                    (k for k, v in _RECHECK.items() if v == state["diagnostic"]), "invalid"
                )
                payload["diagnostic"] = (trial.repair(reason) + " " + state["diagnostic"])[
                    : wire.DIAGNOSTIC_LENGTH
                ]
            if attempts > 1 and config.guided_repair:
                from .repair_context import enrich

                payload = enrich(payload, state.get("edits", ()))
            if attempts > 1:
                emit("repair", "根据校验结果修正补丁，仅重试一次")
            pending = evidence.capture(prepared, payload, "edit" if attempts == 1 else "repair")
            proposal = ask(EDIT, payload, Proposal)
            if proposal is truncated_edit:
                # Consume the sole repair slot. No partial proposal enters graph state.
                attempts = 2
                emit("repair", "首次编辑被截断，按原始源码重新生成完整补丁")
                payload = wire.edit_payload(
                    task.prompt,
                    state["plan"],
                    state["context"],
                    diagnostic=_TRUNCATION_DIAGNOSTIC,
                )
                pending = evidence.capture(prepared, payload, "repair")
                proposal = ask(EDIT, payload, Proposal, truncated_repair=True)
            if isinstance(proposal, Candidates):
                proposal, meta = screening.select(
                    proposal,
                    files,
                    state["context"],
                    prior=state.get("diff", ""),
                    single=config.oss_benchmark,
                    trial=trial,
                )
                risk = meta.get("signals", [])
                note = (" · 已完成候选评估" if trial is not None else " · 已做静态筛选") + (
                    "，风险提示：" + ", ".join(risk) if risk else ""
                )
            edits = [e.model_dump() for e in proposal.edits]
            summary = proposal.summary
        else:
            edits, summary = SAMPLE_EDITS, SAMPLE_SUMMARY
        if any(e["path"] not in state["context"] for e in edits):
            raise FlowError("拟议修改超出计划选定的文件范围")
        emit("proposal", f"生成 {len(edits)} 项精确替换" + note, [e["path"] for e in edits])
        return {"summary": summary, "edits": edits, "attempts": attempts, "risk": risk}

    def verify(state):
        diagnostic = ""
        try:
            if config.sol_grounded or config.sol_excerpts:
                diagnostic = grounded.anchor_problem(files, state["context"], state["edits"])
                if diagnostic:
                    raise ValueError(diagnostic.split(":", 1)[0])
            if any(e["before"] not in state["context"][e["path"]] for e in state["edits"]):
                raise ValueError("替换锚点不在提供的源代码片段内，请逐字复制原始内容。")
            updated, diff = sandbox.validate_edits(files, state["edits"])
        except ValueError as exc:
            # Source suggestions are advisory for this call only. Persist a reason code,
            # not a copy of the rejected edit or of a potentially sensitive snippet.
            public_detail = str(exc)[:300]
            diagnostic = diagnostic or public_detail
            if config.oss_benchmark and not config.sol_grounded:
                diagnostic = (
                    benchmark_profile.anchor_hint(files, state["context"], state["edits"])
                    or diagnostic
                )
            diff = ""
            checks = [
                dict(
                    name="补丁校验",
                    status="failed",
                    detail=public_detail
                    if (config.sol_grounded or config.sol_excerpts)
                    else diagnostic,
                )
            ]
        else:
            scope = impact.for_patch(repo_graph, diff)
            emit(
                "impact",
                f"基线导入图：{len(scope['affected'])} 个潜在引用方，"
                f"{len(scope['tests'])} 个候选测试文件",
                scope["tests"][:8],
            )
            if config.public_sample:
                checks = verify_public_sample(repo.files, files, updated, config.verify_sample)
            else:
                checks = sandbox.verify(
                    files, updated, run_tests=config.verify_sample and repo.sample
                )
            diagnostic = "\n".join(
                f"{c['name']}: {c['detail']}" for c in checks if c["status"] == "failed"
            )[: wire.DIAGNOSTIC_LENGTH]
            if (
                candidate_check is not None
                and not diagnostic
                and all(c["status"] == "passed" for c in checks[:3])
            ):
                diagnostic = _check_candidate(candidate_check, diff)
                if tester is not None:
                    pass  # Forward only a trusted category; adapt when actually repairing.
                elif config.sol_screen and diagnostic:
                    if trial is not None:
                        diagnostic += trial.hint()
                    from .contracts import failure_hint

                    diagnostic += (
                        " Check the unmet observable, not just the example. Compare sibling implementations, "
                        "dispatch, existing exception types and preserved controls. "
                        + failure_hint(state["edits"], state["context"])
                    )
                    if state.get("risk"):
                        diagnostic += " Static risk hints (not verdicts): " + ", ".join(
                            state["risk"]
                        )
                    diagnostic = diagnostic[: wire.DIAGNOSTIC_LENGTH]
                elif config.sol_semantic and diagnostic:
                    from .contracts import failure_hint

                    diagnostic += (
                        " The prior solution did not meet the contract. Reassess the first wrong "
                        "assumption in the original invocation. Return a substantively different "
                        "working correction, not a rename or reformat. "
                        + failure_hint(state["edits"], state["context"])
                    )
                    diagnostic = diagnostic[: wire.DIAGNOSTIC_LENGTH]
                elif config.sol_grounded and diagnostic:
                    diagnostic += (
                        " The last implementation was insufficient. Re-trace the concrete request "
                        "and the caller consuming the output. Inspect alternative branches, invalid "
                        "inputs and equivalent operations. Match nearby validation conventions. "
                        "Do not merely restate the previous edit or change the tests."
                    )
                if diagnostic:
                    checks = [
                        *checks[:3],
                        dict(name="容器测试", status="failed", detail=diagnostic),
                    ]
        emit(
            "verification",
            "发现需要修正的问题" if diagnostic else "校验已结束，详见检查项",
            checks=checks,
        )
        return {"checks": checks, "diff": diff, "diagnostic": diagnostic}

    def route(state):
        if state["diagnostic"] and remote and state["attempts"] < 2:
            return "propose"
        return END

    graph = StateGraph(State)
    for f in (retrieve, plan, propose, verify):
        graph.add_node(f.__name__, f)
    for a, b in [
        (START, "retrieve"),
        ("retrieve", "plan"),
        ("plan", "propose"),
        ("propose", "verify"),
    ]:
        graph.add_edge(a, b)
    graph.add_conditional_edges("verify", route, ["propose", END])
    with tracing_context(enabled=False):
        return graph.compile().invoke({"attempts": 0}, config={"recursion_limit": 10})


def execute(config, task, repo, emit, transport=None, *, candidate_check=None):
    try:
        result = investigate(config, task, repo, emit, transport, candidate_check=candidate_check)
    except (FlowError, ProviderError) as exc:
        metadata = (
            {"budget_stop": exc.stop}
            if isinstance(exc, BudgetExceeded) and exc.stop is not None
            else {}
        )
        emit("failed", str(exc), status="failed", error=str(exc), **metadata)
        return
    failed = bool(result["diagnostic"])
    emit(
        "failed" if failed else "ready",
        "补丁未通过校验" if failed else "等待独立评审",
        summary=result["summary"],
        diff=result["diff"],
        status="failed" if failed else "pending_review",
        error="补丁未通过校验，请查看检查详情。" if failed else None,
    )
