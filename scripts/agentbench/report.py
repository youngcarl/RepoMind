"""Deterministic, self-contained presentation of the AgentBench fixture evidence."""

from __future__ import annotations

import base64
import hashlib
from html import escape

_SCENARIOS = {
    "direct": "直接生成",
    "repair": "二次修复",
    "near_miss": "近似错误",
    "out_of_scope": "越界修改",
    "malformed": "响应异常",
    "rate_limit": "触发限流",
}
_STATUS = {
    "pending_review": "待评审",
    "failed": "执行失败",
    "approved": "已通过",
    "rejected": "已驳回",
}
_PATCH = {"gold": "参考补丁", "near_miss": "近似错误", "none": "无补丁", "other": "其他补丁"}
_ORACLES = {"baseline": "原始版本", "gold": "参考补丁", "near_miss": "近似错误"}
_STYLE = """*{box-sizing:border-box}
:root{color-scheme:light;--ink:#1b2238;--text:#414c66;--muted:#64718a;--line:#e0e5ef;--blue:#4b50df;--green:#0c7857;--amber:#97520b;--red:#b62a45;--mono:Consolas,"Liberation Mono",monospace}
body{margin:0;background:#f6f8fc;color:var(--ink);font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;overflow-wrap:anywhere}
main{max-width:1240px;margin:auto;padding:34px 32px 56px}
h1,h2,h3,p,dl,dd{margin:0}
h1,h2,h3{line-height:1.4;letter-spacing:-.02em}
h1{font-size:clamp(23px,2.2vw,30px)}
h2{font-size:18px}
h3{font-size:15px}
small{font-size:12px;color:var(--muted)}
code{font-family:var(--mono);font-size:12px;unicode-bidi:isolate}
a{color:var(--blue);text-decoration:none}
a:focus-visible,summary:focus-visible{outline:2px solid var(--blue);outline-offset:-2px}
section,.metrics,.cover{margin-bottom:19px}
.box{background:white;border:1px solid var(--line);border-radius:14px;box-shadow:0 2px 4px #29326604}
.bar,.brand,.tags,.section-head,.route,.trace summary,.ratio,.stamp,.flow,footer{display:flex;align-items:center;gap:10px}
.bar,.section-head,.trace summary,footer{justify-content:space-between}
.bar,.tags,.section-head,.trace summary,footer{flex-wrap:wrap}
.brand{min-width:0}
.mark{flex:none;width:38px;height:38px;border-radius:12px;background:linear-gradient(135deg,#707aff,#373bcd);display:grid;place-items:center;box-shadow:0 3px 8px #4144cc24}
.mark::before{content:"";width:25px;height:24px;background:#fff;clip-path:polygon(0 24%,45% 0,45% 18%,15% 35%,15% 61%,25% 67%,25% 40%,45% 52%,45% 100%,0 75%,0 24%,100% 24%,100% 75%,55% 100%,55% 52%,75% 40%,75% 67%,85% 61%,85% 35%,55% 18%,55% 0,100% 24%)}
.cover p{color:var(--text);margin-top:14px}
.tags{gap:8px;margin-top:13px}
.tags span,.stamp,.pill{border-radius:7px;font-weight:550;font-size:12px;padding:4px 9px}
.tags span,.pill{background:#ecefff;color:#4047b0}
.stamp{font-size:13px;padding:6px 11px}
.good{background:#e6f7ef;color:var(--green)}
.bad{background:#fff0f2;color:var(--red)}
.warn{background:#fff3dc;color:var(--amber)}
.muted{background:#f0f3f8;color:var(--muted)}
.metrics{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px}
.stat{padding:16px 18px;display:flex;flex-direction:column;gap:6px}
.stat dt,.flow dt{font-size:13px;color:var(--text);font-weight:550}
.ratio{gap:6px;align-items:baseline;color:var(--muted);font-size:15px;font-variant-numeric:tabular-nums}
.ratio b{font-size:29px;color:var(--ink);line-height:1.3}
.stat:first-child b{color:var(--blue)}
.stat small{margin-top:auto;display:block;font-size:12px}
.stat .na{font-size:19px;line-height:38px;color:var(--muted)}
progress{display:block;margin-top:5px;width:100%;height:5px;border:none;appearance:none;accent-color:var(--blue);background:#edf0f9;border-radius:4px}
progress::-webkit-progress-bar{background:#edf0f9;border-radius:4px}
progress::-webkit-progress-value{background:var(--blue);border-radius:4px}
progress::-moz-progress-bar{background:var(--blue);border-radius:4px}
.lesson{padding:18px 21px;display:grid;grid-template-columns:minmax(0,.95fr) minmax(0,1.2fr);align-items:center;gap:20px;border-color:#d9defb;background:linear-gradient(110deg,#f1f3ff,#fafbff)}
.lesson h2{color:#363caa;font-size:17px}
.lesson p,.section-head p{margin-top:5px;font-size:13px;color:var(--text)}
.flow{justify-content:space-between;gap:7px}
.flow>dl{flex:1;min-width:0;text-align:center;border-radius:10px;border:1px solid #dce0f5;padding:9px 4px;background:#fff}
.flow .arrow{flex:none;font-size:19px;color:#7884b8}
.flow b{font-size:20px;color:var(--blue)}
.flow .caught b{color:var(--amber)}
.section-head{padding:19px 20px 16px;align-items:start}
.section-head>div{min-width:0}
.section-head>span{flex:none}
table{width:100%;table-layout:fixed;border-spacing:0;text-align:left;font-size:13px}
td,th{padding:12px 9px;vertical-align:middle;border-top:1px solid #e9ecf3}
thead th{font-size:12px;font-weight:600;background:#f8f9fc;color:var(--muted)}
tbody th{font-weight:560}
th:first-child,td:first-child{padding-left:20px}
th:last-child,td:last-child{padding-right:20px}
.matrix th:first-child{width:24%}
.matrix td,.matrix thead th:not(:first-child){padding:10px 5px;text-align:center}
.matrix td:last-child,.matrix thead th:last-child{padding-right:15px}
.matrix a{display:flex;flex-direction:column;gap:2px;justify-content:center;align-items:center;padding:7px 3px;min-height:59px;border:1px solid transparent;border-radius:8px;transition:border-color .15s}
.matrix a:hover{border-color:currentColor}
.matrix a small{color:inherit;font-size:11.5px}
.matrix .case-id{margin-right:6px}
.case-id{font:12px var(--mono);color:var(--blue)}
.target{display:block;margin-top:5px;color:var(--muted);font-size:11.5px;font-weight:400}
.rank{display:inline-block;margin-top:4px;font-size:11px;color:var(--muted);font-weight:400}
.oracle th:first-child{width:24%}
.oracle td>span{display:block;font-size:12px}
.oracle td b{display:inline-block;border-radius:5px;padding:1px 5px;font-size:12px;margin-top:4px}
.oracle td>small{margin-top:4px;display:block}
.section-note{border-top:1px solid var(--line);padding:13px 20px;color:var(--text);font-size:12px}
.trace{border-top:1px solid var(--line);scroll-margin-top:16px}
.trace summary{cursor:pointer;padding:15px 20px;list-style:none}
.trace summary::-webkit-details-marker{display:none}
.trace summary:hover{color:var(--blue)}
.trace summary::after{content:"+";color:var(--blue);font:20px var(--mono)}
.trace[open] summary::after{content:"−"}
.trace summary small{margin-left:auto}
.trace tr{scroll-margin-top:24px}
.trace tr:target{background:#f1f2ff}
.trace th:nth-child(1){width:16%}
.trace th:nth-child(2){width:21%}
.trace th:nth-child(3){width:15%}
.trace th:nth-child(4){width:10%}
.trace td code{display:block;margin-top:3px;color:var(--text)}
.trace .events{display:flex;gap:4px;flex-wrap:wrap;align-items:center}
.events code{padding:2px 5px;background:#f4f5fa;border-radius:4px;font-size:11.5px;max-width:100%}
.events code+code::before{content:"→ ";color:var(--muted)}
.trace .check{display:inline-block;margin-top:5px;padding:1px 6px;border-radius:5px;font-size:12px;font-weight:500}
footer{font-size:12px;color:var(--muted);padding:0 3px}
@media(max-width:970px){
 main{padding:22px 16px}
 .metrics{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
 .lesson{grid-template-columns:minmax(0,1fr);gap:13px}
 .matrix th:first-child{width:22%}
}
@media(max-width:790px){
 main{padding:19px 12px 35px}
 h1{font-size:22px}
 .mark{width:32px;height:32px;border-radius:10px}
 .cover p{font-size:13px}
 .tags{gap:6px}
 .tags span,.stamp,.pill{font-size:11.5px}
 .stat{padding:12px}
 .ratio b{font-size:24px}
 .lesson,.section-head,.trace summary,.section-note{padding:15px}
 .flow{gap:4px}
 .flow dt{font-size:11.5px}
 .flow .arrow{font-size:14px}
 .flow b{font-size:17px}
 table,tbody,td,th{display:block;min-width:0;max-width:100%}
 thead{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
 tbody tr{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;padding:13px 15px;border-top:1px solid var(--line)}
 tbody tr>td,tbody tr>th{width:auto!important;border:none;padding:0!important}
 tbody th{grid-column:1/-1}
 tbody td::before{content:attr(data-label);display:block;color:var(--muted);font-size:11.5px;margin-bottom:4px}
 .rank{margin-top:3px}
 .matrix a{min-height:48px;padding:5px 3px}
 .oracle tbody tr{grid-template-columns:repeat(3,minmax(0,1fr));gap:6px}
 .oracle tbody td b,.oracle tbody td>span{font-size:11.5px}
 .trace tbody tr>td:last-child{grid-column:1/-1}
 .trace summary{gap:6px}
 .trace summary small{order:3;width:100%}
 .trace .check{margin-left:8px}
}
@media(max-width:365px){
 .metrics{gap:7px}
 .stat{padding:10px}
 .flow{align-items:stretch;flex-direction:column}
 .flow .arrow{line-height:10px;text-align:center;transform:rotate(90deg)}
 .flow>dl{display:flex;justify-content:space-between;align-items:center;padding:6px 12px}
}
@media print{
 body{background:#fff;font-size:12px}
 main{max-width:none;padding:0}
 .box{box-shadow:none}
 tr,.lesson,.stat,.trace summary{break-inside:avoid}
}"""


