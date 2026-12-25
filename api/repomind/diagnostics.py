"""Classify terminal task outcomes without reflecting logs or invoking providers."""

from __future__ import annotations

import re

from . import budget_stop, provider_reply

QUOTA_ERROR = "工作区今日远程请求额度已用尽，本次请求未发出"

# Stable UI identifiers. Always return fresh dictionaries assembled from these
# literals; task errors, paths, test output and model text are never display copy.
_ADVICE = {
    "cancelled": (
        "任务已取消",
        "如需继续，请先核对仓库快照和需求，再新建任务。",
    ),
    "cancelled_remote": (
        "任务已取消，远程请求可能仍在处理",
        "取消不能撤回已发出的请求，服务商仍可能计费。请先核对用量，再决定是否新建任务。",
    ),
    "provider_auth": (
        "远程模型认证失败",
        "请管理员核对服务端密钥与认证方式，不要把密钥粘贴到需求中。",
    ),
    "provider_forbidden": (
        "远程模型拒绝访问",
        "请管理员核对服务账号是否有权使用所选模型和接口。",
    ),
    "workspace_quota": (
        "工作区今日请求额度已用尽",
        "此限制来自工作区而非模型服务商。请在 UTC 零点后核对额度并手动重试，系统不会自动重发。",
    ),
    "provider_quota": (
        "服务商要求检查计费状态",
        "请管理员核对服务商账户的计费状态与可用额度。",
    ),
    "provider_rate_limit": (
        "远程请求受到限制",
        "请核对服务商的并发限制和可用额度，等待限流窗口结束，避免连续提交。",
    ),
    "provider_unavailable": (
        "远程服务出现异常",
        "先核对服务商状态和本次用量，待服务恢复后再决定是否新建任务。",
    ),
    "provider_http": (
        "远程接口未返回成功结果",
        "请管理员核对接口地址、模型名称及所选协议，确认服务商接受该请求格式。",
    ),
    "provider_timeout": (
        "远程连接失败或响应超时",
        "先核对服务商请求记录和用量，再检查网络与响应耗时，避免重复计费。",
    ),
    "provider_truncated": (
        "模型输出未完成",
        "响应已被截断，未采纳其中的内容。请缩小任务范围，或请管理员核对模型的输出上限。",
    ),
    "provider_refused": (
        "模型未接受本次请求",
        "服务返回拒绝或内容过滤标记。请核对任务目的和输入内容，再决定是否调整需求。",
    ),
    "provider_tool": (
        "模型请求了工具操作",
        "当前流程只接受结构化文本，未执行工具。请管理员检查模型或网关的工具调用设置。",
    ),
    "provider_protocol": (
        "模型输出格式不符合要求",
        "请确认模型能按约定返回结构化 JSON，并把需求缩小为一项明确的修改。",
    ),
    "response_limit": (
        "模型响应过大",
        "缩小修改范围，只要求必要的局部替换和对应测试，避免整文件重写。",
    ),
    "context_budget": (
        "任务上下文超出预算",
        "在需求中明确目标文件和函数，把跨模块改动拆成多个独立任务。",
    ),
    "call_budget": (
        "模型未启用或调用次数达上限",
        "请管理员确认远程模型已启用，再核对调用记录并缩小单次任务范围。",
    ),
    "context_changed": (
        "外发范围校验未通过",
        "旧任务缺少授权记录，或快照、范围、预览规则已有变化。请重新预览后新建任务。",
    ),
    "route_changed": (
        "任务的模型配置已变更",
        "请管理员对齐接口与执行器的服务商、地址和模型配置，确认后新建任务。",
    ),
    "lease_expired": (
        "任务执行租约已过期",
        "请管理员排查执行器中断或处理超时。先核对服务商用量，避免重复计费。",
    ),
    "demo_mismatch": (
        "样例回放与当前任务不匹配",
        "请使用内置商城快照和原始示例需求。自定义需求需另选已配置的远程模型。",
    ),
    "plan_scope": (
        "规划引用了未提供的文件",
        "检查目标文件是否包含在快照中，并在需求里写出准确的仓库相对路径。",
    ),
    "edit_scope": (
        "拟议修改超出允许范围",
        "核对计划中的文件清单，只修改已选中的现有文件，不新增、删除或重命名文件。",
    ),
    "edit_budget": (
        "补丁超出变更预算",
        "将修改拆小，控制在 4 个已有文件、6 处替换内，单处原文和新内容各不超过 8 KiB。",
    ),
    "edit_invalid": (
        "补丁替换未通过校验",
        "核对快照原文和缩进，指定唯一的定位上下文，并将重叠的修改合并。",
    ),
    "sensitive_edit": (
        "变更疑似包含敏感信息",
        "先移除敏感字面量，改用配置引用。不要把真实凭据写进需求或源码。",
    ),
    "python_syntax": (
        "Python 语法检查未通过",
        "对照检查项中的位置，核对缩进、语法和表达式复杂度，再缩小修改范围。",
    ),
    "risk_scan": (
        "静态风险检查未通过",
        "复核新增的敏感调用和已有测试的变动，保留回归测试并移除不必要的高风险操作。",
    ),
    "test_timeout": (
        "隔离测试超时",
        "检查测试是否阻塞，并请管理员核对容器启动时间和资源限制。",
    ),
    "test_failed": (
        "隔离测试未通过",
        "查看测试检查项，区分断言失败和运行环境错误，核对预期行为与回归用例。",
    ),
    "checks_failed": (
        "补丁未通过校验",
        "查看首个失败的检查项，核对修改范围和预期行为后再调整需求。",
    ),
    "worker_error": (
        "任务执行异常中止",
        "请记录任务编号，联系管理员检查执行器日志和数据库连接。",
    ),
    "task_failed": (
        "任务未完成",
        "检查任务时间线和失败项。若原因仍不明确，请将任务编号交给管理员排查。",
    ),
}

