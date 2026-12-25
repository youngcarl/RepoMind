"""Offline Sol100: compare matched v1.1.62 vs v1.1.63 winners and audit false greens."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import zipfile
from collections import Counter, defaultdict
from hashlib import sha256
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import oss100_compare_v8 as v8  # noqa: E402

v6, v7, prior, base, require = v8.v6, v8.v7, v8.prior, v8.base, v8.require
report = prior.report
# Canonical JSON fingerprints of the previous comparison and public first run.
HISTORY_PIN = "42ba808f9544e507e503afd7a6c7dafb22254b618a69c5076ae88bd2e4e0b89b"
OLD_PIN = "01ee68c778763e49956eb5eec13833300da206c3e70a5acbd54eeb475bbb95dc"
PROFILE = "contract-v9"
GROUPS = {"regression": "上轮回退", "other": "其余未交付"}
COUNTS = {"regression": 4, "other": 26}
REFERENCES = ("v58_first", "v59_first", "v60_first")
VERSIONS = {**{k: "." + k[1:3] for k in (*REFERENCES, "v61_first")}, "old": ".62", "new": ".63"}
LIMITS = [
    *v7.LIMITS[:3],
    "按 .62 首轮未交付的题目分组；观察与待证假设不参与排序或计分。",
    "统计胜出候选的首次上游判定，不把交付复验当作第二次候选评分。未送评的候选不推算结果。",
    "自动测试与评分可能覆盖不同的输入；自测全绿不等于问题已解决。",
    v7.LIMITS[-1],
]


def annotations(history, diagnostics):
    expected = {
        r["id"]: "regression" if r["old"]["ok"] else "other"
        for r in history["results"]
        if not r["new"]["ok"]
    }
    require(
        Counter(expected.values()) == COUNTS
        and type(diagnostics) is list
        and len(diagnostics) == len(expected),
        "expected diagnostics for all 30 non-deliveries",
    )
    notes = {}
    for item in diagnostics:
        require(
            type(item) is dict
            and set(item) == set(v6.NOTE_FIELDS)
            and all(type(v) is str and v.strip() for v in item.values())
            and item["id"] not in notes
            and expected.get(item["id"]) == item["group"],
            "mismatched diagnostic",
        )
        notes[item["id"]] = base.select(item, v6.NOTE_FIELDS)
    return notes


def audit_signals(rows, reported, key):
    """One observation per graded winner; never infer a grade from delivery status."""
    counts = Counter(
        dict(
            graded=0,
            green=0,
            green_failed=0,
            not_green_passed=0,
            independent=0,
            upstream=0,
            affected=0,
            repeated=0,
        )
    )
    for row in rows:
        missed = []
        for index, grade in enumerate(row.get("grades", ()), 1):
            if grade not in ("passed", "independent", "upstream"):
                continue
            turn = row["execution"]["rounds"][index - 1]
            result = turn["results"][turn["selected"]]
            if not result:
                continue
            counts["graded"] += 1
            if result == ["pass"] * 3:
                counts["green"] += 1
                if grade != "passed":
                    counts["green_failed"] += 1
                    counts[grade] += 1
                    missed.append(index)
            else:
                counts["not_green_passed"] += int(grade == "passed")
        counts["affected"] += int(bool(missed))
        counts["repeated"] += int(len(missed) > 1)
        row[key] = missed
    for field in ("graded", "green", "green_failed", "not_green_passed"):
        require(counts[field] == reported.get(field, 0), "probe grade totals mismatch")
    return dict(counts)


def validate_new(batch, tasks, archives, reports):
    totals = v7.validate_batch(batch, PROFILE, tasks, archives, reports)
    rows = batch["results"]
    for r in rows:
        verify_row(r)
    for name, summary in (
        ("execution", report.execution_summary),
        ("challenge", report.challenge_summary),
        ("contract", report.contract_summary),
    ):
        counts = summary(rows)
        require(
            prior.canonical(batch.get(name)) == prior.canonical(counts), f"{name} totals mismatch"
        )
        totals[name] = counts
    return totals


def compare(history, old, new, *, diagnostics):
    require(
        v6.fingerprint(history) == HISTORY_PIN and v6.fingerprint(old) == OLD_PIN,
        "v1.1.62 release mismatch",
    )
    require(type(new) is list and len(new) == 1, "expected one new batch")
    notes = annotations(history, diagnostics)
    tasks = {
        r[k]["task"] for r in history["results"] for k in (*REFERENCES, "old") if "task" in r[k]
    }
    reports = {history[k]["report_sha256"] for k in (*REFERENCES, "old_first")}
    archives = set()
    previous = v8.validate_new(old[0], tasks, archives, reports)
    require(prior.canonical(previous) == prior.canonical(history["new_first"]), "history mismatch")
    fresh = validate_new(new[0], tasks, archives, reports)
    past = [dict(h) for h in history["results"]]
    old_signals = audit_signals(past, history["probe_grades"], "old_misses")
    rows, projects, groups, categories = [], defaultdict(list), defaultdict(list), defaultdict(list)
    for h, a, b in zip(past, old[0]["results"], new[0]["results"], strict=True):
        old_summary = v6.summarize(a)
        require(
            h["id"] == a["id"] == b["id"]
            and prior.canonical(h["new"]) == prior.canonical(old_summary),
            "history row mismatch",
        )
        r = base.select(a, ("id", "issue", "question", "project", "target", "revision"))
        r.update(
            base.select(h, REFERENCES),
            v61_first=h["old"],
            old=old_summary,
            new=v6.summarize(b),
            old_misses=h["old_misses"],
            old_grades=h.get("grades", []),
            execution=b["execution"],
            challenge=b["challenge"],
            contract=b["contract"],
            challenge_counts=report.challenge_summary([b]),
            transition=prior.transition(a, b),
            slice_changed=a["base"] != b["base"] if "base" in a and "base" in b else None,
        )
        if detail := notes.get(r["id"]):
            r["diagnostic"] = detail
            groups[detail["group"]].append(r)
            categories[detail["category"]].append(r)
        projects[r["project"]].append(r)
        rows.append(r)
    pair = prior.paired(rows)
    pair["measurable"] = len(rows) - pair["transitions"]["unavailable"]
    return dict(
        model=base.MODEL,
        manifest_sha256=report.PIN,
        versions=["1.1.62", "1.1.63"],
        limitations=LIMITS,
        **base.select(history, REFERENCES),
        v61_first=history["old_first"],
        old_first=previous,
        new_first=fresh,
        paired=pair,
        usage_delta={k: fresh["total_usage"][k] - previous["total_usage"][k] for k in base.METRICS},
        groups={k: v6.group_stats(groups[k]) for k in GROUPS},
        categories={k: v6.group_stats(v) for k, v in sorted(categories.items())},
        projects={k: prior.paired(v) for k, v in sorted(projects.items())},
        old_signals=old_signals,
        results=rows,
    )


def link_grades(data, new, evidence):
    # v8 binds each upstream judgment to a selected diff and checks failed delivery replays.
    v8.link_grades(data, new, evidence)
    with zipfile.ZipFile(evidence) as z:
        for item in new[0]["results"]:
            prefix = f"first/{item['id']}/"
            for key in ("budget", "screening", "contract"):
                file = z.getinfo(prefix + key + ".json")
                require(file.file_size <= 4 << 20, "oversized trace")
                record = json.loads(z.read(file).decode("utf8"), object_pairs_hook=base.unique)
                require(
                    prior.canonical(record) == prior.canonical(item[key]),
                    "mismatched " + key + " file",
                )
            for key, name in (("patch", "candidate.patch"), ("archive", "review.zip")):
                if key not in item:
                    continue
                file = z.getinfo(prefix + name)
                require(
                    0 < file.file_size <= base.MAX_ARCHIVE_BYTES
                    and sha256(z.read(file)).hexdigest() == item[key],
                    "mismatched " + name,
                )
    rows = data["results"]
    data["signal_quality"] = v8.signal_quality(rows)
    # The challenge strategy is a v8 counterfactual for compatibility. The actual
    # corrective hint sent to the patcher comes from the contract trace.
    strategy_counts = defaultdict(Counter)
    for row in rows:
        if key := row["contract"].get("strategy"):
            strategy_counts[key]["attempts"] += 1
            strategy_counts[key]["delivered"] += int(row["new"]["ok"])
    data["contract_strategies"] = dict(sorted(strategy_counts.items()))
    data["new_signals"] = audit_signals(rows, data["probe_grades"], "new_misses")
    data["extra_signals"] = extra_signals(rows, data["new_signals"])
    overlap = [r for r in rows if r["old_misses"]]
    data["old_miss_cohort"] = dict(
        planned=len(overlap),
        delivered=sum(r["new"]["ok"] for r in overlap),
        repeated=sum(bool(r["new_misses"]) for r in overlap),
        previously_delivered=sum(r["old"]["ok"] for r in overlap),
    )


def verify_row(row):
    """Reuse the evaluator's public rank rules; the report never executes probe code."""
    trace, challenge, contract = (row.get(k) for k in ("execution", "challenge", "contract"))
    require(all(type(q) is dict for q in (trace, challenge, contract)), "missing trace")
    screening = report.verify_screen(row["screening"], row["budget"], row["ok"])
    shape = {}
    for record, n in ((trace, 3), (contract, 2)):
        if not record:
            continue
        require(type(record["probes"]) is list and len(record["probes"]) == n, "probe count")
        for probe in record["probes"]:
            source = probe["source"]
            require(
                set(probe) == {"source", "sha256"}
                and prior.digest(probe["sha256"])
                and (
                    source is None
                    or (
                        type(source) is str
                        and sha256(source.encode()).hexdigest() == probe["sha256"]
                    )
                ),
                "invalid probe digest",
            )
    if trace:
        require(set(trace) == {"baseline", "rounds", "probes"}, "probe fields")
        shape = dict(
            tests=[p["source"] if p["source"] is not None else "redacted" for p in trace["probes"]],
            baseline=trace["baseline"],
            rounds=trace["rounds"],
        )
    report.verify_execution(shape, screening, row, challenge=challenge, contract=contract)


