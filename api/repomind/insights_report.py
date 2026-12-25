"""Offline, aggregate-only run telemetry. No report field is serialized verbatim."""

from __future__ import annotations

import base64
import hashlib
import html
import math
from collections import Counter
from datetime import datetime, timezone

from .diagnostics import _ADVICE

_STATUSES = {
    "queued": "排队中",
    "running": "执行中",
    "pending_review": "待评审",
    "approved": "已通过",
    "rejected": "已驳回",
    "failed": "执行失败",
    "cancelled": "已取消",
}
_STAGES = {
    "queue": "排队",
    "execution": "执行",
    "model": "模型请求",
    "verification": "变更校验",
    "review": "人工评审",
}
_WINDOWS = {1: "近 24 小时", 7: "近 7 天", 30: "近 30 天"}
_MODES = {"demo": "演示回放", "remote": "远程模型"}
_SCOPES = {"workspace": "工作区", "repository": "单仓库"}
_EMPTY = "—"


def _mapping(value) -> dict:
    return value if type(value) is dict else {}


def _count(value) -> int | None:
    return value if type(value) is int and 0 <= value < 10**30 else None


def _number(value) -> str:
    count = _count(value)
    return _EMPTY if count is None else f"{count:,}"


def _label(value, choices: dict[str, str]) -> str:
    return html.escape(choices.get(value, _EMPTY)) if type(value) is str else _EMPTY


def _date(value, pattern="%Y-%m-%d %H:%M") -> str:
    # Reformat rather than interpolating server-provided display strings.
    if type(value) is str and len(value) <= 40:
        try:
            moment = datetime.fromisoformat(value)
            if moment.tzinfo:
                return moment.astimezone(timezone.utc).strftime(pattern)
        except (ValueError, OverflowError):
            pass
    return _EMPTY


def _elapsed(value) -> str:
    if type(value) not in (int, float) or not 0 <= value < 10**18 or not math.isfinite(value):
        return _EMPTY
    if value < 1000:
        return f"{value:g} ms"
    if value < 60_000:
        return f"{value / 1000:.2f} s"
    if value < 3_600_000:
        return f"{value / 60_000:.1f} min"
    return f"{value / 3_600_000:,.1f} h"


def _metric(title: str, value) -> str:
    return f"<div><dt>{html.escape(title)}</dt><dd>{_number(value)}</dd></div>"


def _heading(title: str, caption: str = "") -> str:
    return f'<div class="heading"><h2>{html.escape(title)}</h2><span>{html.escape(caption)}</span></div>'


def _summary(report: dict, statuses: dict) -> str:
    ready = [_count(statuses.get(k)) for k in ("pending_review", "approved", "rejected")]
    sent = sum(ready) if None not in ready else None
    return (
        '<dl id="summary">'
        + _metric("采样任务", report.get("total"))
        + _metric("已送审", sent)
        + _metric("执行失败", statuses.get("failed"))
        + _metric("已取消", statuses.get("cancelled"))
        + "</dl>"
    )


def _statuses(statuses: dict, total: int, css: list[str]) -> str:
    rows = []
    for i, (key, title) in enumerate(_STATUSES.items(), 1):
        count = _count(statuses.get(key))
        pct = min(count or 0, total) * 100 / total if total else 0
        css.append(f"#statuses li:nth-child({i}) i{{width:{pct:.3f}%}}")
        rows.append(
            f'<li class="{key}">{title}<span class="track"><i></i></span>'
            f"<strong>{_number(count)}</strong></li>"
        )
    return (
        '<section id="statuses">'
        + _heading("任务状态", "当前分布")
        + "<ul>"
        + "".join(rows)
        + "</ul></section>"
    )