def _text(value: object) -> str:
    # Make directional overrides and invisible controls visible as text, not path syntax.
    text = "".join(
        f"\\u{ord(char):04x}"
        if (ord(char) < 32 or "\u202a" <= char <= "\u202e" or "\u2066" <= char <= "\u2069")
        else char
        for char in str(value)
    )
    return escape(text, quote=True)


def _count(value: int) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("计数必须为非负整数")
    return value


def _flag(value: bool) -> bool:
    if type(value) is not bool:
        raise ValueError("验收标记必须为布尔值")
    return value


def _head(columns: list[str]) -> str:
    return (
        "<thead><tr>"
        + "".join(f'<th scope="col">{name}</th>' for name in columns)
        + "</tr></thead>"
    )


def _metric(title: str, n: int | None, total: int, note: str) -> str:
    _count(total)
    if n is None:
        ratio = '<b class="na">未执行</b>'
        meter = ""
    else:
        _count(n)
        ratio = f"<b>{n}</b> / {total}"
        meter = (
            f'<progress aria-label="{title}" value="{n}" max="{total}"></progress>' if total else ""
        )
    return f'<dl class="box stat"><dt>{title}</dt><dd class="ratio">{ratio}</dd><dd><small>{note}</small>{meter}</dd></dl>'


def _summary(report: dict) -> str:
    s = report["summary"]
    count = _count(s["cases"])
    runs = _count(s["runs"])
    calls = _count(s["calls"])
    docker = sum(c["oracle"] is not None for c in report["cases"])
    adapter = report.get("adapter", "openai")
    protocol = {"openai": "OpenAI", "anthropic": "Anthropic"}.get(adapter, adapter)
    docker_label = f"{docker} / {count} 个案例" if docker else "未执行"
    passed = _flag(report["passed"])
    verdict = (
        '<span class="stamp good">✓ 本轮验收通过</span>'
        if passed
        else '<span class="stamp bad">! 本轮存在偏差</span>'
    )
    packages = (
        f"<span>自动评审 · 已核实 {_count(s['handoffs'])} 个交付包</span>"
        if "handoffs" in s
        else ""
    )
    cards = [
        _metric("场景符合预期", s["matched"], runs, f"{count} 个案例 · {calls} 次固定响应调用"),
        _metric("目标文件检索 · Top 3", s["retrieved_at_3"], count, "每个案例只统计一次"),
        _metric("二次修复成功", s["repaired"], count, "仅统计二次修复场景"),
        _metric(
            "隐藏测试拦截",
            s["semantic_misses"] if docker else None,
            docker,
            "近似错误补丁 · 按案例统计",
        ),
    ]
    return f"""
    <header class="cover">
      <div class="bar"><div class="brand"><span class="mark" aria-hidden="true"></span><h1>RepoMind · Agent 验收台</h1></div>{verdict}</div>
      <p>用固定 HTTP 响应检验检索、补丁生成与异常处理流程。没有模型推理，以下结果不代表模型准确率。</p>
      <div class="tags"><span>协议回归 · {_text(protocol)} 封装格式</span><span>Docker 行为验证 · {docker_label}</span>{packages}</div>
    </header>
    <div class="metrics">{"".join(cards)}</div>"""


