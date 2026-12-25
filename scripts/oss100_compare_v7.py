"""Compare the pinned v1.1.60 Sol100 first run with a v1.1.61 first run offline."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
import zipfile
from collections import Counter, defaultdict
from hashlib import sha256
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import oss100_compare_v6 as v6  # noqa: E402

prior, base, require = v6.prior, v6.base, v6.require
# Hash canonical JSON, not a path, whitespace or object key order.
HISTORY_PIN = "c8e1a3684247c68278257112fdb8f84e258fe6bc6273ec048487f1a53681aa5d"
OLD_PIN = "7074af0cfcf01b527b1a692b6dec42f99b2761a018fac6e0f1506c0a79c573ca"
PROFILE = "execute-v7"
GROUPS = {"regression": "可测回退", "unavailable": "无有效判定", "other": "其他未通过"}
EXECUTION = {
    "tasks": "生成脚本的任务",
    "tests": "生成用例",
    "red": "基线失败用例",
    "green": "基线通过用例",
    "rounds": "候选筛选轮次",
    "parallel": "双候选并发轮次",
    "selected_alt": "选中备选轮次",
    "result_swaps": "执行改变选择轮次",
}
LIMITS = (
    "同一批公开历史题，已参考旧版结果调整流程，非独立盲测。单次差异不能归因于某一项改动。",
    "各版只比较首轮完整任务，允许任务内修正；补测与复测不回填。交付不等于上游已合并。",
    "交付率只计已确认的交付，分母固定为 100。任一版不可测的题单列，不计入新增交付或回退。",
    "诊断按 .60 首轮结果分组。观察、假设和改进措施均不参与评分，假设不是已证实的根因。",
    "仅核对离线导出记录的一致性，不重跑测试或重新验证补丁。",
)


def validate_batch(batch, profile, tasks, archives, reports):
    rows = batch["results"]
    require(
        isinstance(rows, list)
        and len(rows) == 100
        and batch["label"] == "first"
        and batch["model"] == base.MODEL
        and batch["profile"] == profile
        and batch["index_policy"] == "bounded_tables_v2"
        and batch["manifest_sha256"] == prior.report.PIN
        and "parent_report_sha256" not in batch,
        f"expected one complete {profile} first run",
    )
    report_id = batch["report_sha256"]
    require(prior.digest(report_id) and report_id not in reports, "invalid or reused report")
    reports.add(report_id)
    # Rebuild each ordered manifest independently, including the test and fixture hashes.
    cases = [{k: r[k] for k in prior.FIELDS} for r in rows]
    manifest = dict(label="first", model=base.MODEL, cases=cases)
    require(sha256(base.encode(manifest)).hexdigest() == prior.report.PIN, "manifest mismatch")
    for row in rows:
        require(row["profile"] == profile, "wrong trial profile")
        prior.validate_row(row, tasks, archives)
        require(
            type(row["elapsed"]) in (int, float)
            and math.isfinite(row["elapsed"])
            and row["elapsed"] >= 0
            and type(row["locator_fallback"]) is bool
            and all(row[k] is None or type(row[k]) is bool for k in ("locator_hit", "hit_at_1")),
            "invalid result details",
        )
        if row["status"] == "unavailable":
            require(row["outcome"] == base.classify(row, "unavailable"), "invalid outage outcome")
        else:
            require(
                row["baseline_reproduced"]
                and row["locator_usage"]["reported_calls"] == row["locator_usage"]["calls"] == 1,
                "missing measurement",
            )
        if row["status"] == "failed":
            # Candidate-level check results are not retained in public exports.
            require(
                row["outcome"] in (*base.REASONS.values(), "未通过", "语法或复杂度检查"),
                "invalid failed outcome",
            )
        if profile == PROFILE:
            require(isinstance(row.get("execution"), dict), "invalid execution record")
    totals = base.totals(rows)
    events = Counter(e["status"] for r in rows for e in r["budget"])
    totals.update(
        first_edit_deliveries=sum(r["ok"] and not r["repaired"] for r in rows),
        trace_counts=dict(events),
        truncated_calls=events["truncated"],
        truncated_tasks=sum(any(e["status"] == "truncated" for e in r["budget"]) for r in rows),
    )
    if profile == PROFILE:
        execution = prior.report.execution_summary(rows)
        require(
            all(type(execution[k]) is int and execution[k] >= 0 for k in EXECUTION),
            "invalid execution summary",
        )
        totals["execution"] = execution
    require(
        prior.canonical(base.select(batch, totals)) == prior.canonical(totals),
        "batch totals mismatch",
    )
    return dict(
        **totals, profile=profile, index_policy=batch["index_policy"], report_sha256=report_id
    )


def annotations(history, diagnostics):
    expected = {}
    for row in history["results"]:
        if row["new"]["ok"]:
            continue
        # .59 outages followed by a measurable .60 failure belong to "other".
        if row["new"]["status"] == "unavailable":
            group = "unavailable"
        elif row["transition"] == "regressed":
            group = "regression"
        else:
            group = "other"
        expected[row["id"]] = group
    require(
        Counter(expected.values()) == {"regression": 4, "unavailable": 4, "other": 28}
        and isinstance(diagnostics, list)
        and len(diagnostics) == len(expected),
        "expected 36 diagnostics for the v1.1.60 non-deliveries",
    )
    notes = {}
    for note in diagnostics:
        require(
            isinstance(note, dict)
            and set(note) == set(v6.NOTE_FIELDS)
            and all(isinstance(v, str) and v.strip() for v in note.values())
            and note["id"] not in notes
            and note["group"] == expected.get(note["id"]),
            "invalid, duplicate or mismatched diagnostic",
        )
        notes[note["id"]] = base.select(note, v6.NOTE_FIELDS)
    return notes


def compare(history, old, new, *, diagnostics):
    require(
        v6.fingerprint(history) == HISTORY_PIN and v6.fingerprint(old) == OLD_PIN,
        "v1.1.60 release mismatch",
    )
    require(isinstance(new, list) and len(new) == 1, "expected one new batch")
    notes = annotations(history, diagnostics)
    references = ("v58_first", "old")
    tasks = {r[k]["task"] for r in history["results"] for k in references if "task" in r[k]}
    archives = set()
    reports = {history[k]["report_sha256"] for k in ("v58_first", "old_first")}
    previous = validate_batch(old[0], v6.PROFILE, tasks, archives, reports)
    require(prior.canonical(previous) == prior.canonical(history["new_first"]), "history mismatch")
    fresh = validate_batch(new[0], PROFILE, tasks, archives, reports)
    rows, projects, groups, categories = [], defaultdict(list), defaultdict(list), defaultdict(list)
    for h, a, b in zip(history["results"], old[0]["results"], new[0]["results"], strict=True):
        summary = v6.summarize(a)
        require(
            h["id"] == a["id"] == b["id"] and h["new"] == summary,
            "history row mismatch",
        )
        row = base.select(a, ("id", "issue", "question", "project", "target", "revision"))
        row.update(
            v58_first=h["v58_first"],
            v59_first=h["old"],
            old=summary,
            new=v6.summarize(b),
            execution=b["execution"],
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
        versions=["1.1.60", "1.1.61"],
        limitations=list(LIMITS),
        v58_first=history["v58_first"],
        v59_first=history["old_first"],
        old_first=previous,
        new_first=fresh,
        paired=pair,
        usage_delta=usage,
        groups={k: v6.group_stats(groups[k]) for k in GROUPS},
        categories={k: v6.group_stats(v) for k, v in sorted(categories.items())},
        projects={k: prior.paired(v) for k, v in sorted(projects.items())},
        results=rows,
    )


GRADES = {
    "passed": "通过",
    "independent": "问题未修复",
    "upstream": "回归失败",
    "unavailable": "无判定",
    "scope": "范围不符",
}


def align(trace, checks):
    """Match each scored diff to at most one selected attempt, never by list position."""
    selected = []
    for turn in trace.get("rounds", []):
        i = turn["selected"]
        selected.append((turn["hashes"][i], turn["results"][i]))
    matches = [None] * len(selected)
    cursor = 0
    for c in checks:
        require(c.get("state") in GRADES and prior.digest(c.get("patch")), "invalid grade")
        while cursor < len(selected) and selected[cursor][0] != c["patch"]:
            cursor += 1
        require(cursor < len(selected), "grade not bound to selected patch")
        matches[cursor] = c["state"]
        cursor += 1
    return matches


def link_grades(data, new, proof):
    stats = Counter()
    with zipfile.ZipFile(proof) as z:
        require(len(z.namelist()) == len(set(z.namelist())), "duplicate evidence")

        def load(name):
            require(z.getinfo(name).file_size <= 4 << 20, "oversized evidence")
            return json.loads(z.read(name).decode("utf8"), object_pairs_hook=base.unique)

        require(
            prior.canonical(load("scores.json")) == prior.canonical(new), "wrong evidence archive"
        )
        for row, s in zip(data["results"], new[0]["results"], strict=True):
            prefix = "first/" + row["id"] + "/"
            evidence = load(prefix + "report.json")
            trace = row["execution"]
            require(
                evidence["id"] == s["id"]
                and evidence.get("task") == s.get("task")
                and evidence["ok"] == s["ok"]
                and load(prefix + "execution.json") == trace,
                "mismatched grade file",
            )
            if any(e["status"] == "truncated" for e in s["budget"]):
                continue  # the compact single-proposal restart was not ranked
            matches = align(trace, evidence.get("candidate_checks", []))
            if row["new"]["ok"]:
                require(matches and matches[-1] == "passed", "missing success receipt")
            row["grades"] = matches
            for turn, state in zip(trace.get("rounds", []), matches, strict=True):
                verdict = turn["results"][turn["selected"]]
                if not verdict or state not in ("passed", "independent", "upstream"):
                    continue
                stats["graded"] += 1
                if verdict == ["pass"] * 3:
                    stats["green"] += 1
                    stats["green_failed"] += int(state != "passed")
                else:
                    stats["not_green_passed"] += int(state == "passed")
                if turn["selected"] != turn["static"]:
                    stats["swaps"] += 1
                    stats["swap_passed"] += int(state == "passed")
    data["probe_grades"] = dict(stats)


def grade_notes(data):
    if "probe_grades" not in data:
        return ""
    s = Counter(data["probe_grades"])
    return f"""<p>按补丁摘要匹配到 {s["graded"]} 次有效的上游判定（含内部修正，每题最多两次）。
    自生成测试全部通过的 {s["green"]} 次中，{s["green_failed"]} 次未通过上游测试。
    另有 {s["not_green_passed"]} 次自测未全绿但上游通过。自测只提供排序信号。</p>"""


def execution_table(trace, grades=()):
    if not trace:
        return "<p>本题没有完整的自生成测试记录。</p>"
    labels = {
        "pass": "通过",
        "assertion": "断言失败",
        "exception": "运行异常",
        "error": "执行不可用",
        "invalid": "用例无效",
    }
    kinds = ("复现", "边界", "兼容")

    def line(label, values):
        columns = (
            "".join("<td>" + labels[s] + "</td>" for s in values)
            if values
            else '<td colspan="3">未进入执行</td>'
        )
        return f"<tr><th>{label}</th>{columns}</tr>"

    rows = [line("原版", trace["baseline"])]
    for n, trial in enumerate(trace["rounds"], 1):
        for i, res in enumerate(trial["results"]):
            picked = trial["selected"] == i
            changed = trial["static"] != i and picked
            label = f"第 {n} 轮 · {'AB'[i]}" + (
                " · 执行换选" if changed else " · 选中" if picked else ""
            )
            if picked and len(grades) >= n and grades[n - 1]:
                label += " · 上游" + GRADES[grades[n - 1]]
            rows.append(line(label, res))
    source = "".join(
        f"<h4>{kind}</h4><pre>{escape(p.get('source') or '脚本已隐藏')}</pre>"
        for kind, p in zip(kinds, trace.get("probes", []), strict=False)
    )
    return f"""<div class="trial"><h3>自生成测试 · 不参与上游计分</h3>
    <div class="scroll"><table><thead><tr><th>方案</th><th>复现</th><th>边界</th><th>兼容</th></tr></thead>
    <tbody>{"".join(rows)}</tbody></table></div>
    <p>A 为首选，B 为备选。原版红项是待核实的假设，不是标准答案。原版通过的用例优先保护。结果持平或不可比时沿用静态选择。</p>
    {source}</div>"""


def article(row):
    note = row.get("diagnostic")
    group, category, badge, detail = "", "", "", ""
    if note:
        group, category = note["group"], escape(note["category"])
        badge = f'<small class="cohort">{GROUPS[group]} · {category}</small>'
        detail = f"""<div class="observation"><h3>.60 观察</h3><p>{escape(note["observation"])}</p>
        <h3>待验证假设</h3><p>{escape(note["hypothesis"])}</p>
        <h3>改进措施</h3><p>{escape(note["action"])}</p></div>"""
    state, project = row["transition"], escape(row["project"])
    title = escape(row["question"].strip().splitlines()[0])
    keys = (("v58_first", ".58"), ("v59_first", ".59"), ("old", ".60"), ("new", ".61"))
    tags = "".join(
        f'<span class="tag {row[k]["status"]}">{version} · {escape(row[k]["outcome"])}</span>'
        for k, version in keys
    )
    tokens = " → ".join(
        f"{u['input_tokens']:,} / {u['output_tokens']:,}"
        for u in (row["old"]["total_usage"], row["new"]["total_usage"])
    )
    return f"""<article data-project="{project}" data-state="{state}" data-cohort="{group}" data-category="{category}">
    <a href="{escape(row["issue"])}" target="_blank" rel="noopener noreferrer">{escape(row["id"])} ↗</a> {badge}
    <div class="row"><div class="title">{title}<code>{escape(row["target"])}</code></div>
    {tags}<span class="tag {state}">{prior.LABELS[state]}</span></div>
    <details><summary>展开{"诊断、" if note else ""}题面、用量与候选实测</summary>{detail}
    <pre>{escape(row["question"])}</pre>{execution_table(row.get("execution"), row.get("grades", ()))}
    <div class="meta"><code>基线 {escape(row["revision"])}</code>
    <span>.60 → .61 已回报 token（输入 / 输出）　{tokens}</span></div></details></article>"""


def first_table(data):
    body = []
    for label, key in (
        ("v1.1.58 · 参考", "v58_first"),
        ("v1.1.59 · 参考", "v59_first"),
        ("v1.1.60", "old_first"),
        ("v1.1.61", "new_first"),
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
.row{grid-template-columns:minmax(0,1fr) repeat(4,135px) 93px;gap:8px}
.row .tag:nth-child(-n+3){font-weight:400}
.trial{padding:14px 0;max-width:100%}.trial h4{margin-bottom:5px}.trial pre{white-space:pre-wrap;overflow-wrap:anywhere}.trial table{min-width:380px}.trial .scroll{overflow-x:auto}
#execution{margin:16px 0}.runs{grid-template-columns:repeat(4,minmax(0,1fr));margin:16px 0}
@media(max-width:1080px){.row{grid-template-columns:repeat(5,minmax(0,1fr))}
.row>.title{grid-column:1/-1;grid-row:1}}
@media(max-width:760px){.runs,.row{grid-template-columns:repeat(2,minmax(0,1fr))}
.row .tag:last-child{grid-column:1/-1}}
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
        .61 交付 {stats["delivered"]} 题，未通过 {stats["failed"]} 题，不可测 {stats["unavailable"]} 题。</p>""")
    execution = "".join(
        f"<div>{title}<b>{new['execution'][k]}</b></div>" for k, title in EXECUTION.items()
    )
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
<title>RepoMind · Sol100 首轮对比 · v1.1.60 → v1.1.61</title>
<style>{base.STYLE}{prior.STYLE}{v6.STYLE}{STYLE}</style></head><body><main>
<header><div class="brand"><span class="mark">R/</span>RepoMind</div><small>SOL 100　/　FIRST VS FIRST</small>
<nav><a href="#legacy">36 题诊断</a><a href="#runs">四版用量</a><a href="#execution">候选执行</a>
<a href="#repos">分仓库</a><a href="#cases">逐题对比</a><a href="#method">口径</a></nav></header>
<h1>同一批 100 题，首轮交付有何变化？</h1>
<p>v1.1.60 → v1.1.61　·　{len(data["projects"])} 个仓库　·　<code>{base.MODEL}</code>　·　同题复跑，非独立盲测。</p>
<div class="hero"><div class="score"><small>首轮交付率　/　.60 → .61</small>
<strong>{old["delivery_rate"]:.0%} → {new["delivery_rate"]:.0%}</strong>
<b>净变化 {prior.delta(pair["delta_pp"])} 个百分点</b>
<p>{old["delivered"]} / 100 → {new["delivered"]} / 100　·　补测不回填</p></div>
<div class="panel"><h3>.60 未交付的 36 题</h3><div class="metrics">{"".join(metrics)}
<div>两版均可测<b>{pair["measurable"]} / 100</b></div></div></div></div>
<div class="flow">{flow}</div>
<p>两版均可测的题目中，新增交付 {diff["gained"]} 题，回退 {diff["regressed"]} 题。
另有 {diff["unavailable"]} 题至少一次不可测（.60 为 {old["unavailable"]} 题，.61 为 {new["unavailable"]} 题），
不计新增或回退，这部分已确认交付净变化 {prior.delta(pair["unavailable_delta"])} 题。</p>
<section id="legacy" class="panel"><h2>按 .60 首轮未交付原因追踪</h2>
<p>可测回退：.59 交付、.60 未通过。无有效判定：.60 不可测，本轮即使交付也不计入可测新增。
其他未通过：.60 有判定但未通过，且 .59 未交付。</p>
{"".join(notes)}<p>点击组名筛选题目，展开可查观察、假设和改进措施。</p></section>
<section id="runs" class="panel"><h2>四版首轮 · 交付与用量</h2>{first_table(data)}
<p>.61 相比 .60：输入 {usage["input_tokens"]:+,}，输出 {usage["output_tokens"]:+,} token。
含定位与任务内修正；只统计已回报用量，缺失不推算费用。</p></section>
<section id="execution" class="panel"><h2>.61 生成用例与候选筛选</h2>
<div class="metrics runs">{execution}</div>
<p>基线失败用例用于区分目标或边界行为，基线通过用例用于保护原有行为。
执行改变选择指执行结果改变了静态筛选的选择，次数不等于新增交付数。</p>{grade_notes(data)}</section>
<section class="panel" id="repos"><h2>各仓库首轮交付 · .60 → .61</h2>{prior.project_table(data)}</section>
<section id="cases"><h2>逐题对比 · .58 和 .59 仅供参考，变化按 .60 → .61 计算</h2>
<div class="search"><input id="find" type="search" aria-label="搜索题目" placeholder="搜索题号、题面、路径或诊断">
{"".join(filters)}<button id="reset">重置</button><output id="count" aria-live="polite"></output></div>
<div class="group"><p id="empty" hidden>没有匹配的题目，请更改筛选条件。</p>{cases}</div></section>
<aside id="method"><h3>比较口径与限制</h3>{limits}
<p>题面、基线、源码包及测试用例固定。定位后切片摘要不同 {pair["slice_changed"]} 题，
缺少可比切片 {pair["slice_missing"]} 题。切片变化不等于基线变化。</p>
<p>流程：<code>{old["profile"]} / {old["index_policy"]}</code> → <code>{new["profile"]} / {new["index_policy"]}</code></p>
<p>冻结清单 SHA-256　<code>{data["manifest_sha256"]}</code></p></aside></main><script>{v6.SCRIPT}</script></body></html>"""


def publish(history, old, new, out, *, diagnostics, evidence=None):
    targets = {ext: Path(str(out) + ext) for ext in (".json", ".html")}
    inputs = {path.resolve() for path in (history, old, new, diagnostics)}
    if evidence:
        inputs.add(evidence.resolve())
    require(
        all(
            p.resolve() not in inputs and not p.is_symlink() and not p.is_dir()
            for p in targets.values()
        ),
        "output would replace input or invalid path",
    )
    try:
        fresh = prior.read(new)
        data = compare(
            prior.read(history),
            prior.read(old),
            fresh,
            diagnostics=prior.read(diagnostics),
        )
        if evidence:
            link_grades(data, fresh, evidence)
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
    parser.add_argument("history", type=Path, help="v1.1.60 Comparison JSON")
    parser.add_argument("old", type=Path, help="v1.1.60 Sol100 JSON")
    parser.add_argument("new", type=Path, help="v1.1.61 Sol100 JSON")
    parser.add_argument("--out", type=Path, required=True, help="output filename prefix")
    parser.add_argument(
        "--diagnostics", type=Path, required=True, help="36 pre-scoring annotations"
    )
    parser.add_argument("--evidence", type=Path, help="Optional matching v7 Sol100 evidence zip")
    args = parser.parse_args()
    try:
        result = publish(
            args.history,
            args.old,
            args.new,
            args.out,
            diagnostics=args.diagnostics,
            evidence=args.evidence,
        )
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print("first", result["paired"])
    print("usage delta", result["usage_delta"])
    print("execution", result["new_first"]["execution"])
    for key, group in result["groups"].items():
        print(key, group["delivered"], "/", group["planned"])
