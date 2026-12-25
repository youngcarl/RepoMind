"""Offline observability exports: aggregate semantics, privacy and a closed document."""

import base64
import copy
import hashlib
import html
import json
import math
import re
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser

import pytest
from repomind.diagnostics import _ADVICE
from repomind.insights_report import render

PRIVATE = "NEVER_EXPORT_THIS"
PAYLOAD = f"""</style><script>{PRIVATE}</script><img src="https://invalid.example">"""


def snapshot(days=7):
    start = datetime(2026, 12, 1, 9, 15, tzinfo=timezone(timedelta(hours=9)))
    step = timedelta(hours=1) if days == 1 else timedelta(days=1)
    trend = [
        dict(start=(start + i * step).isoformat(), total=0, ready=0, failed=0)
        for i in range(24 if days == 1 else days)
    ]
    trend[-1].update(total=42, ready=23, failed=10)
    return {
        "mode": "remote",
        "days": days,
        "window_start": start.isoformat(),
        "window_end": (start + timedelta(days=days)).isoformat(),
        "scope": "workspace",
        "truncated": False,
        "limit": 2000,
        "total": 42,
        "statuses": {
            "queued": 2,
            "running": 3,
            "pending_review": 5,
            "approved": 7,
            "rejected": 11,
            "failed": 10,
            "cancelled": 4,
        },
        "retries": 8,
        "repairs": 6,
        "recovered": 4,
        "usage": {"calls": 42, "reported_calls": 35, "input_tokens": 32450, "output_tokens": 7483},
        "latency": {
            "queue": {"count": 0, "p50_ms": None, "p95_ms": None},
            "execution": {"count": 39, "p50_ms": 1000, "p95_ms": 65200},
            "model": {"count": 35, "p50_ms": 625.5, "p95_ms": 15250},
            "verification": {"count": 32, "p50_ms": 0, "p95_ms": 99},
            "review": {"count": 18, "p50_ms": 300000, "p95_ms": 7200000},
        },
        "trend": trend,
        "diagnoses": [
            {"code": "provider_rate_limit", "title": PAYLOAD, "count": 8},
            {"code": "python_syntax", "title": PRIVATE, "count": 2},
        ],
        "failures": [
            {
                "task_id": "task-" + PRIVATE,
                "repo_id": "repo-" + PRIVATE,
                "created_at": "2001-01-01T03:27:15Z",
                "code": "provider_auth",
                "title": PAYLOAD,
            }
        ],
    }


def test_aggregate_counts_percentiles_and_definitions():
    source = snapshot()
    original = copy.deepcopy(source)
    page = render(source)
    assert source == original
    assert render(json.loads(json.dumps(source, sort_keys=True))) == page
    assert "运行观测报告" in page and "工作区" in page and "远程模型" in page
    assert "2026-12-01 00:15 至 2026-12-08 00:15 UTC" in page
    assert 'id="truncated"' not in page
    assert re.findall(r"<dd>(.*?)</dd>", page) == [
        "42",
        "23",
        "10",
        "4",
        "42",
        "35",
        "32,450",
        "7,483",
        "8",
        "6",
        "4",
    ]
    assert "已送审包括待评审、已通过和已驳回" in page
    assert "登记调用不等于计费次数" in page and "Token 仅统计完整返回" in page
    assert "修正后送审不代表评审通过" in page
    assert page.count('<th scope="row">') == 5
    assert "排队</th><td>0</td><td>—</td><td>—</td>" in page
    assert "模型请求</th><td>35</td><td>625.5 ms</td><td>15.25 s</td>" in page
    assert "变更校验</th><td>32</td><td>0 ms</td><td>99 ms</td>" in page
    assert "5.0 min" in page and "2.0 h" in page


@pytest.mark.parametrize(
    ("days", "buckets", "caption"), [(1, 24, "每小时"), (7, 7, "每日"), (30, 30, "每日")]
)
def test_utc_buckets_are_scaled_to_the_same_peak(days, buckets, caption):
    report = snapshot(days)
    report["trend"][0].update(total=21, ready=21)
    report["trend"][-1].update(total=21, ready=2)
    page = render(report)
    assert page.count('<li class="bucket"') == buckets
    assert page.count('tabindex="0" role="img"') == buckets
    assert f"{caption} · UTC" in page
    assert 'aria-label="12-01 00:15 UTC · 总计 21 · 已送审 21 · 失败 0"' in page
    assert ".bucket:nth-child(1){--sent:100.0000%;--fail:0.0000%;--rest:0.0000%}" in page
    assert ".bucket:nth-child(2){--sent:0.0000%;--fail:0.0000%;--rest:0.0000%}" in page
    assert "--fail:47.6190%" in page and "--rest:42.8571%" in page