def _lesson(report: dict) -> str:
    near = [r for c in report["cases"] for r in c["runs"] if r["scenario"] == "near_miss"]
    admitted = sum(r["status"] == "pending_review" and r["patch"] == "near_miss" for r in near)
    tested = any(c["oracle"] is not None for c in report["cases"])
    caught = report["summary"]["semantic_misses"] if tested else None
    if caught is None:
        outcome = "未执行"
        caption = "本轮未验证隐藏用例。静态检查可以发现格式或范围问题，但没有判断业务边界是否正确。"
    else:
        outcome = f"{_count(caught)} 个"
        caption = (
            "近似错误补丁可能通过静态检查，却在隐藏用例中暴露业务错误。自动评审与行为验证分别记录。"
        )
    return f"""
    <section class="box lesson" aria-label="近似错误验证">
      <div><h2>进入待评审，不等于行为正确</h2><p>{caption}</p></div>
      <div class="flow">
        <dl><dt>近似错误场景</dt><dd><b>{len(near)} 个</b></dd></dl><span class="arrow" aria-hidden="true">→</span>
        <dl><dt>静态检查后送审</dt><dd><b>{admitted} 个</b></dd></dl><span class="arrow" aria-hidden="true">→</span>
        <dl class="caught"><dt>隐藏测试拦截</dt><dd><b>{outcome}</b></dd></dl>
      </div>
    </section>"""