def _trend(report: dict, days: int, css: list[str]) -> str:
    hourly = days == 1
    raw = report.get("trend")
    limit = 24 if hourly else days
    rows = [_mapping(item) for item in raw[:limit]] if type(raw) is list else []
    peak = max((_count(item.get("total")) or 0 for item in rows), default=0)
    css.append(f".plot{{grid-template-columns:repeat({len(rows) or 1},minmax(0,1fr))}}")
    bars, ticks = [], []
    # All three colored segments share the same scale. A zero bucket has no bar.
    for i, row in enumerate(rows):
        total, ready, failed = (_count(row.get(k)) for k in ("total", "ready", "failed"))
        if None not in (total, ready, failed) and ready + failed <= total:
            scale = 100 / (peak or 1)
            css.append(
                f".bucket:nth-child({i + 1}){{"
                f"--sent:{ready * scale:.4f}%;--fail:{failed * scale:.4f}%;"
                f"--rest:{(total - ready - failed) * scale:.4f}%}}"
            )
        start = _date(row.get("start"), "%m-%d %H:%M")
        tip = html.escape(
            f"{start} UTC · 总计 {_number(total)} · 已送审 {_number(ready)} · 失败 {_number(failed)}"
        )
        bars.append(
            f'<li class="bucket" tabindex="0" role="img" aria-label="{tip}">'
            '<i class="sent"></i><i class="fail"></i><i class="rest"></i>'
            f'<span class="tip" aria-hidden="true">{tip}</span></li>'
        )
        if i in {0, len(rows) // 3, (len(rows) * 2) // 3, len(rows) - 1}:
            ticks.append(
                "<span>" + _date(row.get("start"), "%H:%M" if hourly else "%m-%d") + "</span>"
            )
    legend = (
        '<div class="legend"><span class="sent">已送审</span>'
        '<span class="fail">失败</span><span class="rest">其他状态</span></div>'
    )
    empty = '<p class="empty">当前时段暂无任务</p>' if not peak else ""
    return (
        '<section id="trend">'
        + _heading("任务趋势", "每小时 · UTC" if hourly else "每日 · UTC")
        + legend
        + f'<div class="graph"><div class="scale"><span>{_number(peak) if peak else ""}</span>'
        + '<span>0</span></div><div class="plot-area"><ol class="plot">'
        + "".join(bars)
        + "</ol>"
        + empty
        + '<div class="ticks">'
        + "".join(ticks)
        + "</div></div></div>"
        + '<p class="note">按创建时间统计。已送审包括待评审、已通过和已驳回。</p></section>'
    )


def _latency(latency: dict) -> str:
    rows = []
    for key, name in _STAGES.items():
        row = _mapping(latency.get(key))
        count = _count(row.get("count"))
        p50 = _elapsed(row.get("p50_ms")) if count else _EMPTY
        p95 = _elapsed(row.get("p95_ms")) if count else _EMPTY
        rows.append(
            f'<tr><th scope="row">{name}</th><td>{_number(count)}</td>'
            f"<td>{p50}</td><td>{p95}</td></tr>"
        )
    return (
        '<section id="latency">'
        + _heading("阶段耗时", "P50 为中位数")
        + "<table><thead><tr><th>阶段</th><th>样本数</th><th>P50</th><th>P95</th></tr></thead>"
        + "<tbody>"
        + "".join(rows)
        + "</tbody></table>"
        + '<p class="note">— 表示没有有效测量值。阶段可能重叠，分位数不可相加。</p></section>'
    )


def _usage(usage: dict) -> str:
    return (
        '<section id="usage">'
        + _heading("模型用量")
        + '<dl class="usage-grid">'
        + _metric("登记调用", usage.get("calls"))
        + _metric("完整返回用量", usage.get("reported_calls"))
        + _metric("输入 Token", usage.get("input_tokens"))
        + _metric("输出 Token", usage.get("output_tokens"))
        + '</dl><p class="note">登记调用不等于计费次数。Token 仅统计完整返回用量的请求，费用以服务商账单为准。</p></section>'
    )


def _recovery(report: dict) -> str:
    return (
        '<section id="recovery">'
        + _heading("修正与重试")
        + "<dl>"
        + _metric("重试子任务", report.get("retries"))
        + _metric("发生修正的任务", report.get("repairs"))
        + _metric("修正后已送审", report.get("recovered"))
        + '</dl><p class="note">重试会创建新任务。修正在原任务内进行，修正后送审不代表评审通过。</p></section>'
    )


def _diagnoses(items) -> str:
    counts = Counter()
    if type(items) is list:
        for item in items:
            row = _mapping(item)
            code = row.get("code")
            number = _count(row.get("count"))
            if type(code) is str and code in _ADVICE and number:
                counts[code] += number
    rows = [
        f"<li><span>{html.escape(_ADVICE[key][0])}</span><strong>{_number(counts[key])}</strong></li>"
        for key in sorted(counts, key=lambda code: (-counts[code], code))
    ]
    body = (
        "<ul>" + "".join(rows) + "</ul>" if rows else '<p class="note">暂无可展示的诊断分类。</p>'
    )
    return '<section id="diagnoses">' + _heading("诊断分类", "按任务数排序") + body + "</section>"


_CSS = """
*{box-sizing:border-box}
:root{--ink:#181d30;--sub:#5e6980;--line:#e3e6f0;--indigo:#4b50de;--red:#c43a53;--muted:#c7cde3}
body{margin:0;color:var(--ink);background:#fff;font:14px/1.6 "Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1160px;margin:auto;padding:0 34px 38px;overflow-wrap:anywhere}
header,.brand,.heading,.meta,.legend,.ticks,.top{display:flex;align-items:center;gap:10px}
header,.heading,.ticks,.top{justify-content:space-between}
header{border-bottom:1px solid var(--line);padding:22px 0;color:var(--sub);font-size:13px}
.brand{color:var(--ink);font-size:19px;letter-spacing:-.6px;font-weight:720}
.mark{display:grid;place-items:center;width:31px;height:31px;border-radius:10px;background:linear-gradient(145deg,#6975ff,#363ada)}
.mark:before,.mark:after{grid-area:1/1;width:100%;height:100%;content:"";background:white;clip-path:polygon(47% 19%,17% 37%,17% 63%,47% 81%,47% 53%,33% 45%,33% 61%,26% 57%,26% 43%,47% 31%)}
.mark:after{transform:scaleX(-1);background:#dadcff}
h1,h2,p,dl,dd,ul,ol{margin:0}
ol,ul{list-style:none;padding:0}
.top{margin-top:25px;flex-wrap:wrap}
h1{font-size:28px;letter-spacing:.02em;line-height:1.35}
.meta{gap:6px;flex-wrap:wrap;color:#3f44be}
.meta span{padding:4px 11px;font-size:13px;background:#f0f1ff;border-radius:7px;font-weight:560}
.period,.note,dt,.heading span,footer{font-size:13px;color:var(--sub)}
.period{margin:9px 0 21px}
#truncated{margin:0 0 16px;padding:11px 14px;background:#fff7e9;color:#854708;border-left:3px solid #d5942e}
dl{display:grid;grid-template-columns:repeat(4,minmax(0,1fr))}
#summary{background:linear-gradient(110deg,#f0f2ff,#f8f9ff);border-radius:14px;padding:22px 0;margin-bottom:20px}
#summary div{padding-left:28px;border-left:1px solid #d9def2}
#summary div:first-child{border:0}
dd{font-size:25px;font-weight:650;line-height:1.25;letter-spacing:-.025em;margin-top:6px}
#summary dd{font-size:32px}
#summary div:nth-child(2) dd{color:var(--indigo)}
#summary div:nth-child(3) dd{color:var(--red)}
.panels{display:grid;grid-template-columns:minmax(0,1.5fr) minmax(0,1fr);gap:18px}
section{min-width:0;padding:21px 23px;border:1px solid var(--line);border-radius:14px;display:flex;flex-direction:column}
h2{font-size:17px;line-height:1.55}
.heading{flex-wrap:wrap;margin-bottom:15px}
.note{margin-top:15px;font-size:12.5px}
.legend{gap:16px;color:#505b70;font-size:12.5px}
.sent{--shade:var(--indigo)}
.fail{--shade:#e45d70}
.rest{--shade:var(--muted)}
.legend span:before{content:"";display:inline-block;background:var(--shade);margin-right:6px;width:9px;height:9px;border-radius:3px}
.graph{flex:1;display:flex;gap:10px;margin-top:17px;font-size:12px;color:var(--sub)}
.scale{display:flex;flex-direction:column;justify-content:space-between;text-align:right;margin:-6px 0 24px}
.plot-area{position:relative;flex:1;min-width:0;display:flex;flex-direction:column}
.plot{display:grid;align-items:stretch;flex:1;min-height:165px;border-bottom:1px solid #d2d7e9;background:linear-gradient(var(--line) 1px,transparent 1px) 0 0/100% 25%}
.bucket{display:flex;flex-direction:column-reverse;align-items:center;min-width:0}
.bucket i{width:min(70%,35px);background:var(--shade)}
.bucket .sent{height:var(--sent,0)}
.bucket .fail{height:var(--fail,0)}
.bucket .rest{height:var(--rest,0)}
.bucket:hover,.bucket:focus-visible{background-color:#5458eb0c}
.bucket:focus-visible{outline:2px solid var(--indigo)}
.tip{display:none;position:absolute;top:6px;left:4px;right:4px;padding:6px 8px;text-align:center;background:#202638;color:white;border-radius:7px;pointer-events:none;z-index:2}
.bucket:hover .tip,.bucket:focus-visible .tip{display:block}
.empty{position:absolute;inset:0 0 25px;display:grid;place-items:center;pointer-events:none}
.ticks{margin-top:8px}
#statuses ul{display:grid;flex:1;gap:10px;align-content:space-between}
#statuses li{display:grid;grid-template-columns:66px 1fr 38px;gap:12px;align-items:center;font-size:13px}
.track{background:#f0f2f8;border-radius:20px;overflow:hidden}
.track i{display:block;height:7px;background:var(--indigo);border-radius:20px}
.failed .track i{background:#dc5366}
.approved .track i{background:#209a73}
.queued .track i,.cancelled .track i{background:#8c96ae}
strong{text-align:right}
table{width:100%;border-collapse:collapse;text-align:right;font-size:13px}
th{font-weight:500}
thead{background:#f6f7fc;color:var(--sub)}
th,td{padding:8px}
tr th:first-child{text-align:left}
tbody tr+tr{border-top:1px solid #edf0f6}
.usage-grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;align-content:center;flex:1}
.usage-grid div{border-left:3px solid #e2e4ff;padding-left:14px}
#recovery dl{grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin:7px 0}
#diagnoses li{display:flex;gap:12px;justify-content:space-between;padding:7px 0}
#diagnoses li+li{border-top:1px solid var(--line)}
#diagnoses .note{margin:0}
footer{padding-top:20px;text-align:center}
@media(max-width:860px){
main{padding:0 22px 26px}
.panels{grid-template-columns:minmax(0,1fr)}
.usage-grid{grid-template-columns:repeat(4,minmax(0,1fr))}
}
@media(max-width:570px){
main{padding:0 15px 22px}
header{padding:14px 0;font-size:12px}
.brand{font-size:17px;gap:7px}
.mark{width:27px;height:27px}
.top{margin-top:19px}
h1{font-size:24px}
.meta span{font-size:12px;padding:3px 9px}
.period{font-size:12px;margin:8px 0 15px}
#summary{grid-template-columns:repeat(2,minmax(0,1fr));row-gap:16px;padding:17px 0;margin-bottom:13px}
#summary div{padding-left:20px}
#summary div:nth-child(3){border:0}
#summary dd{font-size:27px}
dd{font-size:22px;margin-top:4px}
.panels{gap:13px}
section{padding:16px}
h2{font-size:16px}
.heading{margin-bottom:12px}
.graph{gap:5px;font-size:11px}
.legend{gap:13px}
.plot{min-height:142px}
.usage-grid{grid-template-columns:repeat(2,minmax(0,1fr))}
th,td{padding:7px 3px}
table{font-size:12px;table-layout:fixed}
tr th:first-child{width:25%}
thead th:nth-child(2){width:18%}
#recovery dt{font-size:12px}
#recovery dl{gap:6px}
}
@media print{
*{print-color-adjust:exact}
main{padding:0}
section,#summary,header{break-inside:avoid}
.tip{display:none!important}
}
"""


def render(report: dict) -> str:
    """Render fixed labels and typed aggregates only. Never read per-task failure rows."""
    report = _mapping(report)
    mode = _label(report.get("mode"), _MODES)
    scope = _label(report.get("scope"), _SCOPES)
    days = _count(report.get("days"))
    days = days if days in _WINDOWS else 0
    start, end = _date(report.get("window_start")), _date(report.get("window_end"))
    limit = _number(report.get("limit"))
    warning = ""
    if report.get("truncated") is True:
        warning = f'<p id="truncated">已达采样上限，仅统计窗口内最新的 {limit} 个任务，不代表全部任务。</p>'
    statuses = _mapping(report.get("statuses"))
    total = _count(report.get("total")) or 0
    css = [_CSS]
    panels = "".join(
        (
            _trend(report, days, css),
            _statuses(statuses, total, css),
            _latency(_mapping(report.get("latency"))),
            _usage(_mapping(report.get("usage"))),
            _recovery(report),
            _diagnoses(report.get("diagnoses")),
        )
    )
    style = "\n".join(css)
    # Authorize only this stylesheet. No event handlers, style attributes or remote assets.
    digest = base64.b64encode(hashlib.sha256(style.encode("utf-8")).digest()).decode("ascii")
    return f"""<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'none'; style-src 'sha256-{digest}'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>RepoMind · 运行观测报告</title>
<style>{style}</style>
</head><body><main>
<header><div class="brand"><span class="mark" aria-hidden="true"></span>RepoMind</div>离线报告 · 仅包含汇总数据</header>
<div class="top"><h1>运行观测报告</h1><div class="meta"><span>{mode}</span><span>{scope}</span><span>{_WINDOWS.get(days, _EMPTY)}</span></div></div>
<p class="period">{start} 至 {end} UTC</p>
{warning}
{_summary(report, statuses)}
<div class="panels">{panels}</div>
<footer>按创建时间倒序取样，最多统计 {limit} 个任务。报告不包含任务明细、仓库名称或源码。</footer>
</main></body></html>
"""