def test_empty_demo_and_sampling_warning():
    report = snapshot()
    report.update(total=0, mode="demo", scope="repository", diagnoses=[], usage={}, latency={})
    report["statuses"] = dict.fromkeys(report["statuses"], 0)
    report["trend"][-1].update(total=0, ready=0, failed=0)
    report.update(retries=0, repairs=0, recovered=0)
    page = render(report)
    assert "单仓库" in page and "演示回放" in page
    assert "当前时段暂无任务" in page and "暂无可展示的诊断分类" in page
    assert "NaN" not in page and "Infinity" not in page
    truncated = render(dict(snapshot(), truncated=True, total=2000))
    assert 'id="truncated"' in truncated and "最新的 2,000 个任务" in truncated


def test_metadata_and_raw_diagnostics_are_not_serialized():
    raw = snapshot()
    page = render(raw)
    assert PRIVATE not in page and "2001-01-01" not in page
    assert _ADVICE["provider_auth"][0] not in page
    assert _ADVICE["provider_rate_limit"][0] in page and _ADVICE["python_syntax"][0] in page
    assert page.index(_ADVICE["provider_rate_limit"][0]) < page.index(_ADVICE["python_syntax"][0])

    # Even benign-looking labels are private, not only HTML-looking strings.
    raw.update(
        failures=object(),
        repo_id="9999",
        workspace="Example Corp",
        actor="Alice",
        model="model-id",
        source_code=PAYLOAD,
        error_message=PAYLOAD,
        name="customer-repo",
    )
    raw["diagnoses"][0]["title"] = "not the official title"
    raw["diagnoses"].append({"code": "unknown", "title": "untrusted", "count": 999})
    raw["trend"][0]["task_id"] = "t-001"
    raw["usage"]["cost"] = 123456789
    raw["latency"][PRIVATE] = {"count": 888, "p50_ms": 999, "p95_ms": 999}
    raw["statuses"][PRIVATE] = 555
    assert render(raw) == page


def test_all_displayed_labels_are_escaped_even_if_an_internal_title_changes(monkeypatch):
    title = """非标准 <label> "quoted" & 'text'"""
    monkeypatch.setitem(_ADVICE, "python_syntax", (title, PRIVATE))
    page = render(snapshot())
    assert html.escape(title) in page and title not in page and PRIVATE not in page


@pytest.mark.parametrize("invalid", [PAYLOAD, None, True, -1, {}, [], math.nan, math.inf, 10**100])
def test_untrusted_values_cannot_become_attributes_numeric_fields_or_css(invalid):
    report = snapshot()
    report.update(
        scope=invalid,
        mode=invalid,
        window_start=invalid,
        window_end=invalid,
        total=invalid,
        limit=invalid,
        retries=invalid,
        repairs=invalid,
        recovered=invalid,
    )
    report["statuses"]["failed"] = invalid
    report["trend"][0].update(start=invalid, total=invalid, ready=invalid, failed=invalid)
    report["usage"]["calls"] = invalid
    report["diagnoses"] = [dict(code=invalid, count=7), dict(code="python_syntax", count=invalid)]
    report["latency"]["execution"].update(p50_ms=invalid, p95_ms=invalid)
    page = render(report)
    assert PRIVATE not in page and "https://" not in page and "<script" not in page
    assert "暂无可展示的诊断分类" in page and "执行</th><td>39</td><td>—</td><td>—</td>" in page
    assert _ADVICE["python_syntax"][0] not in page


class Document(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.tags = []
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


@pytest.mark.parametrize("days", [1, 7, 30])
def test_offline_page_has_exact_stylesheet_csp_and_no_active_content(days):
    page = render(snapshot(days))
    doc = Document(page)
    styles = re.findall(r"<style>(.*?)</style>", page, re.DOTALL)
    assert len(styles) == 1
    style = styles[0]
    digest = base64.b64encode(hashlib.sha256(style.encode()).digest()).decode("ascii")
    policies = [
        attrs["content"]
        for tag, attrs in doc.tags
        if attrs.get("http-equiv") == "Content-Security-Policy"
    ]
    assert len(policies) == 1
    assert f"style-src 'sha256-{digest}'" in policies[0]
    assert "default-src 'none'" in policies[0] and "script-src 'none'" in policies[0]
    assert "unsafe-inline" not in policies[0]
    assert "url(" not in style and "@import" not in style
    assert "@media(max-width:570px)" in style and "@media print" in style
    for tag, attrs in doc.tags:
        assert tag not in {"script", "link", "a", "iframe", "object", "img", "embed", "form", "svg"}
        assert not set(attrs).intersection({"href", "src", "srcset", "style", "action"})
        assert not any(attr.startswith("on") for attr in attrs)
