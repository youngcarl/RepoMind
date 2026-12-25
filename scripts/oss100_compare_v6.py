"""Offline, paired v1.1.59 vs v1.1.60 Sol100 report. No provider or checkout."""

from __future__ import annotations

import argparse
import math
import os
import sys
import tempfile
from collections import Counter, defaultdict
from hashlib import sha256
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import oss100_compare as prior  # noqa: E402

base, require = prior.base, prior.require
# Canonical JSON digests of the released v1.1.59 Comparison and Sol100, not filenames.
HISTORY_PIN = "dae6d14ee8d88e117ccf47cb3f17460f91e6c65cf8bc87d758e354917b1c45f1"
OLD_PIN = "09641e2a2a3de6ee99f552776bc636f31977631051c1f827a63f5d04b16d308e"
PROFILE = "screen-v6"
GROUPS = {"regressed": ".59 回退", "remaining": "持续未交付"}
NOTE_FIELDS = ("id", "group", "category", "observation", "hypothesis", "action")
SUMMARY = ("task", "base", "status", "outcome", "ok", "repaired")
LIMITS = (
    "同一批公开历史题，已参考旧版结果调整流程，非独立盲测。差异不证明某一改动有效。",
    "每版只比较首轮完整任务，允许任务内修正；复测不回填。交付不等于上游已合并。",
    "首轮分母固定为 100。任一版不可测的题目单列，不计入新增交付或回退；交付率只计已确认交付。",
    "诊断按 .59 结果预先分组。观察、假设和改进措施均不参与评分，假设不是已证实的根因。",
    "只校验离线导出的身份、题面、调用记录和统计一致性，不重跑测试或重新验证补丁。",
)


def fingerprint(value):
    return sha256(prior.canonical(value).encode()).hexdigest()


def validate_new(batch, old, history, tasks, archives):
    """The old manifest was reconstructed against the pin. Match every field in order."""
    rows = batch["results"]
    require(
        batch["label"] == "first"
        and batch["manifest_sha256"] == prior.report.PIN
        and "parent_report_sha256" not in batch
        and batch["model"] == base.MODEL
        and batch["profile"] == PROFILE
        and batch["index_policy"] == "bounded_tables_v2"
        and isinstance(rows, list)
        and len(rows) == 100,
        "expected one complete screen-v6 first run",
    )
    report_id = batch["report_sha256"]
    require(
        prior.digest(report_id)
        and report_id != old["report_sha256"]
        and report_id not in history["old_combined"]["batch_sha256"].values(),
        "invalid or reused report",
    )
    for a, b in zip(old["results"], rows, strict=True):
        require(
            prior.canonical(base.select(a, prior.FIELDS))
            == prior.canonical(base.select(b, prior.FIELDS)),
            "different case or manifest order",
        )
        require(b["profile"] == PROFILE, "wrong trial profile")
        prior.validate_row(b, tasks, archives)
        require(
            type(b["elapsed"]) in (int, float)
            and math.isfinite(b["elapsed"])
            and b["elapsed"] >= 0,
            "invalid result details",
        )
        # A failed test and a measurement outage cannot be swapped to create a gain.
        if b["status"] == "unavailable":
            require(b["outcome"] == base.classify(b, "unavailable"), "invalid outage outcome")
        if b["status"] == "failed":
            # The audited outcome may depend on a candidate check absent from the public row.
            require(
                b["outcome"] in (*base.REASONS.values(), "未通过", "语法或复杂度检查"),
                "invalid failed outcome",
            )
        if b["status"] != "unavailable":
            require(
                b["baseline_reproduced"]
                and b["locator_usage"]["reported_calls"] == b["locator_usage"]["calls"] == 1,
                "missing measurement",
            )
    totals = base.totals(rows)
    events = Counter(e["status"] for r in rows for e in r["budget"])
    totals.update(
        first_edit_deliveries=sum(r["ok"] and not r["repaired"] for r in rows),
        trace_counts=dict(events),
        truncated_calls=events["truncated"],
        truncated_tasks=sum(any(e["status"] == "truncated" for e in r["budget"]) for r in rows),
    )
    require(
        prior.canonical({k: batch[k] for k in totals}) == prior.canonical(totals),
        "batch totals mismatch",
    )
    return dict(
        **totals, profile=PROFILE, index_policy=batch["index_policy"], report_sha256=report_id
    )


