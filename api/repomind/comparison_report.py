"""A reproducible, offline review artifact derived entirely from comparison metadata."""

from __future__ import annotations

import html
import io
import json
import re
import zipfile
from collections import Counter
from collections.abc import Iterator

from .impact import Impact

_KINDS = {"modified": "修改", "added": "新增", "deleted": "删除", "renamed": "重命名"}
_LABELS = {**_KINDS, "unchanged": "未变"}
_SIDES = (("base", "before", "基线"), ("head", "after", "目标"))
_CAVEATS = (
    "仅比较两个快照中已索引的文件。重命名是内容匹配结果，不是 Git 历史记录。",
    "引用链按「引用方 → 被引用文件」显示。静态导入分析可能遗漏动态加载或未解析的依赖。",
    "候选测试不代表覆盖率或测试已执行。请在目标仓库核对路径并运行完整 CI。",
)
_IDENTICAL = "两个快照中的已索引文件相同。"
_LIMIT = 8
_CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f\u061c\u200b-\u200f\u2028-\u202e\u2066-\u2069\ufeff]")

# The machine-readable file contains the full result. Fail closed if the API starts
# returning source, diffs or extra properties, including inside an import witness.
_SNAPSHOT = {"id": str, "name": str, "revision": str}
_IMPACT = {
    "roots": [str],
    "tests": [str],
    "unsupported": [str],
    "affected": [{"path": str, "distance": int, "chain": [str], "is_test": bool}],
    "dependencies": [{"source": str, "target": str}],
}
_SCHEMA = {
    "base": _SNAPSHOT,
    "head": _SNAPSHOT,
    "counts": dict.fromkeys(_LABELS, int),
    "changes": [
        {
            "kind": str,
            "path": str,
            "old_path": (str, type(None)),
            "old_lines": int,
            "new_lines": int,
        }
    ],
    "before": (_IMPACT, type(None)),
    "after": (_IMPACT, type(None)),
    "tests": [str],
}


def _matches(value, shape) -> bool:
    if isinstance(shape, dict):
        return (
            isinstance(value, dict)
            and value.keys() == shape.keys()
            and all(_matches(value[k], v) for k, v in shape.items())
        )
    if isinstance(shape, list):
        return isinstance(value, list) and all(_matches(item, shape[0]) for item in value)
    if isinstance(shape, tuple):
        return any(_matches(value, option) for option in shape)
    return type(value) is shape and (shape is not int or value >= 0)


def _validate(result: dict) -> None:
    if not _matches(result, _SCHEMA):
        raise ValueError("快照对比报告仅接受约定的元数据字段")
    counts = Counter(change["kind"] for change in result["changes"])
    if any(
        change["kind"] not in _KINDS
        or (change["kind"] == "renamed") != (change["old_path"] is not None)
        for change in result["changes"]
    ) or any(result["counts"][kind] != counts[kind] for kind in _KINDS):
        raise ValueError("快照变更分类与统计不一致")


def _visible(text: str) -> str:
    # JSON remains byte-faithful to the data. Controls cannot spoof layout/direction.
    return _CONTROLS.sub(lambda m: f"\\u{ord(m[0]):04x}", text)


def _h(text: str) -> str:
    return html.escape(_visible(text), quote=True)


def _md(text: str) -> str:
    # Code spans neutralize autolinks, mentions and images. Keep the span and
    # table boundaries intact even if a name contains backticks, pipes or newlines.
    text = _visible(text)
    for ch in "`|<>":
        text = text.replace(ch, f"\\u{ord(ch):04x}")
    return f"`{text}`"


def _sizes(change: dict) -> tuple[str, str]:
    return (
        "—" if change["kind"] == "added" else str(change["old_lines"]),
        "—" if change["kind"] == "deleted" else str(change["new_lines"]),
    )


def _impact_summary(impact: Impact) -> str:
    direct = sum(row["distance"] == 1 for row in impact["affected"])
    indirect = len(impact["affected"]) - direct
    return f"直接引用方 {direct} · 间接引用方 {indirect} · 候选测试 {len(impact['tests'])}"


def _witnesses(impact: Impact) -> list[str]:
    rows = []
    for item in impact["affected"][:_LIMIT]:
        chain = item["chain"]
        if len(chain) > 5:
            chain = [*chain[:2], "…", *chain[-2:]]
        rows.append(" → ".join(chain))
    return rows