def _hidden(run: dict) -> str:
    val = run["hidden_passed"]
    return ("隐藏通过" if _flag(val) else "隐藏未通过") if val is not None else "未验证"


def _cell(run: dict | None, key: str) -> str:
    if run is None:
        return "<small>未记录</small>"
    matched = _flag(run["matched"])
    hidden = run["hidden_passed"]
    status = _text(_STATUS.get(run["status"], run["status"]))
    label = ("✓ " if matched else "! ") + status
    tone = "good" if matched else "bad"
    if matched and hidden is False:
        tone = "warn"
    note = _hidden(run) if hidden is not None else f"{_count(run['calls'])} 次调用"
    return f'<a class="{tone}" href="#{key}"><b>{label}</b><small>{note}</small></a>'


def _matrix(cases: list[dict]) -> str:
    rows = []
    for i, case in enumerate(cases, 1):
        rank = case["rank"]
        ranking = f"检索第 {_count(rank)} 位" if rank is not None else "检索未命中"
        row = f"""<tr><th scope="row"><span class="case-id">{i:02}</span>{_text(case["title"])}
            <code class="target">{_text(case["target"])}</code><small class="rank">{ranking}</small></th>"""
        by_name = {run["scenario"]: run for run in case["runs"]}
        if len(by_name) != len(case["runs"]) or by_name.keys() - _SCENARIOS.keys():
            raise ValueError("场景重复或未知")
        for j, (code, label) in enumerate(_SCENARIOS.items(), 1):
            cell = _cell(by_name.get(code), f"run-{i:02}-{j:02}")
            row += f'<td data-label="{label}">{cell}</td>'
        rows.append(row + "</tr>")
    head = _head(["案例与目标文件", *_SCENARIOS.values()])
    return f"""
    <section class="box" id="matrix">
      <div class="section-head"><div><h2>协议回归矩阵</h2>
      <p>✓ 表示符合预期，! 表示偏差。越界、异常响应与限流场景预期执行失败。点击单元格查看调用明细。</p></div>
      <span class="pill">{len(cases)} 个案例 × {len(_SCENARIOS)} 种场景</span></div>
      <table class="matrix" aria-label="协议回归矩阵">{head}<tbody>{"".join(rows)}</tbody></table>
      <p class="section-note">矩阵展示评审前的状态。验收脚本对直接生成、二次修复场景执行自动评审并核验交付包，对近似错误执行驳回；不代表人工验收。</p>
    </section>"""


def _oracle_cell(record: dict) -> str:
    visible, failed = _count(record["visible"]), _count(record["visible_failed"])
    hidden, missed = _count(record["hidden"]), _count(record["hidden_failed"])
    if failed > visible or missed > hidden:
        raise ValueError("失败数量超出测试总数")
    shown = f"可见 {visible - failed}/{visible}" if visible else "无可见用例"
    old = f"隐藏 {hidden - missed}/{hidden}" if hidden else "无隐藏用例"
    tone = "warn" if missed else ("good" if hidden else "muted")
    return f'<span>{shown}</span><b class="{tone}">{old}</b>'