def annotations(history, diagnostics):
    expected = {}
    for row in history["results"]:
        if row["new"]["ok"]:
            continue
        if row["transition"] == "regressed":
            expected[row["id"]] = "regressed"
        else:
            require(row["legacy_unresolved"], "unexpected history")
            expected[row["id"]] = "remaining"
    require(
        Counter(expected.values()) == {"regressed": 8, "remaining": 27}
        and isinstance(diagnostics, list)
        and len(diagnostics) == len(expected),
        "expected diagnostics for 8 regressed and 27 remaining cases",
    )
    notes = {}
    for d in diagnostics:
        require(
            isinstance(d, dict)
            and set(d) == set(NOTE_FIELDS)
            and all(isinstance(v, str) and v.strip() for v in d.values())
            and d["id"] not in notes
            and d["group"] == expected.get(d["id"]),
            "invalid, duplicate or mismatched diagnostic",
        )
        notes[d["id"]] = base.select(d, NOTE_FIELDS)
    return notes


def summarize(row):
    usage = {k: row["locator_usage"][k] + row["usage"][k] for k in base.METRICS}
    return dict(**base.select(row, SUMMARY), total_usage=usage)


def group_stats(rows):
    return dict(
        planned=len(rows),
        **{s: sum(r["new"]["status"] == s for r in rows) for s in base.STATUS},
        delivered_ids=[r["id"] for r in rows if r["new"]["ok"]],
        gained=sum(r["transition"] == "gained" for r in rows),
        previously_unavailable=sum(r["old"]["status"] == "unavailable" for r in rows),
    )


def compare(history, old, new, *, diagnostics):
    require(fingerprint(history) == HISTORY_PIN and fingerprint(old) == OLD_PIN, "release mismatch")
    require(isinstance(new, list) and len(new) == 1, "expected one new batch")
    notes = annotations(history, diagnostics)
    tasks = {r["old"]["task"] for r in history["results"] if "task" in r["old"]}
    archives = set()
    previous = prior.validate_batch(old[0], tasks, archives, set(), fresh=True)
    require(prior.canonical(previous) == prior.canonical(history["new_first"]), "history mismatch")
    fresh = validate_new(new[0], old[0], history, tasks, archives)
    rows, projects, groups, categories = [], defaultdict(list), defaultdict(list), defaultdict(list)
    for h, a, b in zip(history["results"], old[0]["results"], new[0]["results"], strict=True):
        require(h["id"] == a["id"] and h["new"] == base.select(a, SUMMARY), "history row mismatch")
        row = base.select(a, ("id", "issue", "question", "project", "target", "revision"))
        row.update(
            v58_first=h["old"],
            old=summarize(a),
            new=summarize(b),
            transition=prior.transition(a, b),
            slice_changed=a["base"] != b["base"] if "base" in a and "base" in b else None,
        )
        if note := notes.get(a["id"]):
            row["diagnostic"] = note
            groups[note["group"]].append(row)
            categories[note["category"]].append(row)
        projects[a["project"]].append(row)
        rows.append(row)
    pair = prior.paired(rows)
    pair["measurable"] = len(rows) - pair["transitions"]["unavailable"]
    usage = {k: fresh["total_usage"][k] - previous["total_usage"][k] for k in base.METRICS}
    return dict(
        model=base.MODEL,
        manifest_sha256=prior.report.PIN,
        versions=["1.1.59", "1.1.60"],
        limitations=list(LIMITS),
        v58_first=history["old_first"],
        v58_combined_delivered=history["old_combined"]["cumulative_delivered"],
        old_first=previous,
        new_first=fresh,
        paired=pair,
        usage_delta=usage,
        groups={k: group_stats(groups[k]) for k in GROUPS},
        categories={k: group_stats(v) for k, v in sorted(categories.items())},
        projects={k: prior.paired(v) for k, v in sorted(projects.items())},
        results=rows,
    )