def _candidates(result: dict) -> Iterator[tuple[str, str]]:
    """Identify which dependency graph recommended a test, not whether it exists."""
    sides = {label: set(result[key]["tests"]) if result[key] else set() for _, key, label in _SIDES}
    for path in result["tests"]:
        matched = [label for label, names in sides.items() if path in names]
        yield ("两侧" if len(matched) == 2 else next(iter(matched), "待核对")), path


def _markdown(result: dict) -> str:
    rows = ["# RepoMind · 快照对比报告", "", "## 快照", ""]
    for key, _, label in _SIDES:
        item = result[key]
        rows.append(
            f"- {label}：{_md(item['name'])} · ID {_md(item['id'])} · 版本 {_md(item['revision'])}"
        )
    stats = " · ".join(f"{title} {result['counts'][key]}" for key, title in _LABELS.items())
    rows += ["", "## 变更文件", "", stats, ""]
    if result["changes"]:
        rows += [
            "行数指文件总行数，不是增删行数。破折号表示该侧无此文件。",
            "",
            "| 类型 | 文件路径 | 基线行数 | 目标行数 |",
            "| --- | --- | ---: | ---: |",
        ]
        for change in result["changes"]:
            left, right = _sizes(change)
            name = _md(change["path"])
            if change["old_path"] is not None:
                name = _md(change["old_path"]) + " → " + name
            rows.append(f"| {_KINDS[change['kind']]} | {name} | {left} | {right} |")
    else:
        rows.append(_IDENTICAL)
    rows += ["", "## 候选测试", ""]
    rows.extend(f"- {origin}推荐：{_md(path)}" for origin, path in _candidates(result))
    if not result["tests"]:
        rows.append("未定位到候选测试。")
    rows += ["", "## 静态影响", ""]
    for _, key, label in _SIDES:
        impact = result[key]
        rows += [f"### {label}", ""]
        if impact is None:
            rows += ["此侧没有变更文件。", ""]
            continue
        rows += [_impact_summary(impact), ""]
        if impact["unsupported"]:
            rows += ["未覆盖导入解析：" + "、".join(map(_md, impact["unsupported"])), ""]
        rows += ["- " + _md(witness) for witness in _witnesses(impact)]
        rows.append("")
    rows += [
        f"每侧最多列出 {_LIMIT} 条引用链，完整路径和直接依赖见 `comparison.json`。",
        "",
        "## 复核说明",
        "",
        *("- " + item for item in _CAVEATS),
    ]
    return "\n".join(rows) + "\n"