def extra_signals(rows, green):
    """Partition the same three-green winners. Unknown is not a detection."""
    groups = {
        key: Counter(graded=0, passed=0, independent=0, upstream=0)
        for key in ("five_green", "extra_red", "extra_unknown")
    }
    for row in rows:
        red = []
        for i, grade in enumerate(row.get("grades", ())):
            if grade not in ("passed", "independent", "upstream"):
                continue
            turn = row["execution"]["rounds"][i]
            winner = turn["selected"]
            if turn["results"][winner] != ["pass"] * 3:
                continue
            added = row["contract"]["rounds"][i]["results"][winner]
            if added == ["pass"] * 2:
                key = "five_green"
            elif added and any(s in ("assertion", "exception") for s in added):
                key = "extra_red"
                red.append(i + 1)
            else:
                key = "extra_unknown"
            groups[key]["graded"] += 1
            groups[key][grade] += 1
        row["extra_red"] = red
    require(
        sum(g["graded"] for g in groups.values()) == green["green"]
        and sum(g["independent"] + g["upstream"] for g in groups.values()) == green["green_failed"],
        "inconsistent three-probe and five-probe totals",
    )
    return groups


LABELS = {
    "pass": "通过",
    "assertion": "断言失败",
    "exception": "运行异常",
    "invalid": "用例无效",
    "error": "执行不可用",
}
EXTRA_LABELS = {
    "five_green": "五项全绿",
    "extra_red": "新增检查至少一项红",
    "extra_unknown": "新增检查无红但不可判",
}
CONTRACT = {
    "tasks": "生成额外检查",
    "bridged": "引入跨模块证据",
    "tests": "额外脚本",
    "swaps": "新增检查改变选择",
    "repairs": "策略修正",
}
MISS_OPTIONS = {"yes": "有误判", "no": "无误判记录"}