def article(row):
    note = row.get("diagnostic")
    group, category, badge, detail = "", "", "", ""
    if note:
        group, category = note["group"], escape(note["category"])
        badge = f'<small class="cohort">{GROUPS[group]} · {category}</small>'
        detail = f"""<div class="observation"><h3>.59 观察</h3><p>{escape(note["observation"])}</p>
        <h3>待验证假设</h3><p>{escape(note["hypothesis"])}</p>
        <h3>改进措施</h3><p>{escape(note["action"])}</p></div>"""
    project, state = escape(row["project"]), row["transition"]
    title = escape(row["question"].strip().splitlines()[0])
    tags = "".join(
        f'<span class="tag {row[key]["status"]}">{version} · {escape(row[key]["outcome"])}</span>'
        for key, version in (("v58_first", ".58"), ("old", ".59"), ("new", ".60"))
    )
    tokens = " → ".join(
        f"{u['input_tokens']:,} / {u['output_tokens']:,}"
        for u in (row["old"]["total_usage"], row["new"]["total_usage"])
    )
    return f"""<article data-project="{project}" data-state="{state}" data-cohort="{group}" data-category="{category}">
    <a href="{escape(row["issue"])}" target="_blank" rel="noopener noreferrer">{escape(row["id"])} ↗</a> {badge}
    <div class="row"><div class="title">{title}<code>{escape(row["target"])}</code></div>
    {tags}<span class="tag {state}">{prior.LABELS[state]}</span></div>
    <details><summary>展开{"诊断、" if note else ""}题面与用量</summary>{detail}
    <pre>{escape(row["question"])}</pre>
    <div class="meta"><code>基线 {escape(row["revision"])}</code>
    <span>.59 → .60 已回报 token（输入 / 输出）　{tokens}</span></div></details></article>"""


def first_table(data):
    body = []
    for label, key in (
        ("v1.1.58 · 参考", "v58_first"),
        ("v1.1.59", "old_first"),
        ("v1.1.60", "new_first"),
    ):
        stats = data[key]
        usage = stats["total_usage"]
        body.append(f"""<tr><td>{label}</td><td>{stats["delivered"]}</td>
        <td>{stats["failed"]}</td><td>{stats["unavailable"]}</td>
        <td>{stats["first_edit_deliveries"]}</td><td>{stats["repairs"]}</td>
        <td>{usage["reported_calls"]} / {usage["calls"]}</td>
        <td>{usage["input_tokens"]:,}</td><td>{usage["output_tokens"]:,}</td></tr>""")
    return f"""<div class="scroll"><table><thead><tr><th>版本</th><th>已交付</th><th>未通过</th>
    <th>不可测</th><th>无需修正交付</th><th>触发修正</th><th>回报 / 调用</th>
    <th>输入 token</th><th>输出 token</th></tr></thead><tbody>{"".join(body)}</tbody></table></div>"""


STYLE = """
#runs{margin-top:16px}.panel h2{margin:0 0 8px}#legacy p{margin:6px 0}
.row{grid-template-columns:minmax(0,1fr) repeat(3,140px) 98px}
.observation p{white-space:pre-wrap}.cohort{overflow-wrap:anywhere}
.search{justify-content:flex-start}.search select{max-width:220px}
@media(max-width:980px){.row{grid-template-columns:repeat(4,minmax(0,1fr));gap:6px}
.row>.title{grid-row:1;grid-column:1/-1}.search select{max-width:100%}}
@media(max-width:850px){.search{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:560px){.row{grid-template-columns:repeat(2,minmax(0,1fr))}}
"""

