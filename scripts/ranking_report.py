"""Render the two synthetic retrieval benchmarks as a deterministic standalone HTML document."""

from __future__ import annotations

import base64
import hashlib
import html
import re
from collections import Counter

_SUITES = {"v1": "冻结集 v1", "challenge": "挑战集"}
_RUNS = {"body": "正文", "lexical": "词项增强", "full": "完整方案"}
_METRICS = (
    ("hit@1", "Hit@1", "首位命中率"),
    ("recall@3", "Recall@3", "前三召回率"),
    ("mrr@8", "MRR@8", "平均倒数排名"),
)
_PAIRS = (("body", "lexical", "词项"), ("lexical", "full", "依赖图"), ("body", "full", "整体"))
_CHANGES = {"up": "提升", "down": "退化", "mixed": "取舍", "flat": "持平"}
_INVISIBLE = re.compile(r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def _text(value: str) -> str:
    return html.escape(_INVISIBLE.sub("\ufffd", value))


def _score(value: float) -> float:
    if type(value) not in (int, float) or not 0 <= value <= 1:
        raise ValueError("指标必须为 0 到 1 之间的有限数值")
    return float(value)


def _count(value: int) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("项目数与问题数必须为非负整数")
    return value


def _format(value: float, metric: str) -> str:
    return f"{value:.3f}" if metric.endswith("@8") else f"{value:.2%}"


def _delta(before: float, after: float, metric: str) -> str:
    # All labels show percentage points for rates, absolute increments for MRR.
    difference = after - before
    value = round(difference, 3) if metric.endswith("@8") else round(100 * difference, 2)
    if not value:
        return '<span class="flat">持平</span>'
    label = f"{value:+.3f}" if metric.endswith("@8") else f"{value:+.2f} pp"
    return f'<span class="{"up" if value > 0 else "down"}">{label}</span>'


def _change(case: dict, before: str, after: str) -> str:
    runs = case["runs"]
    differences = [
        _score(runs[after][metric]) - _score(runs[before][metric])
        for metric in ("recall@3", "rr@8")
    ]
    if min(differences) < 0 < max(differences):
        return "mixed"
    if min(differences) < 0:
        return "down"
    return "up" if max(differences) > 0 else "flat"


def _metrics(metrics: dict) -> str:
    cards = []
    for key, label, title in _METRICS:
        values = {name: _score(metrics[name][key]) for name in _RUNS}
        rows = "".join(
            f'<div class="bar {name}"><span>{_RUNS[name]}</span>'
            f'<meter aria-hidden="true" min="0" max="1" value="{value}"></meter>'
            f"<b>{_format(value, key)}</b></div>"
            for name, value in values.items()
        )
        notes = "".join(
            f"<div>{feature}增量 {_delta(values[a], values[b], key)}</div>"
            for a, b, feature in _PAIRS
        )
        cards.append(
            f"<article><h3>{label} <small>{title}</small></h3>{rows}"
            f'<div class="deltas">{notes}</div></article>'
        )
    return '<div class="metrics">' + "".join(cards) + "</div>"


def _summary(cases: list[dict]) -> str:
    rows = []
    for a, b, feature in _PAIRS:
        counts = Counter(_change(case, a, b) for case in cases)
        cells = "".join(
            f'<span class="{state}">{title} <b>{counts[state]}</b></span>'
            for state, title in _CHANGES.items()
        )
        rows.append(
            f'<div class="comparison"><strong>{feature}</strong>'
            f"<small>{_RUNS[a]} → {_RUNS[b]}</small><div>{cells}</div></div>"
        )
    return (
        '<div class="change-summary"><h3>逐题变化 <small>单位：题</small></h3>'
        + "".join(rows)
        + "<p>比较每题的 Recall@3 与 RR@8。至少一项变好、另一项不变差记为提升；"
        "反之为退化。一升一降记为取舍，两项不变记为持平，文件顺序仍可能不同。</p></div>"
    )


def _ranking(key: str, run: dict, targets: set[str]) -> str:
    stats = "".join(
        f"<div><dt>{metric}</dt><dd>{_format(_score(run[metric.lower()]), metric)}</dd></div>"
        for metric in ("Hit@1", "Recall@3", "RR@8")
    )
    paths = []
    for position, path in enumerate(run["retrieved"][:8], 1):
        hit = path in targets
        mark = '<b aria-label="命中目标">✓</b>' if hit else ""
        paths.append(
            f'<li class="{"hit" if hit else "other"}"><span>{position}</span>'
            f"<code>{_text(path)}</code>{mark}</li>"
        )
    body = f"<ol>{''.join(paths)}</ol>" if paths else "<p>未检索到文件</p>"
    return f'<article class="ranking {key}"><h4>{_RUNS[key]}</h4><dl>{stats}</dl>{body}</article>'


def _case(case: dict, number: int) -> str:
    targets = "".join(f"<code>{_text(path)}</code>" for path in case["targets"])
    target_set = set(case["targets"])
    changes = []
    for a, b, feature in _PAIRS:
        state = _change(case, a, b)
        changes.append(f'<span class="{state}">{feature} · {_CHANGES[state]}</span>')
    rankings = "".join(_ranking(key, case["runs"][key], target_set) for key in _RUNS)
    return (
        '<details class="case"><summary>'
        f'<span class="case-project"><b>{number:02d}</b> {_text(case["project"])}</span>'
        f'<strong>{_text(case["query"])}</strong><span class="changes">{"".join(changes)}</span>'
        f'</summary><div class="answers"><div class="targets">标注目标 {targets}</div>'
        f'<div class="rankings">{rankings}</div></div></details>'
    )


def _suite(name: str, suite: dict) -> str:
    cases = suite["cases"]
    projects, queries = _count(suite["projects"]), _count(suite["queries"])
    if queries != len(cases):
        raise ValueError("问题数与逐题结果不一致")
    details = "".join(_case(case, i) for i, case in enumerate(cases, 1))
    return (
        f'<section id="{name}"><div class="heading"><h2>{_SUITES[name]}</h2>'
        f"<span>{projects} 个合成项目　/　{queries} 道问题</span></div>"
        + _metrics(suite["metrics"])
        + _summary(cases)
        + '<div class="cases"><h3>逐题核对 <small>展开查看三路排名，✓ 表示命中目标</small></h3>'
        + (details or "<p>暂无题目</p>")
        + "</div></section>"
    )


_METHOD = """
<section id="methodology">
<h2>计分与局限</h2>
<div class="method">
<article><h3>三路对照</h3>
<p><b>正文</b>：纯正文 BM25，数字低权；不扩词，无字段奖励、折扣或依赖图。</p>
<p><b>词项增强</b>：启用词典扩展、字段评分、折扣与精确匹配奖励，不使用图。</p>
<p><b>完整方案</b>：在词项增强上加入一跳依赖图。三路都采用前四文件多样化策略。</p>
</article>
<article><h3>先去重，再计分</h3>
<p>取前 20 个检索片段，按文件路径保留首次出现的位置，最多取前 8 个文件。</p>
<p><b>Hit@1</b> 看首位是否命中任一目标；<b>Recall@3</b> 是前三位覆盖的目标数除以目标总数。
<b>RR@8</b> 是首次命中名次的倒数，未命中记 0。</p>
<p>每题等权取平均，RR@8 的平均值记为 MRR@8。pp 表示百分点，MRR 增量为绝对差。增量使用未舍入的原值计算。</p>
</article>
<article><h3>如何解读</h3>
<p>词项增量比较正文与词项增强，不能归因于某一条规则；依赖图增量比较词项增强与完整方案。
整体增量比较正文与完整方案。</p>
<p>冻结集与新挑战集分别统计。合成项目规模小，标注可能遗漏其他合理路径，未做统计显著性检验。</p>
<p>只评估文件排序，不衡量代码生成质量、任务成功率或线上表现。</p>
</article>
</div>
</section>
"""

_CSS = """
:root{color-scheme:light;--ink:#192038;--muted:#5a647c;--line:#dee3f0;--violet:#5344cb}
*{box-sizing:border-box}
body{margin:0;background:#f7f8fc;color:var(--ink);font:15px/1.6 system-ui,"Microsoft YaHei",sans-serif;
font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
main{width:min(1192px,92%);margin:auto;padding:0 0 56px}
nav,.brand,.heading,.hero,.intro div,.comparison,.comparison div,.deltas div,.targets,
.changes,.case-project{display:flex;align-items:center;gap:12px}
nav{min-height:74px;gap:24px;border-bottom:1px solid var(--line);flex-wrap:wrap}
a{color:var(--violet);text-decoration:none;font-size:14px;font-weight:600}
a:hover{text-decoration:underline}
:focus-visible{outline:3px solid #7e75ee;outline-offset:3px}
.brand{font-size:20px;letter-spacing:-.5px;margin-right:auto}
.brand i{background:var(--violet);padding:8px;border-radius:10px}
.brand i:before{content:"";display:block;width:18px;height:18px;
background:linear-gradient(90deg,white 22%,transparent 22% 39%,white 39% 61%,transparent 61% 78%,white 78%);
clip-path:polygon(0 48%,39% 48%,39% 0,61% 0,61% 28%,100% 28%,100% 100%,0 100%)}
.hero{justify-content:space-between;gap:32px;padding:38px 0 16px}
.eyebrow{color:var(--violet);font-weight:700;letter-spacing:2px;font-size:12px}
h1,h2,h3,h4,p,dl,dd,ol{margin:0}
h1{font-size:clamp(32px,4vw,48px);letter-spacing:-1px;line-height:1.28;margin:7px 0 10px}
p,.heading span,small,.case-project,dt,.targets{color:var(--muted)}
p{line-height:1.8}
.hero p{max-width:40em}
.intro{flex:0 0 355px;border:1px solid #d3cdf7;background:linear-gradient(120deg,#eeebff,#f4f4ff);
padding:15px 20px;border-radius:16px}
.intro div{justify-content:space-between;padding-top:6px;font-weight:600}
.intro b{font-size:20px;color:var(--violet);margin-left:auto}
small,.heading span{font-size:13px;font-weight:500;letter-spacing:0}
section{padding-top:40px}
.heading{justify-content:space-between;flex-wrap:wrap}
h2{font-size:25px;line-height:1.25}
h3{font-size:18px;line-height:1.45;margin-bottom:14px}
h3 small{margin-left:6px}
.metrics,.rankings,.method{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px}
.metrics,.method{margin-top:18px}
article,.change-summary,.cases{background:white;border:1px solid var(--line);border-radius:16px;padding:20px}
.body{--bar:#818eac}
.lexical{--bar:#13857d}
.full{--bar:var(--violet)}
.bar{display:grid;grid-template-columns:4.2em minmax(0,1fr) 5.2em;align-items:center;
gap:8px;font-size:14px;padding:4px 0}
.bar.full{color:var(--violet);font-weight:700}
.bar b{text-align:right;font-size:16px}
meter{appearance:none;width:100%;height:10px;border:0;border-radius:8px;background:#edf0f8;overflow:hidden}
meter::-webkit-meter-bar{border:none;background:#edf0f8;border-radius:8px;height:10px}
meter::-webkit-meter-optimum-value{background:var(--bar);border-radius:8px}
meter::-moz-meter-bar{background:var(--bar);border-radius:8px}
.deltas{margin-top:14px;padding-top:10px;border-top:1px solid var(--line)}
.deltas div{justify-content:space-between;color:var(--muted);font-size:13px;padding:2px 0}
.deltas span,.changes span,.comparison div span{font-size:13px;font-weight:600;padding:2px 8px;border-radius:6px}
.up{color:#086650;background:#e3f7ee}
.down{color:#ae2842;background:#ffebef}
.mixed{color:#854d04;background:#fff2d5}
.flat{color:#535d74;background:#eff2f8}
.change-summary,.cases{margin-top:16px}
.comparison{padding:6px 0}
.comparison strong{width:4em}
.comparison div{margin-left:auto;display:grid;grid-template-columns:repeat(4,minmax(74px,1fr));text-align:center}
.change-summary p{font-size:13px;margin-top:10px}
summary{list-style:none;cursor:pointer;display:grid;
grid-template-columns:minmax(115px,1fr) 3fr auto 22px;align-items:center;gap:15px;padding:15px 0}
summary::-webkit-details-marker{display:none}
summary:hover strong,details[open] summary strong{color:var(--violet)}
summary:after{content:"+";font-size:20px;line-height:22px;text-align:center;
border-radius:6px;background:#efedff;color:var(--violet)}
details[open] summary:after{content:"−"}
.case{border-top:1px solid var(--line)}
.case-project{font-size:13px}
.case-project b{color:var(--violet)}
.changes{gap:6px;flex-wrap:wrap}
.answers{padding:4px 0 20px}
.targets{flex-wrap:wrap;font-size:14px;margin-bottom:12px;gap:6px}
code{font:13px/1.65 ui-monospace,Consolas,monospace;unicode-bidi:isolate}
.targets code{background:#eeebff;color:#41379c;padding:2px 6px;border-radius:5px}
.ranking{padding:14px;border-radius:12px}
h4{border-left:4px solid var(--bar);padding-left:9px}
dl{display:grid;grid-template-columns:repeat(3,1fr);margin:10px 0;text-align:center;font-size:13px}
dd{font-weight:700}
ol{list-style:none;padding:0}
li{display:grid;grid-template-columns:1.3em minmax(0,1fr) 1em;gap:3px;padding:5px 6px;align-items:start}
li span{color:var(--muted);font-size:13px}
.hit{border-radius:6px;color:#086650;background:#e3f7ee}
.method p{font-size:14px;margin-top:8px}
@media(max-width:1000px){
.metrics,.rankings,.method{gap:10px}article{padding:14px}
summary{grid-template-columns:minmax(0,1fr) 22px;gap:7px}
summary:after{grid-area:1/2}
summary strong,.changes{grid-column:1/-1}
.intro{flex-basis:305px}
}
@media(max-width:850px){
.hero{display:block;padding:24px 0 0}
.intro{margin-top:18px}
.metrics,.rankings,.method{grid-template-columns:1fr}
section{padding-top:30px}
.comparison{flex-wrap:wrap;gap:6px}
.comparison div{width:100%;gap:5px;grid-template-columns:repeat(4,minmax(0,1fr))}
.comparison div span{padding:3px 1px}
}
@media(max-width:550px){
main{width:92%}
nav{gap:12px;padding:14px 0}
.brand{width:100%}
.heading{gap:6px}
.change-summary,.cases,.intro{padding:14px}
.changes span{font-size:12px;padding:3px 5px}
h3 small{display:block;margin:3px 0 0}
.intro div{gap:6px}
}
@media print{main{width:100%}nav a{display:none}article,.comparison,.case{break-inside:avoid}}
"""


def render(data: dict) -> str:
    """No JavaScript, timestamps, URLs or external assets. Only known report fields are used."""
    suites = {}
    for suite in data["suites"]:
        name = suite["name"]
        if name not in _SUITES or name in suites:
            raise ValueError("基准名称未知或重复")
        suites[name] = suite
    if not suites:
        raise ValueError("没有可展示的基准")

    links, overview, sections = [], [], []
    for name, label in _SUITES.items():
        if name not in suites:
            continue
        links.append(f'<a href="#{name}">{label}</a>')
        sections.append(_suite(name, suites[name]))
        metrics = suites[name]["metrics"]
        before = _score(metrics["body"]["recall@3"])
        after = _score(metrics["full"]["recall@3"])
        overview.append(f"<div>{label}<b>{after:.2%}</b>{_delta(before, after, 'recall@3')}</div>")
    css_hash = base64.b64encode(hashlib.sha256(_CSS.encode()).digest()).decode()
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'none';
style-src 'sha256-{css_hash}'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>RepoMind · 检索消融对照</title><style>{_CSS}</style></head>
<body><main id="top">
<nav aria-label="报告目录"><strong class="brand"><i aria-hidden="true"></i>RepoMind</strong>
{"".join(links)}<a href="#methodology">计分与局限</a></nav>
<header class="hero"><div>
<span class="eyebrow">离线评测　 /　 文件检索</span>
<h1>检索消融对照</h1>
<p>同一问题、同一组目标文件，比较正文检索、词项增强和加入依赖图后的排序。
两套合成基准独立计分，不代表线上精度。</p></div>
<aside class="intro"><small>完整方案 Recall@3　/　相对正文增量</small>
{"".join(overview)}</aside></header>
{"".join(sections)}{_METHOD}
<p><a href="#top">返回顶部 ↑</a></p>
</main></body></html>"""