def ratio(n, d):
    return f"{n}/{d} · {n / d:.1%}" if d else "无可比轮次"


def accuracy(data):
    rows = []
    for version, key, flag in ((".62", "old_signals", "before"), (".63", "new_signals", "after")):
        s = data[key]
        rows.append(f"""<tr><th>{version}</th><td>{s["graded"]}</td><td>{s["green"]}</td>
        <td>{s["independent"]}</td><td>{s["upstream"]}</td>
        <td><b>{ratio(s["green_failed"], s["green"])}</b></td>
        <td>{s["not_green_passed"]}</td>
        <td><button data-{flag}="yes">{s["affected"]} 题 ↘</button></td>
        <td>{s["repeated"]}</td></tr>""")
    details = []
    for key, label in EXTRA_LABELS.items():
        x = data["extra_signals"][key]
        details.append(f"""<tr><th>{label}</th><td>{x["graded"]}</td><td>{x["passed"]}</td>
          <td>{x["independent"]}</td><td>{x["upstream"]}</td>
          <td>{ratio(x["independent"] + x["upstream"], x["graded"])}</td></tr>""")
    prior_miss = data["old_miss_cohort"]
    return f"""<section id="signals" class="panel"><h2>自测全绿，为什么上游仍然拒绝？</h2>
    <p>同口径：只比较有上游行为判定的胜出补丁，按每轮的复现、边界、兼容三项计算。误判占比为全绿却未通过上游的轮数除以全绿轮数。点击题数可查看每一题。</p>
    <div class="scroll"><table><thead><tr><th>版本</th><th>判分轮</th><th>三项全绿</th>
    <th>绿但未修复</th><th>绿但回归</th><th>误判 / 全绿</th><th>非全绿但上游通过</th>
    <th>涉及误判</th><th>重复误判题数</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>
    <p>.62 发生误判的 {prior_miss["planned"]} 道题中，当时已有 {prior_miss["previously_delivered"]} 道最终交付；
    .63 交付 {prior_miss["delivered"]} 道，仍出现误判 {prior_miss["repeated"]} 道。轮次不能当成题数，后续修正通过也保留之前的误判记录。</p>
    <h3>只看 .63 的三项全绿轮次，额外两项能识别哪些偏差？</h3>
    <div class="scroll"><table><thead><tr><th>新增检查结果</th><th>判分轮</th><th>上游通过</th>
    <th>未修复</th><th>回归</th><th>上游未过 / 组内轮次</th></tr></thead>
    <tbody>{"".join(details)}</tbody></table></div>
    <p>新增两项同时通过才算五项全绿。断言失败或运行异常为红；无效脚本、不可执行或缺失结果不视为检出。上游通过但新增项红，也可能是检查的预期不正确。五项与三项覆盖不同，不用扩大后的口径替代历史基线。</p></section>"""