_STYLE = """
*{box-sizing:border-box}
:root{--ink:#151a29;--sub:#5f6a80;--rule:#e1e5ef;--accent:#4146d5}
body{margin:0;background:#f6f7fb;color:var(--ink);font:14px/1.6 "Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
main{max-width:1050px;margin:auto;padding:0 24px 40px;overflow-wrap:anywhere}
header,.heading,.brand,.stats,.pair{display:flex;align-items:center;gap:12px}
header,.heading{justify-content:space-between;flex-wrap:wrap}
header{padding:23px 0;font-size:13px;color:var(--sub)}
.brand{font-weight:700;font-size:19px;letter-spacing:-.5px;color:var(--ink);gap:9px}
.mark{display:grid;place-items:center;width:31px;height:31px;border-radius:10px;background:linear-gradient(145deg,#6975ff,#363ada)}
.mark:before,.mark:after{grid-area:1/1;width:100%;height:100%;content:"";background:white;clip-path:polygon(47% 19%,17% 37%,17% 63%,47% 81%,47% 53%,33% 45%,33% 61%,26% 57%,26% 43%,47% 31%)}
.mark:after{transform:scaleX(-1);background:#dadcff}
section{background:white;border:1px solid var(--rule);border-radius:14px;margin:0 0 18px}
.overview{padding:24px 26px}
h1,h2,h3,p,dl,dd{margin:0}
h1{font-size:25px;line-height:1.3;letter-spacing:.01em}
h2{font-size:17px}h3{font-size:15px}
code{font:13px/1.6 Consolas,"Liberation Mono",monospace;word-break:break-word}
small,footer,.note,.hint,dt{font-size:13px;color:var(--sub)}
.pair{margin:19px 0;align-items:start;gap:16px}
article{flex:1;min-width:0}
article b{font-size:17px;margin-left:9px}
.arrow{align-self:center;color:#757f98;font-size:21px}
summary{cursor:pointer;color:var(--accent);padding:3px 0;width:fit-content;max-width:100%}
summary:hover,summary:focus-visible{text-decoration:underline}
details p{margin-top:5px}
.stats{gap:0;border-top:1px solid var(--rule);padding-top:17px}
.stats div{flex:1;text-align:center;border-right:1px solid var(--rule)}
.stats div:first-child{text-align:left}.stats div:last-child{border:0}
dd{font-size:24px;line-height:1.3;font-weight:650;font-variant-numeric:tabular-nums}
.modified{--hue:#4146d5;--soft:#eeefff}
.added{--hue:#0b7450;--soft:#e1f7ec}
.deleted{--hue:#bc3445;--soft:#ffebee}
.renamed{--hue:#88500c;--soft:#fff1d6}
dt:before{display:inline-block;content:"";margin-right:7px;border-radius:50%;width:8px;height:8px;background:var(--hue,#abb4c7)}
.heading{padding:16px 24px;gap:3px}
h2 span{margin-left:8px;font:600 13px/1 Consolas,monospace;color:var(--sub)}
table{border-collapse:collapse;table-layout:fixed;width:100%;text-align:left}
th,td{padding:12px 8px;border-top:1px solid var(--rule)}
th{font-size:13px;color:var(--sub);background:#f8f9fc;font-weight:500}
th:first-child,td:first-child{width:101px;padding-left:24px}
th:nth-child(n+3),td:nth-child(n+3){width:80px;text-align:right;font-variant-numeric:tabular-nums}
th:last-child,td:last-child{width:96px;padding-right:24px}
.tag{font-size:12px;line-height:1.8;display:inline-block;color:var(--hue);background:var(--soft);padding:1px 9px;border-radius:6px;font-weight:600}
.note,.tests,.evidence{padding:0 24px 19px}
.tests{display:flex;flex-wrap:wrap;gap:8px}
.tests span{padding:4px 9px;border:1px solid var(--rule);border-radius:6px;min-width:0}
.tests small{font-size:12px;margin-right:9px}
.evidence{display:grid;grid-template-columns:1fr 1fr;gap:16px}
.evidence article{padding:16px;background:#f8f9fc;border-radius:9px}
.evidence p{margin:6px 0;font-size:13px}
.warning{color:#88500c}
ol,ul{margin:6px 0 0;padding-left:19px}
li+li{margin-top:5px}
footer{padding:4px}
@media(max-width:660px){
main{padding:0 11px 20px}header{padding:15px 4px}
.overview{padding:17px 14px}h1{font-size:21px}
.pair,.evidence{display:grid;grid-template-columns:minmax(0,1fr);gap:10px}
.arrow{display:none}.stats div:first-child{text-align:center}
dt:before{display:none}dd{font-size:20px}
.heading{padding:13px 14px;align-items:baseline}
.note,.tests,.evidence{padding:0 14px 15px}
th,td{padding:10px 4px;font-size:12px}
th:first-child,td:first-child{width:69px;padding-left:10px}
th:nth-child(n+3),td:nth-child(n+3){width:42px}
th:last-child,td:last-child{width:48px;padding-right:10px}
.tag{padding:1px 6px}code{font-size:12px}
}
@media print{
body{background:white}main{padding:0}header{padding:0 0 12px}
tr,article,footer,.overview{break-inside:avoid}
section{border-radius:0}h2,.heading{break-after:avoid}
}
"""


def _snapshot(item: dict, label: str) -> str:
    revision = item["revision"]
    short = revision[:12] + ("…" if len(revision) > 12 else "")
    return (
        f"<article><small>{label}</small><b><bdi>{_h(item['name'])}</bdi></b>"
        f"<details><summary>版本 <code>{_h(short)}</code></summary>"
        f"<p>快照 ID　<code>{_h(item['id'])}</code></p>"
        f"<p>完整版本　<code>{_h(revision)}</code></p></details></article>"
    )


