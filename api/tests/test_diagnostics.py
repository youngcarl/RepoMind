"""Error classification is deterministic, inert and independent of task content."""

from copy import deepcopy
from types import SimpleNamespace

import httpx
import pytest
from repomind.config import Config
from repomind.diagnostics import diagnosis
from repomind.provider import PLAN, ProviderError, Remote, Selection
from repomind.sandbox import validate_edits, verify

PRIVATE = "EXAMPLE_PRIVATE_PAYLOAD"
CHECKS_FAILED = "补丁未通过校验，请查看检查详情。"


def failed(error=None, checks=None):
    return SimpleNamespace(
        status="failed",
        mode="remote",
        error=error,
        usage={"calls": 2},
        checks=checks,
    )


def check(name, detail=PRIVATE, status="failed"):
    return {"name": name, "detail": detail, "status": status}


def expect(task, code):
    previous = deepcopy(task)
    result = diagnosis(task)
    assert set(result) == {"code", "title", "action"}
    assert all(isinstance(text, str) and text for text in result.values())
    assert result["code"] == code
    assert PRIVATE not in str(result)
    assert "退款" not in str(result) and "自动重试" not in str(result)
    assert task == previous
    return result


@pytest.mark.parametrize(
    "status", ["queued", "running", "pending_review", "approved", "rejected", None]
)
def test_nonfailure_does_not_read_other_fields(status):
    assert diagnosis(SimpleNamespace(status=status)) is None


@pytest.mark.parametrize(
    ("mode", "usage", "expected"),
    [
        ("remote", {"calls": 1}, "cancelled_remote"),
        ("remote", {"calls": 3, "input_tokens": 0}, "cancelled_remote"),
        ("remote", {"calls": 0}, "cancelled"),
        ("demo", {"calls": 1}, "cancelled"),
        ("remote", None, "cancelled"),
        ("remote", {"calls": PRIVATE}, "cancelled"),
        ("remote", {"calls": True}, "cancelled"),
    ],
)
def test_cancellation_never_promises_billing_outcome(mode, usage, expected):
    task = SimpleNamespace(status="cancelled", mode=mode, usage=usage)
    result = expect(task, expected)
    if expected == "cancelled_remote":
        assert "可能计费" in result["action"] and "核对用量" in result["action"]
    else:
        assert "计费" not in result["action"]


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (200, "provider_protocol"),  # malformed JSON
        (307, "provider_http"),
        (401, "provider_auth"),
        (402, "provider_quota"),
        (403, "provider_forbidden"),
        (404, "provider_http"),
        (408, "provider_timeout"),
        (429, "provider_rate_limit"),
        (500, "provider_unavailable"),
        (503, "provider_unavailable"),
        (599, "provider_unavailable"),
    ],
)
def test_provider_failure_overrides_stale_check(status, code):
    # Exercise the adapter's actual wording with an in-memory transport only.
    calls = []

    def handler(req):
        calls.append(req.url.path)
        return httpx.Response(status, text=PRIVATE)

    config = Config(
        provider="openai", base_url="https://model.invalid/v1", model="fixture", key=PRIVATE
    )
    adapter = Remote(config, lambda _: None, httpx.MockTransport(handler))
    with pytest.raises(ProviderError) as exc:
        adapter.ask(PLAN, {}, Selection)
    expect(failed(str(exc.value), [check("补丁校验")]), code)
    assert calls == ["/v1/chat/completions"]