FACETS = {
    "roundtrip": "往返转换",
    "ordering": "顺序与重复",
    "validation": "校验与异常",
    "dispatch": "入口与派发",
    "representation": "格式保真",
    "state": "状态变化",
    "boundary": "边界值",
    "interface": "接口约定",
}
STRATEGIES = {
    "anchor": "重建编辑锚点",
    "preserve": "收窄影响范围",
    "consumer": "检查下游消费路径",
    "shared_assumption": "重审候选共同假设",
    "missing_requirement": "补全隐含约束",
    "reconstruct": "重建行为约定",
}


def probe_panel(data):
    def metrics(key, labels):
        return "".join(
            f'<div data-metric="{k}">{v}<b>{data["new_first"][key][k]}</b></div>'
            for k, v in labels.items()
        )

    repairs = "　".join(
        f"{escape(STRATEGIES.get(k, k))} {s['delivered']}/{s['attempts']}"
        for k, s in data["contract_strategies"].items()
    )
    s = Counter(data["probe_grades"])
    return f"""<section id="execution" class="panel"><h2>.63 候选筛选 · 原三项统计</h2>
    <div class="metrics runs">{metrics("execution", v8.EXECUTION)}</div>
    <p>有上游行为判定的换选 {s["swaps"]} 次，其中 {s["swap_passed"]} 次首次上游通过。落选补丁未经上游判定，不能据此计算净增交付。</p>
    <h3>按实际修正策略统计 · 交付 / 触发</h3><p>{repairs or "无修正"}</p>
    <p>策略由失败轨迹触发。各组问题难度不同，不是独立对照实验。</p></section>
    <section id="challenge" class="panel"><h2>.63 变异与兼容差分</h2>
    <div class="metrics runs">{metrics("challenge", v8.CHALLENGE)}</div>
    <p>兼容偏差按候选比较次数统计，并非上游回归题数。测试检出变异不证明补丁正确，存活也可能代表等价变异。两处静态换选统计不相加。</p></section>"""