def _docker(cases: list[dict]) -> str:
    rows = []
    executed = 0
    for i, case in enumerate(cases, 1):
        oracle = case["oracle"]
        row = f'<tr><th scope="row"><span class="case-id">{i:02}</span>{_text(case["title"])}</th>'
        if oracle is not None:
            executed += 1
        for code, label in _ORACLES.items():
            cell = _oracle_cell(oracle[code]) if oracle is not None else "<small>未执行</small>"
            row += f'<td data-label="{label}">{cell}</td>'
        rows.append(row + "</tr>")
    if not executed:
        return """
        <section class="box"><div class="section-head"><div><h2>Docker 行为验证</h2>
        <p>本轮未运行容器测试。协议回归结果不能证明可见或隐藏测试通过。</p></div>
        <span class="pill muted">未执行</span></div></section>"""
    head = _head(["案例", *_ORACLES.values()])
    return f"""
    <section class="box">
      <div class="section-head"><div><h2>Docker 行为验证</h2>
      <p>按相同用例对照三种版本，数字表示通过数 / 用例总数。可见测试通过时，仍要核对隐藏测试。</p></div>
      <span class="pill">已执行 {executed} / {len(cases)} 个案例</span></div>
      <table class="oracle" aria-label="行为验证对照">{head}<tbody>{"".join(rows)}</tbody></table>
    </section>"""


def _trace_row(run: dict, i: int) -> str:
    scenario = run["scenario"]
    j = tuple(_SCENARIOS).index(scenario) + 1
    expected = (
        '<span class="check good">符合预期</span>'
        if _flag(run["matched"])
        else '<span class="check bad">存在偏差</span>'
    )
    status = _text(_STATUS.get(run["status"], run["status"]))
    patch = _text(_PATCH.get(run["patch"], run["patch"]))
    diagnostic = _text(run["diagnosis"] or "—")
    issues = "".join(f'<code class="bad">{_text(item)}</code>' for item in run.get("issues", []))
    events = "".join(f"<code>{_text(item)}</code>" for item in run["events"]) or "—"
    return f"""
      <tr id="run-{i:02}-{j:02}">
        <th scope="row">{_SCENARIOS[scenario]}<br>{expected}</th>
        <td data-label="状态与诊断">{status}<code>{diagnostic}</code>{issues}</td>
        <td data-label="补丁与隐藏用例">{patch}<code>{_hidden(run)}</code></td>
        <td data-label="调用次数">{_count(run["calls"])}</td>
        <td data-label="事件序列"><div class="events">{events}</div></td>
      </tr>"""


def _traces(cases: list[dict]) -> str:
    details = []
    head = _head(["场景", "状态与诊断", "补丁与隐藏用例", "调用次数", "事件序列"])
    for i, case in enumerate(cases, 1):
        title, slug = _text(case["title"]), _text(case["slug"])
        rows = "".join(_trace_row(run, i) for run in case["runs"])
        details.append(f"""
        <details class="trace">
          <summary><strong><span class="case-id">{i:02}　</span>{title}</strong><small><code>{slug}</code></small></summary>
          <table aria-label="{title}验收明细">{head}<tbody>{rows}</tbody></table>
        </details>""")
    return f"""
    <section class="box">
      <div class="section-head"><div><h2>调用明细</h2><p>展开案例查看固定响应调用次数、诊断码和事件顺序。</p></div>
      <a href="#matrix">返回矩阵 ↑</a></div>
      {"".join(details).lstrip()}
    </section>"""


def render(report: dict) -> str:
    """Render untrusted fixture data as an offline HTML document without executing it."""
    if report.get("schema") != 1 or report.get("mode") != "fixture":
        raise ValueError("仅支持 schema 1 的固定响应协议报告")
    cases = report["cases"]
    digest = _text(str(report.get("dataset_sha256", ""))[:16])
    identity = f"<span>用例版本 · <code>{digest}</code></span>" if digest else ""
    style_hash = base64.b64encode(hashlib.sha256(_STYLE.encode("utf-8")).digest()).decode("ascii")
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'sha256-{style_hash}'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>RepoMind · Agent 验收台</title>
<style>{_STYLE}</style>
</head>
<body>
<main>
{_summary(report)}
{_lesson(report)}
{_matrix(cases)}
{_docker(cases)}
{_traces(cases)}
<footer><span>RepoMind · Agent 验收台</span>{identity}<span>离线报告 · Fixture / v1</span></footer>
</main>
</body>
</html>
"""