_FAILURES = {
    QUOTA_ERROR: "workspace_quota",
    "模型未启用或调用次数达到上限": "call_budget",
    budget_stop.MESSAGE: "context_budget",
    "模型响应超出总时限": "provider_timeout",
    "远程连接失败或超时，未自动重发": "provider_timeout",
    "模型响应过大": "response_limit",
    **provider_reply.CODES,
    **{key: value[0] for key, value in provider_reply.STAGED.items()},
    "规划步骤长度异常": "provider_protocol",
    "回放模式仅支持内置样例及其原始需求": "demo_mismatch",
    "外发范围或快照已变化，请重新预览并新建任务": "context_changed",
    "模型配置已变更，请重新创建任务": "route_changed",
    "规划引用了当前快照之外的文件": "plan_scope",
    "规划引用了未提供的文件路径": "plan_scope",
    "拟议修改超出计划选定的文件范围": "edit_scope",
    "执行租约已过期，为避免重复计费，远程任务已停止。请核对后手动重试。": "lease_expired",
    "任务异常中止": "worker_error",
}
_HTTP_FAILURE = re.compile(r"远程模型返回 HTTP ([1-5][0-9]{2})，请检查配置与可用额度")
_HTTP_CODES = {
    401: "provider_auth",
    402: "provider_quota",
    403: "provider_forbidden",
    408: "provider_timeout",
    429: "provider_rate_limit",
}
_TEST_TIMEOUTS = ("容器启动或执行超时，已请求清理", "测试执行超过 8 秒")
_PATCH_LIMITS = (
    "一次最多修改 4 个文件",
    "单个变更文件上限为 128 KiB 或 8,000 行",
    "补丁超过 64 KiB，请拆分需求",
    "需要 1 至 6 处精确替换",
    "单处替换的原文和新内容分别不得超过 8 KiB",
)
_PATCH_SCOPE = (
    "只能修改已有文件，禁止新建、重命名或删除",
    "变更路径不在允许范围内",
    "替换目标不是仓库内可修改的已有文件",
)


def _check_code(checks: list) -> str | None:
    for check in checks:
        if not isinstance(check, dict) or check.get("status") != "failed":
            continue
        name = check.get("name")
        detail = check.get("detail")
        if name == "Python 语法":
            return "python_syntax"
        if name == "风险扫描":
            return "risk_scan"
        if name == "容器测试":
            return "test_timeout" if detail in _TEST_TIMEOUTS else "test_failed"
        if name in ("变更边界", "补丁校验"):
            if detail == "变更内容疑似包含凭据，请先移除敏感数据":
                return "sensitive_edit"
            if detail in _PATCH_LIMITS:
                return "edit_budget"
            if detail in _PATCH_SCOPE:
                return "edit_scope"
            return "edit_invalid"
        return "checks_failed"
    return None


def _failure_code(task) -> str:
    # A model call during repair can fail *after* a bad first proposal. Its
    # terminal failure takes precedence over the remaining, now stale, checks.
    error = task.error if isinstance(task.error, str) else ""
    if error in _FAILURES:
        return _FAILURES[error]
    if match := _HTTP_FAILURE.fullmatch(error):
        status = int(match[1])
        return "provider_unavailable" if status >= 500 else _HTTP_CODES.get(status, "provider_http")
    if isinstance(task.checks, list) and (code := _check_code(task.checks)):
        return code
    if error == "补丁未通过校验，请查看检查详情。":
        return "checks_failed"
    return "task_failed"


def diagnosis(task, stop=None) -> dict | None:
    """Display-only guidance; never perform an action or infer a billing outcome."""
    if task.status == "cancelled":
        calls = task.usage.get("calls") if isinstance(task.usage, dict) else None
        may_have_sent = task.mode == "remote" and type(calls) is int and calls > 0
        code = "cancelled_remote" if may_have_sent else "cancelled"
    elif task.status == "failed":
        code = _failure_code(task)
    else:
        return None
    title, action = _ADVICE[code]
    result = {"code": code, "title": title, "action": action}
    if task.status == "failed" and isinstance(task.error, str):
        bound = provider_reply.STAGED.get(task.error)
        if bound and bound[0] == code:
            result["stage"] = bound[1]
    return budget_stop.enrich(task, stop, result)