def contract_detail(record):
    if not record:
        return "<p>未生成额外检查。</p>"

    def values(pair):
        return " / ".join(LABELS[s] for s in pair) if pair else "未进入执行"

    content = [f"<p>原版：{values(record['baseline'])}</p>"]
    for i, t in enumerate(record["rounds"], 1):
        before, after = "AB"[t["prior"]], "AB"[t["selected"]]
        content.append(f"""<p>第 {i} 轮　A：{values(t["results"][0])}　
        B：{values(t["results"][1])}　原排序 → 最终：{before} → {after}</p>""")
    for kind, p in zip(("迁移行为", "兼容约束"), record["probes"], strict=True):
        content.append(f"<h4>{kind}</h4><pre>{escape(p['source'] or '脚本已隐藏')}</pre>")
    facets = "、".join(escape(FACETS.get(s, s)) for s in record["facets"]) or "无"
    paths = "、".join(escape(s) for s in record["bridges"]) or "无"
    strategy = escape(STRATEGIES.get(record["strategy"], record["strategy"] or "未调整"))
    return f"""<div class="contract"><h3>额外检查 · 迁移行为 / 兼容约束</h3>
    <p>跨模块上下文：{paths}<br>推断维度：{facets}<br>修正策略：{strategy}</p>
    {"".join(content)}</div>"""


def article(row):
    note = row.get("diagnostic")
    cohort, category, badge, detail = "", "", "", ""
    if note:
        cohort, category = note["group"], escape(note["category"])
        badge = f'<small class="cohort">{GROUPS[cohort]} · {category}</small>'
        detail = f"""<div class="observation"><h3>.62 观察</h3><p>{escape(note["observation"])}</p>
        <h3>待验证假设</h3><p>{escape(note["hypothesis"])}</p>
        <h3>改进措施</h3><p>{escape(note["action"])}</p></div>"""
    tags = "".join(
        f'<span class="tag {row[k]["status"]}">{version} · {escape(row[k]["outcome"])}</span>'
        for k, version in VERSIONS.items()
    )
    flags = []
    for suffix, key in ((".62", "old_misses"), (".63", "new_misses")):
        if row[key]:
            flags.append(
                f'<small class="miss">{suffix} 误判 · 第 {"、".join(map(str, row[key]))} 轮</small>'
            )
    state = row["transition"]
    if row["old_misses"]:
        previous = "、".join(
            f"第 {i} 轮：{v7.GRADES[row['old_grades'][i - 1]]}" for i in row["old_misses"]
        )
        detail += f"<p>.62 三项全绿却未通过上游测试：{previous}。</p>"
    legacy = dict(row, challenge=dict(row["challenge"], strategy=None))
    if not row["challenge"]:
        legacy["challenge"] = {}
    return f"""<article data-project="{escape(row["project"])}" data-state="{state}" data-cohort="{cohort}"
    data-category="{category}" data-before="{"yes" if row["old_misses"] else "no"}"
    data-after="{"yes" if row["new_misses"] else "no"}">
    <a href="{escape(row["issue"])}" target="_blank" rel="noopener noreferrer">{escape(row["id"])} ↗</a>
    {badge} {" ".join(flags)}
    <div class="row"><div class="title">{escape(row["question"].strip().splitlines()[0])}
    <code>{escape(row["target"])}</code></div>{tags}<span class="tag {state}">{prior.LABELS[state]}</span></div>
    <details><summary>展开{"诊断、" if note else ""}题面与 .63 候选测试</summary>{detail}
    <pre>{escape(row["question"])}</pre>{v8.challenge_detail(legacy)}
    {v7.execution_table(row["execution"], row.get("grades", ()))}
    {contract_detail(row["contract"])}
    <div class="meta"><code>基线 {escape(row["revision"])}</code></div></details></article>"""


def runs(data):
    body = []
    for key, suffix in VERSIONS.items():
        stats = data[key if key.endswith("_first") else key + "_first"]
        u = stats["total_usage"]
        vals = (
            stats["delivered"],
            stats["first_edit_deliveries"],
            stats["failed"],
            stats["unavailable"],
            stats["repairs"],
            f"{u['reported_calls']} / {u['calls']}",
            f"{u['input_tokens']:,}",
            f"{u['output_tokens']:,}",
        )
        cells = "".join(f"<td>{v}</td>" for v in vals)
        body.append(f"<tr><th>v1.1{suffix}</th>{cells}</tr>")
    return f"""<div class="scroll"><table><thead><tr><th>版本</th><th>已交付</th><th>无需修正</th>
    <th>未通过</th><th>不可测</th><th>触发修正</th><th>回执 / 调用</th>
    <th>输入 token</th><th>输出 token</th></tr></thead><tbody>{"".join(body)}</tbody></table></div>"""