SCRIPT = """
const pick=id=>document.getElementById(id);
const search=pick("find"), filters=["state","project","cohort","category"].map(pick);
const cards=Array.from(document.querySelectorAll("article"), el=>[el,el.textContent.toLowerCase()]);
function refresh(){
  const q=search.value.trim().toLowerCase();
  let count=0;
  for (const [card,text] of cards){
    card.hidden=!text.includes(q)||filters.some(f=>f.value&&f.value!==card.dataset[f.id]);
    if (!card.hidden) count++;
  }
  pick("count").textContent="显示 "+count+" / "+cards.length+" 题";
  pick("empty").hidden=count!==0;
}
for(const f of [search,...filters]) f.addEventListener("input",refresh);
for(const b of document.querySelectorAll("button")) b.addEventListener("click",()=>{
  search.value="";
  for(const f of filters) f.value=b.dataset[f.id]||"";
  refresh();
  pick("cases").scrollIntoView();
  search.focus({preventScroll:true});
});
refresh();
"""


def render(data):
    old, new, pair = data["old_first"], data["new_first"], data["paired"]
    diff, usage = pair["transitions"], data["usage_delta"]
    flow = "".join(
        f'<button class="{k}" data-state="{k}">{prior.LABELS[k]} ↘<b>{n}</b></button>'
        for k, n in diff.items()
    )
    metrics, notes = [], []
    for k, stats in data["groups"].items():
        metrics.append(
            f"<div>{GROUPS[k]} · 本轮交付<b>{stats['delivered']} / {stats['planned']}</b></div>"
        )
        notes.append(f"""<p><button data-cohort="{k}">{GROUPS[k]} {stats["planned"]} 题 ↘</button>　
        .60 交付 {stats["delivered"]} 题（两次均可测的新增 {stats["gained"]} 题，
        .59 不可测后交付 {stats["delivered"] - stats["gained"]} 题），
        未通过 {stats["failed"]} 题，不可测 {stats["unavailable"]} 题。</p>""")
    filters = []
    for field, label, choices in (
        ("project", "仓库", {p: p for p in data["projects"]}),
        ("state", "变化", prior.LABELS),
        ("cohort", "分组", GROUPS),
        ("category", "诊断类别", {c: c for c in data["categories"]}),
    ):
        options = "".join(
            f'<option value="{escape(k)}">{escape(v)}</option>' for k, v in choices.items()
        )
        filters.append(
            f'<select id="{field}" aria-label="{label}"><option value="">全部{label}</option>{options}</select>'
        )
    cases = "".join(article(row) for row in data["results"])
    limits = "".join(f"<p>{escape(line)}</p>" for line in data["limitations"])
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>RepoMind · Sol100 首轮对比 · v1.1.59 → v1.1.60</title>
<style>{base.STYLE}{prior.STYLE}{STYLE}</style></head><body><main>
<header><div class="brand"><span class="mark">R/</span>RepoMind</div><small>SOL 100　/　FIRST VS FIRST</small>
<nav><a href="#legacy">35 题诊断</a><a href="#runs">三版用量</a><a href="#repos">分仓库</a>
<a href="#cases">逐题对比</a><a href="#method">口径</a></nav></header>
<h1>同一批 100 题，首轮交付有何变化？</h1>
<p>v1.1.59 → v1.1.60　·　{len(data["projects"])} 个仓库　·　<code>{base.MODEL}</code>　·　同题复跑，非独立盲测。</p>
<div class="hero"><div class="score"><small>首轮交付率　/　.59 → .60</small>
<strong>{old["delivery_rate"]:.0%} → {new["delivery_rate"]:.0%}</strong>
<b>净变化 {prior.delta(pair["delta_pp"])} 个百分点</b>
<p>{old["delivered"]} / 100 → {new["delivered"]} / 100　·　复测不回填</p></div>
<div class="panel"><h3>.59 未交付的 35 题</h3><div class="metrics">{"".join(metrics)}
<div>不可测 · .59 → .60<b>{old["unavailable"]} → {new["unavailable"]}</b></div>
<div>两次均可测<b>{pair["measurable"]} / 100</b></div></div></div></div>
<div class="flow">{flow}</div>
<p>两次均可测的题目中，新增交付 {diff["gained"]} 题，回退 {diff["regressed"]} 题。
另有 {diff["unavailable"]} 题至少一次不可测，不计新增或回退，已确认交付净变化 {prior.delta(pair["unavailable_delta"])} 题。</p>
<section id="legacy" class="panel"><h2>按 .59 未交付记录分组追踪</h2>
<p>回退组指 .58 首轮交付、.59 首轮未通过；持续未交付组指 .58 四批均未交付且 .59 仍未交付，含测量异常。</p>
{"".join(notes)}<p>点击组名查看对应题目，展开卡片可查观察、假设和改进措施。</p></section>
<section id="runs" class="panel"><h2>三版首轮 · 交付与用量</h2>{first_table(data)}
<p>.60 相比 .59：输入 {usage["input_tokens"]:+,}，输出 {usage["output_tokens"]:+,} token。
含定位与任务内修正；只统计已回报用量，缺失不推算费用。</p>
<p>.58 四批累计去重交付 {data["v58_combined_delivered"]} 题，仅用于分组，不是首轮成绩。</p></section>
<section class="panel" id="repos"><h2>各仓库首轮交付 · .59 → .60</h2>{prior.project_table(data)}</section>
<section id="cases"><h2>逐题对比 · .58 仅供参考，变化按 .59 → .60 计算</h2>
<div class="search"><input id="find" type="search" aria-label="搜索题目" placeholder="搜索题号、题面、路径或诊断">
{"".join(filters)}<button id="reset">重置</button><output id="count" aria-live="polite"></output></div>
<div class="group"><p id="empty" hidden>没有匹配的题目，请更改筛选条件。</p>{cases}</div></section>
<aside id="method"><h3>比较口径与限制</h3>{limits}
<p>题面、基线、源码包及测试用例固定。定位后切片摘要不同 {pair["slice_changed"]} 题，
缺少可比切片 {pair["slice_missing"]} 题。切片变化不等于基线变化。</p>
<p>流程：<code>{old["profile"]} / {old["index_policy"]}</code> → <code>{new["profile"]} / {new["index_policy"]}</code></p>
<p>冻结清单 SHA-256　<code>{data["manifest_sha256"]}</code></p></aside></main><script>{SCRIPT}</script></body></html>"""


def publish(history, old, new, out, *, diagnostics):
    targets = {ext: Path(str(out) + ext) for ext in (".json", ".html")}
    inputs = {path.resolve() for path in (history, old, new, diagnostics)}
    require(
        all(
            p.resolve() not in inputs and not p.is_symlink() and not p.is_dir()
            for p in targets.values()
        ),
        "output would replace input or invalid path",
    )
    try:
        data = compare(
            prior.read(history),
            prior.read(old),
            prior.read(new),
            diagnostics=prior.read(diagnostics),
        )
    except (KeyError, TypeError, AttributeError, IndexError, OverflowError) as exc:
        raise ValueError("invalid Sol100 export") from exc
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        stem = Path(tmp) / "comparison"
        stem.with_suffix(".json").write_bytes(base.encode(data))
        stem.with_suffix(".html").write_bytes(render(data).encode())
        for ext, path in targets.items():
            os.replace(stem.with_suffix(ext), path)
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("history", type=Path, help="v1.1.59 Comparison JSON")
    parser.add_argument("old", type=Path, help="v1.1.59 Sol100 JSON")
    parser.add_argument("new", type=Path, help="v1.1.60 Sol100 JSON")
    parser.add_argument("--out", type=Path, required=True, help="output filename prefix")
    parser.add_argument(
        "--diagnostics", type=Path, required=True, help="35 pre-scoring annotations"
    )
    args = parser.parse_args()
    try:
        result = publish(args.history, args.old, args.new, args.out, diagnostics=args.diagnostics)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print("first", result["paired"])
    print("usage delta", result["usage_delta"])
    for key, group in result["groups"].items():
        print(key, group["delivered"], "/", group["planned"])
