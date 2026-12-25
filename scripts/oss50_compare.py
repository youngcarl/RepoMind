"""Compare two frozen OSS50 first runs, with a separate look at the old retry cohort."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import zipfile
from collections import Counter
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import oss50_report as report  # noqa: E402

PROFILE = "grounded-v2"
LABELS = {
    "gained": "新解",
    "regressed": "退步",
    "both_passed": "同过",
    "both_failed": "同未过",
    "unavailable": "测量不可用",
}


def transition(old, new):
    if "unavailable" in (old["status"], new["status"]):
        return "unavailable"
    if old["ok"]:
        return "both_passed" if new["ok"] else "regressed"
    return "gained" if new["ok"] else "both_failed"


def paired(rows):
    counts = Counter(row["transition"] for row in rows)
    old, new = (sum(row[key]["ok"] for row in rows) for key in ("old", "new"))
    return dict(
        planned=len(rows),
        old_delivered=old,
        new_delivered=new,
        delta=new - old,
        delta_pp=round(100 * (new - old) / len(rows), 2),
        transitions={key: counts[key] for key in LABELS},
    )


def compare(first, retry, fresh):
    coverage = report.combined_coverage(first, retry)
    resolved = set(coverage["cumulative_ids"])
    retries = {r["id"]: r for r in retry["results"]}
    rows = []
    projects = {}
    for old, new in zip(first["results"], fresh["results"], strict=True):
        key = old["id"]
        metadata = report.select(old, report.CASE + report.OPTIONAL)
        row = dict(
            **metadata,
            transition=transition(old, new),
            legacy_unresolved=key not in resolved,
        )
        for label, result in (("old", old), ("new", new), ("retry", retries.get(key))):
            row[label] = {k: v for k, v in result.items() if k not in metadata} if result else None
        rows.append(row)
        projects.setdefault(old["project"], []).append(row)

    def summary(batch):
        return {k: v for k, v in batch.items() if k != "results"}

    legacy = [r for r in rows if r["legacy_unresolved"]]
    return dict(
        profile=PROFILE,
        old_first=summary(first),
        old_retry=summary(retry),
        old_combined=coverage,
        new_first=summary(fresh),
        paired=paired(rows),
        usage_delta={k: fresh["total_usage"][k] - first["total_usage"][k] for k in report.METRICS},
        projects={k: paired(v) for k, v in sorted(projects.items())},
        legacy_unresolved=dict(
            ids=[r["id"] for r in legacy],
            planned=len(legacy),
            delivered=sum(r["new"]["ok"] for r in legacy),
            unavailable=sum(r["new"]["status"] == "unavailable" for r in legacy),
        ),
        results=rows,
    )


def audit(old_first, old_retry, new_first, holdout=None):
    # Keep task IDs global but use separate scratch archives: both first runs
    # have the same member names. No checkout, model call or packaged code runs.
    seen = set()
    with tempfile.TemporaryFile() as fp, zipfile.ZipFile(fp, "w") as z:
        first = report.audit(z, old_first, "first", seen)
        pending = {
            r["id"]: report.select(r, report.CASE + report.OPTIONAL)
            for r in first["results"]
            if not r["ok"]
        }
        pin = first["manifest_sha256"]
        report.require(
            report.read(old_retry / "manifest.json").get("parent_sha256") == pin,
            "missing or incorrect retry parent",
        )
        retry = report.audit(z, old_retry, "retry", seen, pending, pin)
        report.require(retry["planned"] == len(pending), "incomplete old retry")
    with tempfile.TemporaryFile() as fp, zipfile.ZipFile(fp, "w") as z:
        fresh = report.audit(z, new_first, "first", seen)
        report.require(fresh["manifest_sha256"] == pin, "first manifests differ")
        for r in fresh["results"]:
            raw = report.read(new_first / r["id"] / "report.json")
            report.require(raw.get("profile") == PROFILE, f"{r['id']}: wrong profile")
            report.require(
                "unsolved_path" not in raw and "unsolved_path" not in (raw.get("locator") or {}),
                f"{r['id']}: historical hint",
            )
        for batch in (first, retry, fresh):
            for r in batch["results"]:
                report.require(
                    r["locator_usage"]["calls"] <= 1 and r["usage"]["calls"] <= 3,
                    f"{r['id']}: exceeded call budget",
                )
        data = compare(first, retry, fresh)
        # Post-scoring annotation only. This file is not imported by the agent or its runner.
        notes = report.read(
            Path(__file__).resolve().parents[1] / "docs" / "sol50-v2-diagnosis.json"
        )
        if pin == notes["manifest_sha256"] and set(data["legacy_unresolved"]["ids"]) == set(
            notes["cases"]
        ):
            data["diagnoses"] = notes["cases"]
        if holdout is not None:
            data["holdout"] = report.audit_holdout(z, holdout, [fresh], [new_first])
        return data


STYLE = """
.flow{display:grid;grid-template-columns:repeat(5,1fr);gap:10px;margin:16px 0}
.flow div{border-radius:12px;padding:13px 16px;font-size:14px}
.flow b{display:block;font-size:28px}.gained{background:#cef2e3;color:#075942}
.regressed{background:#ffe2da;color:#922f25}.both_passed{background:#e3efe8;color:#185849}
.both_failed{background:#f2e9d9;color:#684415}
.row{grid-template-columns:74px minmax(0,1fr) 120px 120px 105px}
.score strong{font-size:clamp(36px,5vw,58px)}.score p{color:#cef2e3;margin:5px 0}
.panel h3{margin-bottom:10px}.group,aside{scroll-margin-top:14px}
article:target{background:#f2faf5}article .tag{white-space:normal}
.scroll{margin-bottom:12px}.legacy td:first-child a{white-space:normal;overflow-wrap:anywhere}
.legacy td:last-child{white-space:normal;min-width:240px;line-height:1.6;text-align:left}.legacy td:first-child{min-width:170px}.legacy td{white-space:normal;min-width:110px}
@media(max-width:850px){.flow{grid-template-columns:repeat(3,1fr);gap:6px}
.flow div{padding:9px;font-size:13px}.row{grid-template-columns:repeat(3,minmax(0,1fr));gap:6px}
.row>.title{grid-column:1/-1;grid-row:2}.row .tag{grid-row:3;font-size:12px;overflow-wrap:anywhere}}
"""


def delta(value):
    return f"{value:+g}" if value else "0"


def table(headers, rows, css=""):
    head = "".join(f'<th scope="col">{h}</th>' for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f'<div class="scroll"><table class="{css}"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def usage_table(data):
    def stats(batch):
        return [
            batch["locator_usage"]["calls"],
            batch["usage"]["calls"],
            *(batch["total_usage"][m] for m in report.METRICS),
        ]

    old, new = stats(data["old_first"]), stats(data["new_first"])
    rows = [
        ["旧版首轮", *(f"{n:,}" for n in old)],
        ["新版首轮", *(f"{n:,}" for n in new)],
        ["新版 − 旧版", *(f"{b - a:+,}" for a, b in zip(old, new, strict=True))],
    ]
    return table(["阶段", "定位", "主流程", "总请求", "有回执", "输入 tokens", "输出 tokens"], rows)


def repo_table(data):
    rows = []
    for project, pair in data["projects"].items():
        rows.append(
            [
                escape(project),
                pair["planned"],
                pair["old_delivered"],
                pair["new_delivered"],
                delta(pair["delta_pp"]),
                *pair["transitions"].values(),
            ]
        )
    return table(["仓库", "题数", "旧交付", "新交付", "差值 / 百分点", *LABELS.values()], rows)


def article(row):
    key = escape(row["id"])
    title = escape(row["question"].strip().splitlines()[0])
    question = escape(row["question"])
    issue = escape(row["issue"])
    revision = row["revision"]
    state = row["transition"]
    old, new = row["old"], row["new"]
    return f"""<article id="{key}" data-status="{state}"><div class="row">
    <a href="{issue}" rel="noopener noreferrer" target="_blank">#{issue.rsplit("/", 1)[1]} ↗</a>
    <div class="title">{title}<code>{escape(row["target"])}</code></div>
    <span class="tag {old["status"]}">旧 · {escape(old["outcome"])}</span>
    <span class="tag {new["status"]}">新 · {escape(new["outcome"])}</span>
    <span class="tag {state}">{LABELS[state]}</span></div>
    <details><summary>题面与基线 · {len(row["fail"])} 修复 / {len(row["keep"])} 回归用例</summary>
    <pre>{question}</pre><a href="https://github.com/{escape(row["project"])}/commit/{revision}"
    rel="noopener noreferrer" target="_blank">基线 {revision[:10]} ↗</a>
    <code>{key}</code></details></article>"""


def render(data):
    pair = data["paired"]
    old, new = data["old_first"], data["new_first"]
    retry, combined = data["old_retry"], data["old_combined"]
    legacy = data["legacy_unresolved"]
    note = ""
    if pair["transitions"]["unavailable"]:
        note = '<p class="note">存在测量不可用项。含异常轮次的交付率仅为下限，差值按已确认交付数计算，不代表真实增幅。</p>'
    metrics = "".join(
        f'<div class="{k}">{LABELS[k]}<b>{v}</b></div>' for k, v in pair["transitions"].items()
    )
    residual = table(
        ["题号 · 跳至题面", "旧版首轮", "旧版复测", "新版首轮", "旧版失败复盘"],
        [
            [f'<a href="#{escape(r["id"])}">{escape(r["id"])}</a>']
            + [escape(r[k]["outcome"]) for k in ("old", "retry", "new")]
            + [escape(data.get("diagnoses", {}).get(r["id"], "—"))]
            for r in data["results"]
            if r["legacy_unresolved"]
        ],
        "legacy",
    )
    groups = []
    for project, stats in data["projects"].items():
        cards = "".join(article(r) for r in data["results"] if r["project"] == project)
        groups.append(f"""<div class="group"><div class="line"><h3>{escape(project)}</h3>
        <span>交付 {stats["old_delivered"]} → {stats["new_delivered"]}　/　共 {stats["planned"]} 题</span>
        </div>{cards}</div>""")
    options = "".join(f'<option value="{k}">{label}</option>' for k, label in LABELS.items())
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'">
<title>RepoMind · 50 题首轮对比</title><style>{report.STYLE}{STYLE}</style></head>
<body><main><header><div class="brand"><span class="mark">R/</span>RepoMind</div>
<small>OSS 50　/　FIRST VS FIRST</small><nav><a href="#legacy">旧版遗留</a>
<a href="#repos">分仓库</a><a href="#cases">逐题对比</a><a href="#method">口径</a></nav></header>
<h1>同一批 50 题，首轮交付有何变化？</h1>
<p>固定题面、提交和测试节点 · <code>{report.MODEL}</code> · 旧题复跑，不是盲测或官方榜单成绩。</p>
<div class="hero"><div class="score"><h3>首轮交付率　旧版 → 新版</h3>
<strong>{old["delivery_rate"]:.0%} → {new["delivery_rate"]:.0%}</strong>
<p>{old["delivered"]} / 50 → {new["delivered"]} / 50　·　净变化 {delta(pair["delta"])} 题</p>
<b>{delta(pair["delta_pp"])} 个百分点</b></div>
<div class="panel"><h3>首轮记录　旧版 → 新版</h3>
<div class="metrics"><div>定位首选命中<b>{old["locator_hits"]} → {new["locator_hits"]}</b></div>
<div>触发内部修正<b>{old["repairs"]} → {new["repairs"]}</b></div>
<div>行为检查通过<b>{old["behavior_passed"]} → {new["behavior_passed"]}</b></div>
<div>测量不可用<b>{old["unavailable"]} → {new["unavailable"]}</b></div></div></div></div>
<div class="flow">{metrics}</div>{note}
<p>新解和退步只看两次首轮。任一首轮测量不可用的题单列，不算作修复或退步，分母仍是 50。</p>
<aside id="legacy"><h3>旧版两轮遗留 {legacy["planned"]} 题 · 新版首轮交付 {legacy["delivered"]} 题</h3>
<p>7 份旧补丁已在原环境复现行为失败。另 3 题未进入行为检查；窗口缺失是已确认的风险，旧记录不足以判定替换被拒的唯一原因。诊断只用于报告展示。</p>
<p>旧版首轮交付 {old["delivered"]} 题，剩余 {retry["planned"]} 题复测新增 {combined["new_deliveries"]} 题，
跨轮去重共 {combined["cumulative_delivered"]} / 50。复测不回填旧版首轮。下表仅列两轮均未交付项，
其中新版测量不可用 {legacy["unavailable"]} 题。</p>{residual}</aside>
<h2 id="repos">分仓库 · 首轮交付</h2>{repo_table(data)}
<h2>API 回执 · 仅计两次首轮</h2>{usage_table(data)}
<p>主流程含规划、编辑和内部修正。用量按保存的回执汇总，缺失部分不补估，不换算费用。</p>
{report.holdout_panel(data.get("holdout"))}
<section id="cases"><h2>逐题对比</h2>
<div class="search"><input type="search" aria-label="搜索题目" placeholder="搜索仓库、题号或题面">
<select aria-label="筛选结果"><option value="">全部变化</option>{options}</select>
<output aria-live="polite">显示 50 题</output></div>{"".join(groups)}</section>
<aside id="method"><h3>如何读这份报告</h3>
<p>同一份 SWE-bench 选题清单，已根据旧版结果改进系统。新版采用严格结构化输出和改进的定位与代码上下文，
复跑记录无历史失败路径提示。每题最多一次定位、一次规划、一次编辑、一次内部修正；内部修正不是另起一轮。</p>
<p>完整交付要求基线复现、补丁可应用、选定上游用例通过、策略允许、自动审批、验包和派生快照成功。
定位命中指首选文件与上游修改文件一致。自动审批不等于人工验收，选定用例也不覆盖整个项目。</p>
<p>离线核验逐题记录、任务 ID 和交付包，不重跑测试、不证明外部服务身份。结果仅描述这两次执行，
不代表完整 SWE-bench、Verified 榜单或通用修复率。</p>
<code>Manifest SHA-256 · {old["manifest_sha256"]}</code></aside>
</main><script>{report.SCRIPT}</script></body></html>"""


def publish(old_first, old_retry, new_first, out, holdout=None):
    data = audit(old_first, old_retry, new_first, holdout)
    files = {".json": report.encode(data), ".html": render(data).encode()}
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as scratch:
        for ext, content in files.items():
            (Path(scratch) / ("compare" + ext)).write_bytes(content)
        for ext in files:
            os.replace(Path(scratch) / ("compare" + ext), Path(str(out) + ext))
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("old_first", "old_retry", "new_first"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--out", type=Path, required=True, help="output prefix, without suffix")
    parser.add_argument("--holdout", type=Path, help="optional holdout for new_first only")
    args = parser.parse_args()
    data = publish(**vars(args))
    pair = data["paired"]
    print(
        "first", pair["old_delivered"], "->", pair["new_delivered"], "of 50", pair["delta_pp"], "pp"
    )
    print("paired", pair["transitions"])
    print(
        "old unresolved",
        data["legacy_unresolved"]["planned"],
        "-> delivered",
        data["legacy_unresolved"]["delivered"],
    )


if __name__ == "__main__":
    main()