def filters(data):
    selectors = []
    for field, label, choices in (
        ("project", "仓库", {k: k for k in data["projects"]}),
        ("state", "变化", prior.LABELS),
        ("cohort", "分组", GROUPS),
        ("category", "诊断类别", {k: k for k in data["categories"]}),
        ("before", ".62 误判", MISS_OPTIONS),
        ("after", ".63 误判", MISS_OPTIONS),
    ):
        options = "".join(
            f'<option value="{escape(k)}">{label} · {escape(v)}</option>'
            for k, v in choices.items()
        )
        selectors.append(
            f'<select id="{field}" aria-label="{label}"><option value="">全部{label}</option>{options}</select>'
        )
    return "".join(selectors)


STYLE = """
.panel{margin:18px 0}.miss{display:inline-block;color:#8b3626;background:#ffebe4;padding:2px 7px;border-radius:6px}
.row{grid-template-columns:minmax(0,1fr) repeat(6,110px) 88px}
.contract{overflow-wrap:anywhere}.contract pre{white-space:pre-wrap;overflow-wrap:anywhere}
#signals button{white-space:nowrap}#signals .scroll{overflow-x:auto}#signals table{white-space:nowrap}
.search input{flex:1;min-width:0}
@media(max-width:1130px){.row{grid-template-columns:repeat(4,minmax(0,1fr))}.row>.title{grid-column:1/-1;grid-row:1}}
@media(max-width:760px){.row,.search{grid-template-columns:repeat(2,minmax(0,1fr))}.search select{max-width:100%}}
"""
SCRIPT = v6.SCRIPT.replace('"cohort","category"', '"cohort","category","before","after"')