@pytest.mark.parametrize(
    ("message", "code"),
    [
        ("模型未启用或调用次数达到上限", "call_budget"),
        ("上下文超出预算，请缩小任务范围", "context_budget"),
        ("模型响应过大", "response_limit"),
        ("模型响应超出总时限", "provider_timeout"),
        ("远程连接失败或超时，未自动重发", "provider_timeout"),
        ("模型输出不符合结构化协议，请重试", "provider_protocol"),
        ("规划步骤长度异常", "provider_protocol"),
        ("规划引用了当前快照之外的文件", "plan_scope"),
        ("规划引用了未提供的文件路径", "plan_scope"),
        ("拟议修改超出计划选定的文件范围", "edit_scope"),
        ("外发范围或快照已变化，请重新预览并新建任务", "context_changed"),
        ("模型配置已变更，请重新创建任务", "route_changed"),
        ("回放模式仅支持内置样例及其原始需求", "demo_mismatch"),
        ("执行租约已过期，为避免重复计费，远程任务已停止。请核对后手动重试。", "lease_expired"),
        ("任务异常中止", "worker_error"),
    ],
)
def test_engine_failures_precede_stale_repair_checks(message, code):
    expect(failed(message, [check("Python 语法")]), code)


@pytest.mark.parametrize(
    ("name", "detail", "code"),
    [
        ("补丁校验", "替换目标不是仓库内可修改的已有文件", "edit_scope"),
        ("变更边界", "变更路径不在允许范围内", "edit_scope"),
        ("变更边界", "变更内容疑似包含凭据，请先移除敏感数据", "sensitive_edit"),
        ("补丁校验", "一次最多修改 4 个文件", "edit_budget"),
        ("补丁校验", "补丁超过 64 KiB，请拆分需求", "edit_budget"),
        ("补丁校验", "替换锚点不在提供的源代码片段内，请逐字复制原始内容。", "edit_invalid"),
        ("容器测试", "容器启动或执行超时，已请求清理", "test_timeout"),
        ("容器测试", "测试执行超过 8 秒", "test_timeout"),
        ("容器测试", "远程模型返回 HTTP 401，请检查配置与可用额度", "test_failed"),
        ("容器测试", f"<script>{PRIVATE}</script>", "test_failed"),
        ("未知检查项", PRIVATE, "checks_failed"),
    ],
)
def test_first_failed_gate_controls_diagnosis(name, detail, code):
    checks = [
        check("补丁校验", status="passed"),
        check("容器测试", status="skipped"),
        check(name, detail),
        check("风险扫描"),
    ]
    expect(failed(CHECKS_FAILED, checks), code)


@pytest.mark.parametrize(
    ("after", "code"),
    [
        ("return 1", "python_syntax"),
        ("import socket", "risk_scan"),
    ],
)
def test_actual_static_failures_do_not_reveal_paths(after, code):
    path = f"src/{PRIVATE}.py"
    checks = verify({path: "x = 1"}, {path: after}, run_tests=False)
    assert any(PRIVATE in row["detail"] for row in checks)
    expect(failed(CHECKS_FAILED, checks), code)


def test_actual_edit_failure_does_not_reveal_anchor_or_path():
    path = f"src/{PRIVATE}.py"
    with pytest.raises(ValueError) as err:
        validate_edits({path: "x = 1"}, [{"path": path, "before": "missing", "after": "new"}])
    assert PRIVATE in str(err.value)
    expect(failed(CHECKS_FAILED, [check("补丁校验", str(err.value))]), "edit_invalid")


@pytest.mark.parametrize(
    ("message", "checks", "code"),
    [
        (None, [], "task_failed"),
        (PRIVATE, [check("Python 语法", status="skipped")], "task_failed"),
        (f"remote HTTP 429 {PRIVATE}", None, "task_failed"),
        ({"message": PRIVATE}, {"checks": PRIVATE}, "task_failed"),
        (CHECKS_FAILED, [None, 1, {"name": [], "detail": PRIVATE}], "checks_failed"),
        (CHECKS_FAILED, [check("容器测试", {"private": PRIVATE})], "test_failed"),
    ],
)
def test_untrusted_or_missing_fields_never_become_copy(message, checks, code):
    task = failed(message, checks)
    first = expect(task, code)
    first["action"] = PRIVATE
    assert PRIVATE not in str(diagnosis(task))