def _changes(rows: list[dict]) -> str:
    if not rows:
        return f'<p class="note">{_IDENTICAL}</p>'
    table = [
        "<table><thead><tr><th>类型</th><th>文件路径</th><th>基线</th><th>目标</th></tr></thead><tbody>"
    ]
    for change in rows:
        kind = change["kind"]  # _validate restricts this to four literal CSS class names.
        left, right = _sizes(change)
        name = f"<code>{_h(change['path'])}</code>"
        if change["old_path"] is not None:
            name = f'<span class="hint"><code>{_h(change["old_path"])}</code> → </span>' + name
        table.append(
            f'<tr><td><span class="tag {kind}">{_KINDS[kind]}</span></td>'
            f"<td>{name}</td><td>{left}</td><td>{right}</td></tr>"
        )
    return "".join(table) + "</tbody></table>"


def _panel(impact: Impact | None, label: str) -> str:
    panel = [f"<article><h3>{label}</h3>"]
    if impact is None:
        panel.append('<p class="hint">此侧没有变更文件。</p>')
    else:
        panel.append(f"<p>{_impact_summary(impact)}</p>")
        if impact["unsupported"]:
            paths = "、".join(_h(path) for path in impact["unsupported"])
            panel.append(f'<p class="warning">未覆盖导入解析：<code>{paths}</code></p>')
        for title, count, items in (
            ("最短引用链", len(impact["affected"]), _witnesses(impact)),
            (
                "直接依赖",
                len(impact["dependencies"]),
                [f"{row['source']} → {row['target']}" for row in impact["dependencies"][:_LIMIT]],
            ),
        ):
            if not count:
                continue
            panel.append(f"<details><summary>{title} · {count}</summary><ol>")
            panel.extend(f"<li><code>{_h(item)}</code></li>" for item in items)
            panel.append("</ol></details>")
    return "".join(panel) + "</article>"


def _html(result: dict) -> str:
    pair = '<span class="arrow" aria-hidden="true">→</span>'.join(
        _snapshot(result[key], label) for key, _, label in _SIDES
    )
    stats = "".join(
        f'<div class="{kind}"><dt>{label}</dt><dd>{result["counts"][kind]}</dd></div>'
        for kind, label in _LABELS.items()
    )
    tests = "".join(
        f"<span><small>{origin}</small><code>{_h(path)}</code></span>"
        for origin, path in _candidates(result)
    )
    panels = "".join(_panel(result[key], label) for _, key, label in _SIDES)
    notes = "".join(f"<li>{note}</li>" for note in _CAVEATS)
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>RepoMind · 快照对比报告</title>
<style>{_STYLE}</style>
</head>
<body><main>
<header><div class="brand"><span class="mark" aria-hidden="true"></span>RepoMind</div>离线评审 · 静态分析</header>
<section class="overview">
<h1>快照对比报告</h1>
<div class="pair">{pair}</div>
<dl class="stats">{stats}</dl>
</section>
<section>
<div class="heading"><h2>变更文件<span>{len(result["changes"])}</span></h2>
<small>对比的是文件总行数，而非增删行数。— 表示该侧无此文件。</small></div>
{_changes(result["changes"])}
</section>
<section>
<div class="heading"><h2>候选测试<span>{len(result["tests"])}</span></h2>
<small>标签表示推荐来源，未运行测试</small></div>
<div class="tests">{tests or "未定位到候选测试。"}</div>
</section>
<section>
<div class="heading"><h2>静态影响</h2><small>引用方 → 被引用文件</small></div>
<div class="evidence">{panels}</div>
<p class="note">每类最多列出 {_LIMIT} 条，完整路径和依赖见 <code>comparison.json</code>。</p>
</section>
<footer><strong>复核说明</strong><ul>{notes}</ul></footer>
</main></body></html>
"""


def pack(result: dict) -> bytes:
    """Serialize one comparison. No timestamps, code payloads or dynamic member names."""
    _validate(result)
    contents = {
        "REPORT.html": _html(result),
        "REPORT.md": _markdown(result),
        "comparison.json": json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
    }
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w") as archive:
        for name, text in contents.items():
            meta = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            meta.create_system = 3
            meta.external_attr = 0o100644 << 16
            archive.writestr(meta, text.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
    return target.getvalue()