def render(data):
    a, b, pair = data["old_first"], data["new_first"], data["paired"]
    usage = data["usage_delta"]
    flow = "".join(
        f'<button class="{k}" data-state="{k}">{prior.LABELS[k]} ↘<b>{n}</b></button>'
        for k, n in pair["transitions"].items()
    )
    legacy = "".join(
        f'<p><button data-cohort="{group}">{GROUPS[group]} {s["planned"]} 题 ↘</button>'
        f"　交付 {s['delivered']}，未通过 {s['failed']}，不可测 {s['unavailable']}</p>"
        for group, s in data["groups"].items()
    )
    metrics = "".join(
        f'<div data-metric="{k}">{title}<b>{b["contract"][k]}</b></div>'
        for k, title in CONTRACT.items()
    )
    limits = "".join(f"<p>{escape(line)}</p>" for line in data["limitations"])
    cases = "".join(article(r) for r in data["results"])
    probes = probe_panel(data)
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>RepoMind · 100 题首轮复跑 · 1.1.62 → 1.1.63</title>
<style>{base.STYLE}{prior.STYLE}{v6.STYLE}{v7.STYLE}{v8.STYLE}{STYLE}</style></head><body><main>
<header><div class="brand"><span class="mark">R/</span>RepoMind</div><small>SOL 100　/　FIRST VS FIRST</small>
<nav><a href="#signals">自测误判</a><a href="#runs">六版用量</a><a href="#contracts">跨模块检查</a>
<a href="#execution">候选筛选</a><a href="#repos">仓库</a><a href="#cases">逐题对比</a><a href="#method">口径</a></nav></header>
<h1>同一批 100 题：交付率和自测误判</h1>
<p>v1.1.62 → v1.1.63　·　{len(data["projects"])} 个仓库　·　<code>{base.MODEL}</code>　·　同题复跑，非独立盲测。</p>
<div class="hero"><div class="score"><small>首轮完整交付率　/　.62 → .63</small>
<strong>{a["delivery_rate"]:.0%} → {b["delivery_rate"]:.0%}</strong>
<b>净变化 {prior.delta(pair["delta_pp"])} 个百分点</b>
<p>{a["delivered"]} / 100 → {b["delivered"]} / 100　·　补测不回填</p></div>
<div id="legacy" class="panel"><h3>.62 首轮未交付的 30 题</h3>{legacy}
<p>回退指 .61 已交付、.62 未交付。点击组名可筛选观察与假设。</p></div></div>
<div class="flow">{flow}</div>
<p>两版均可测 {pair["measurable"]} 题。其余题不算新增或回退；这些题的已确认交付净变化 {prior.delta(pair["unavailable_delta"])} 题。</p>
{accuracy(data)}
<section id="runs" class="panel"><h2>六版首轮 · 交付与用量</h2>{runs(data)}
<p>.63 相比 .62：调用 {usage["calls"]:+,} 次，输入 {usage["input_tokens"]:+,}，输出 {usage["output_tokens"]:+,} token。
含定位与任务内修正；仅统计已回报用量。</p></section>
<section id="contracts" class="panel"><h2>跨模块证据与隐含约束</h2>
<div class="metrics runs">{metrics}</div>
<p>额外检查分别针对迁移行为和兼容约束。换选按同轮原三项排序与五项排序比较，不能与静态排序的换选数相加。</p></section>
{probes}
<section class="panel" id="repos"><h2>各仓库交付 · .62 → .63</h2>{prior.project_table(data)}</section>
<section id="cases"><h2>逐题对比 · .58 至 .61 仅供参考，变化按 .62 → .63 计算</h2>
<div class="search"><input id="find" type="search" aria-label="搜索题目" placeholder="搜索题号、题面、路径或诊断">
{filters(data)}<button id="reset">重置</button><output id="count" aria-live="polite"></output></div>
<div class="group"><p id="empty" hidden>没有匹配的题目，请更改筛选条件。</p>{cases}</div></section>
<aside id="method"><h3>比较口径与限制</h3>{limits}
<p>定位后切片摘要不同 {pair["slice_changed"]} 题，缺少可比切片 {pair["slice_missing"]} 题。切片变化不等于基线变化。</p>
<p>流程：<code>{a["profile"]} / {a["index_policy"]}</code> → <code>{b["profile"]} / {b["index_policy"]}</code></p>
<p>冻结清单 SHA-256　<code>{data["manifest_sha256"]}</code></p></aside></main><script>{SCRIPT}</script></body></html>"""


def publish(history, old, new, out, *, diagnostics, evidence):
    targets = {ext: Path(str(out) + ext) for ext in (".json", ".html")}
    sources = {p.resolve() for p in (history, old, new, diagnostics, evidence)}
    require(
        all(
            p.resolve() not in sources and not p.is_symlink() and not p.is_dir()
            for p in targets.values()
        ),
        "unsafe comparison output",
    )
    try:
        fresh = prior.read(new)
        data = compare(
            prior.read(history), prior.read(old), fresh, diagnostics=prior.read(diagnostics)
        )
        link_grades(data, fresh, evidence)
        outputs = {".json": base.encode(data), ".html": render(data).encode()}
    except (
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
        OverflowError,
        zipfile.BadZipFile,
    ) as exc:
        raise ValueError("invalid Sol100 export") from exc
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        stem = Path(tmp) / "comparison"
        for ext, content in outputs.items():
            stem.with_suffix(ext).write_bytes(content)
        for ext, path in targets.items():
            os.replace(stem.with_suffix(ext), path)
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("history", type=Path, help="v1.1.62 Comparison JSON")
    parser.add_argument("old", type=Path, help="v1.1.62 Sol100 JSON")
    parser.add_argument("new", type=Path, help="v1.1.63 Sol100 JSON")
    parser.add_argument("--out", type=Path, required=True, help="comparison prefix")
    parser.add_argument(
        "--diagnostics", type=Path, required=True, help="30 previous non-deliveries"
    )
    parser.add_argument("--evidence", type=Path, required=True, help="new first-run Sol100 ZIP")
    args = parser.parse_args()
    try:
        result = publish(**vars(args))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    for key in (
        "paired",
        "usage_delta",
        "old_signals",
        "new_signals",
        "old_miss_cohort",
        "extra_signals",
        "contract_strategies",
    ):
        print(key, result[key])
    for key, group in result["groups"].items():
        print(key, group["delivered"], "/", group["planned"])
