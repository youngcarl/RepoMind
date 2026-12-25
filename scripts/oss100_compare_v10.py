"""Offline Sol100: compare matched v1.1.63 vs v1.1.64 winners and audit false greens."""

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
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))
from repomind.probe_rank import RED  # noqa: E402
from repomind.test_judge import TRUST  # noqa: E402

from scripts import oss100_compare_v9 as v9  # noqa: E402

v6, v7, v8 = v9.v6, v9.v7, v9.v8
prior, base, require, report = v9.prior, v9.base, v9.require, v9.report
# Canonical fingerprints, not platform-dependent raw file bytes.
HISTORY_PIN = "10db08d33d00dee834590a57db41cefb428ffc1acdda038c46e410843c624b14"
OLD_PIN = "4416fc3240e640a0225101fd46ce620cb8dfaa83349ce73d50200111c5383d56"
PROFILE = "judge-v10"
GROUPS = {"regression": "上轮回退", "unavailable": "上轮不可测", "other": "其余未交付"}
COUNTS = {"regression": 4, "unavailable": 1, "other": 23}
REFERENCES = (*v9.REFERENCES, "v61_first")
VERSIONS = {**{k: "." + k[1:3] for k in (*REFERENCES, "v62_first")}, "old": ".63", "new": ".64"}
LIMITS = [
    *v7.LIMITS[:3],
    "按 .63 首轮未交付的题目分组；不可测不等同于解题失败。诊断仅用于解释，不参与排序或判分。",
    *v9.LIMITS[4:-1],
    "可信度是确定性的排序权重，不是正确率。源证据仅校验导出记录，未重新下载或执行对应仓库。",
    v7.LIMITS[-1],
]
SLOTS = ("问题复现", "边界", "兼容", "迁移行为", "兼容约束", "竞争解释", "相邻回归")
GRADED = ("passed", "independent", "upstream")


def annotations(history, diagnostics):
    expected = {}
    for r in history["results"]:
        if r["new"]["ok"]:
            continue
        if r["new"]["status"] == "unavailable":
            group = "unavailable"
        else:
            group = "regression" if r["transition"] == "regressed" else "other"
        expected[r["id"]] = group
    require(
        Counter(expected.values()) == COUNTS
        and type(diagnostics) is list
        and len(diagnostics) == len(expected),
        "expected diagnostics for all 28 non-deliveries",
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


def validate_new(batch, tasks, archives, reports):
    totals = v7.validate_batch(batch, PROFILE, tasks, archives, reports)
    rows = batch["results"]
    for r in rows:
        verify_row(r)
    for name, summary in (
        ("execution", report.execution_summary),
        ("challenge", report.challenge_summary),
        ("contract", report.contract_summary),
        ("judge", report.judge_summary),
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
        "v1.1.63 release mismatch",
    )
    require(type(new) is list and len(new) == 1, "expected one new batch")
    notes = annotations(history, diagnostics)
    tasks = {
        r[k]["task"] for r in history["results"] for k in (*REFERENCES, "old") if "task" in r[k]
    }
    reports = {history[k]["report_sha256"] for k in (*REFERENCES, "old_first")}
    archives = set()
    previous = v9.validate_new(old[0], tasks, archives, reports)
    require(prior.canonical(previous) == prior.canonical(history["new_first"]), "history mismatch")
    fresh = validate_new(new[0], tasks, archives, reports)
    past = [dict(h) for h in history["results"]]
    old_signals = v9.audit_signals(past, history["probe_grades"], "old_misses")
    old_extra = v9.extra_signals(past, old_signals)
    require(
        old_signals == history["new_signals"] and old_extra == history["extra_signals"],
        "history signal mismatch",
    )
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
            v62_first=h["old"],
            old=old_summary,
            new=v6.summarize(b),
            old_misses=h["old_misses"],
            old_grades=h.get("grades", []),
            old_five=misses(h, 5),
            execution=b["execution"],
            challenge=b["challenge"],
            contract=b["contract"],
            judge=b["judge"],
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
        versions=["1.1.63", "1.1.64"],
        limitations=LIMITS,
        **base.select(history, REFERENCES),
        v62_first=history["old_first"],
        old_first=previous,
        new_first=fresh,
        paired=pair,
        usage_delta={k: fresh["total_usage"][k] - previous["total_usage"][k] for k in base.METRICS},
        groups={k: v6.group_stats(groups[k]) for k in GROUPS},
        categories={k: v6.group_stats(v) for k, v in sorted(categories.items())},
        projects={k: prior.paired(v) for k, v in sorted(projects.items())},
        old_signals=old_signals,
        old_extra_signals=old_extra,
        results=rows,
    )


def verify_row(row):
    """Reuse the evaluator's public rank rules; the report never executes probe code."""
    trace, challenge, contract, judge = (
        row.get(k) for k in ("execution", "challenge", "contract", "judge")
    )
    require(all(type(q) is dict for q in (trace, challenge, contract, judge)), "missing trace")
    screening = report.verify_screen(row["screening"], row["budget"], row["ok"])
    shape = {}
    for record, n in ((trace, 3), (contract, 2), (judge, 2)):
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
                        and not base.indexer.is_sensitive(source)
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
    report.verify_execution(
        shape, screening, row, challenge=challenge, contract=contract, judge=judge
    )


def winners(row, n=7):
    """Align graded winners only. Never attribute a grade to a runner-up or retry."""
    for i, grade in enumerate(row.get("grades", ())):
        if grade not in GRADED:
            continue
        turn = row["execution"]["rounds"][i]
        selected = turn["selected"]
        result = turn["results"][selected]
        if not result:
            continue
        vals = result + row["contract"]["rounds"][i]["results"][selected]
        if n == 7:
            vals += row["judge"]["rounds"][i]["results"][selected]
        yield i + 1, grade, vals


def misses(row, n):
    return [
        i for i, grade, results in winners(row, n) if grade != "passed" and results == ["pass"] * n
    ]


def count_outcome(bucket, res, grade):
    if res == "pass":
        bucket["green"] += 1
        bucket["green_failed"] += int(grade != "passed")
    elif res in RED:
        bucket["red"] += 1
        bucket["red_passed"] += int(grade == "passed")
    else:
        bucket["unknown"] += 1


def band(weight):
    return "trusted" if weight >= TRUST else "weak" if weight else "zero"


def judge_quality(data):
    """Partition five-green winners; measure trusted probe outcomes separately."""
    groups = {
        key: Counter(graded=0, passed=0, independent=0, upstream=0)
        for key in ("seven_green", "extra_red", "extra_unknown")
    }
    slots = [
        Counter(probes=0, trusted=0, green=0, green_failed=0, red=0, red_passed=0, unknown=0)
        for _ in SLOTS
    ]
    bands = {
        k: Counter(probes=0, green=0, green_failed=0, red=0, red_passed=0, unknown=0)
        for k in ("trusted", "weak", "zero")
    }
    swaps = Counter(graded=0, passed=0, independent=0, upstream=0)
    snapshots = 0
    sources = Counter()
    for row in data["results"]:
        row["new_five"] = misses(row, 5)
        row["new_seven"] = misses(row, 7)
        trace = row["judge"]
        if not trace:
            continue
        snapshots += int(trace["snapshot"] is not None)
        sources.update(s["kind"] for s in trace["evidence"])
        for bucket, weight in zip(slots, trace["scores"], strict=True):
            bucket["probes"] += 1
            bands[band(weight)]["probes"] += 1
            bucket["trusted"] += int(weight >= TRUST)
        for index, grade, vals in winners(row):
            decision = trace["rounds"][index - 1]
            if decision["prior"] != decision["selected"]:
                swaps["graded"] += 1
                swaps[grade] += 1
            for bucket, weight, res in zip(slots, trace["scores"], vals, strict=True):
                count_outcome(bands[band(weight)], res, grade)
                if weight >= TRUST:
                    count_outcome(bucket, res, grade)
            if vals[:5] != ["pass"] * 5:
                continue
            if vals[5:] == ["pass"] * 2:
                label = "seven_green"
            elif any(x in RED for x in vals[5:]):
                label = "extra_red"
            else:
                label = "extra_unknown"
            groups[label]["graded"] += 1
            groups[label][grade] += 1
    for k, count in data["extra_signals"]["five_green"].items():
        require(sum(g[k] for g in groups.values()) == count, "five/seven totals mismatch")
    counts = data["new_first"]["judge"]
    require(
        sum(x["trusted"] for x in slots) == counts["trusted"]
        and sum(x["probes"] for x in slots) == counts["tests"]
        and sum(sources.values()) == counts["evidence"]
        and swaps["graded"] <= counts["swaps"],
        "trust totals mismatch",
    )
    swaps["ungraded"] = counts["swaps"] - swaps["graded"]
    data["judge_signals"] = groups
    data["trust"] = dict(
        threshold=TRUST,
        slots=slots,
        snapshots=snapshots,
        sources=dict(sorted(sources.items())),
        bands=bands,
        swaps=swaps,
    )


def link_grades(data, new, evidence):
    # Reuse v7-v9 evidence, replay, winner and budget checks. Also compare the
    # original execution JSON canonically so booleans cannot alias integers.
    v9.link_grades(data, new, evidence)
    with zipfile.ZipFile(evidence) as z:
        for row in new[0]["results"]:
            for key in ("execution", "judge"):
                f = z.getinfo(f"first/{row['id']}/{key}.json")
                require(f.file_size <= 4 << 20, "oversized trace")
                trace = json.loads(z.read(f).decode("utf8"), object_pairs_hook=base.unique)
                require(
                    prior.canonical(trace) == prior.canonical(row[key]),
                    "mismatched " + key + " file",
                )
    judge_quality(data)


MISS_OPTIONS = v9.MISS_OPTIONS
ratio = v9.ratio
JUDGE = {
    "tasks": "独立裁判任务",
    "grounded": "有仓库证据的任务",
    "evidence": "源证据片段",
    "tests": "七项脚本总数",
    "trusted": f"可信脚本 ≥ {TRUST} 分",
    "swaps": "改变五项排序的轮数",
}
SOURCES = {"example": "示例", "consumer": "调用方", "guard": "守卫", "contract": "约定"}


def judge_detail(j):
    if not j:
        return "<p>无独立裁判记录。</p>"
    spans = "".join(
        f"<li><code>{escape(e['path'])}:{e['start']}–{e['end']}</code> · {escape(SOURCES.get(e['kind'], e['kind']))} · <code>{escape(e['sha256'])}</code></li>"
        for e in j["evidence"]
    )
    weights = "　".join(
        f'<span data-weight="{w}">{kind} <b>{w}</b></span>'
        for kind, w in zip(SLOTS, j["scores"], strict=True)
    )
    tests = "".join(
        f"<h4>{kind}</h4><pre>{escape(p['source'] or '脚本已隐藏')}</pre>"
        for kind, p in zip(SLOTS[5:], j["probes"], strict=True)
    )

    def outcomes(vals):
        return " / ".join(v9.LABELS[s] for s in vals) if vals else "未执行"

    rounds = "".join(
        f"<p>第 {i} 轮　A：{outcomes(t['results'][0])}　B：{outcomes(t['results'][1])}　五项排序 → 最终：{'AB'[t['prior']]} → {'AB'[t['selected']]}</p>"
        for i, t in enumerate(j["rounds"], 1)
    )
    return f"""<div class="judge"><h3>独立裁判 · 仓库证据与可信度</h3>
    <ul>{spans or "<li>未提取源证据</li>"}</ul>
    <p>相邻行为快照：<code>{escape(j["snapshot"] or "无可比快照")}</code></p>
    <p>{weights}</p><p>新增两项原版：{outcomes(j["baseline"])}<br>原版七项复测：{outcomes(j["repeat"])}</p>
    {rounds}{tests}</div>"""


def judge_panel(data):
    t = data["trust"]
    metrics = "".join(
        f'<div data-metric="{k}">{v}<b>{data["new_first"]["judge"][k]}</b></div>'
        for k, v in JUDGE.items()
    )
    sources = "　".join(f"{escape(SOURCES.get(k, k))} {v}" for k, v in t["sources"].items())
    table = "".join(
        f"""<tr><th>{label}</th><td>{ratio(b["trusted"], b["probes"])}</td>
        <td>{ratio(b["green_failed"], b["green"])}</td><td>{ratio(b["red_passed"], b["red"])}</td>
        <td>{b["unknown"]}</td></tr>"""
        for label, b in zip(SLOTS, t["slots"], strict=True)
    )
    swaps = t["swaps"]
    labels = {"trusted": f"≥ {TRUST}", "weak": f"1–{TRUST - 1}", "zero": "0"}
    bands = "".join(
        f"""<tr><th>{label}</th><td>{b["probes"]}</td><td>{ratio(b["green_failed"], b["green"])}</td>
        <td>{ratio(b["red_passed"], b["red"])}</td><td>{b["unknown"]}</td></tr>"""
        for label, b in ((v, t["bands"][k]) for k, v in labels.items())
    )
    return f"""<section id="judge" class="panel"><h2>独立裁判 · 仓库行为与可信度</h2>
    <div class="metrics runs">{metrics}</div>
    <p>证据类型：{sources or "无"}。相邻行为快照 {t["snapshots"]} 题。逐题可查看来源路径、行号、摘要及原版复测结果。</p>
    <p>裁判是独立的确定性排序规则，不额外调用模型，不读上游得分。先保留可信的既有行为，再奖励修复；同分沿用五项排序。可信度不是正确概率。</p>
    <p>换选后上游通过 {swaps["passed"]} 轮、未修复 {swaps["independent"]} 轮、回归 {swaps["upstream"]} 轮、无行为判定 {swaps["ungraded"]} 轮。换选前候选没有配对上游分数，不能据此推算净提升。</p>
    <h3>可信度分组 · 按检查与上游判定的配对计数</h3>
    <div class="scroll"><table id="bands"><thead><tr><th>权重</th><th>脚本数</th><th>上游失败 / 检查绿</th><th>上游通过 / 检查红</th>
    <th>检查不可判</th></tr></thead><tbody>{bands}</tbody></table></div>
    <p>同一轮最多贡献七个配对，任务内修正可重复使用脚本；这些观察并不独立。零分或低分脚本没有直接裁判权重。</p>
    <h3>七类检查 · 可信脚本与上游判定</h3>
    <div class="scroll"><table id="slots"><thead><tr><th>检查</th><th>可信 / 生成</th><th>上游失败 / 可信绿</th><th>上游通过 / 可信红</th>
    <th>可信但无判定</th></tr></thead><tbody>{table}</tbody></table></div>
    <p>“可信 / 生成”按脚本计，其余按有上游判定的胜出轮次计。某项通过不代表全部行为正确；与上游不一致仅提示复核，不能直接断言该检查错误。</p></section>"""


def accuracy(data):
    rows = []
    for version, key, flag in ((".63", "old_signals", "before"), (".64", "new_signals", "after")):
        s = data[key]
        rows.append(f"""<tr><th>{version}</th><td>{s["graded"]}</td><td>{s["green"]}</td>
        <td>{s["independent"]}</td><td>{s["upstream"]}</td>
        <td><b>{ratio(s["green_failed"], s["green"])}</b></td>
        <td>{s["not_green_passed"]}</td>
        <td><button data-{flag}="yes">{s["affected"]} 题 ↘</button></td>
        <td>{s["repeated"]}</td></tr>""")
    details = []
    for label, x in (
        (".63 五项全绿", data["old_extra_signals"]["five_green"]),
        (".64 五项全绿", data["extra_signals"]["five_green"]),
        (".64 七项全绿", data["judge_signals"]["seven_green"]),
        (".64 五绿后新增项红", data["judge_signals"]["extra_red"]),
        (".64 五绿后新增项不可判", data["judge_signals"]["extra_unknown"]),
    ):
        details.append(f"""<tr><th>{label}</th><td>{x["graded"]}</td><td>{x["passed"]}</td>
          <td>{x["independent"]}</td><td>{x["upstream"]}</td>
          <td>{ratio(x["independent"] + x["upstream"], x["graded"])}</td></tr>""")
    prior_miss = data["old_miss_cohort"]
    return f"""<section id="signals" class="panel"><h2>自测全绿，为什么上游仍然拒绝？</h2>
    <p>同口径：只比较有上游行为判定的胜出补丁，按每轮的复现、边界、兼容三项计算。误判占比为全绿却未通过上游的轮数除以全绿轮数。点击题数可查看每一题。</p>
    <div class="scroll"><table><thead><tr><th>版本</th><th>判分轮</th><th>三项全绿</th>
    <th>绿但未修复</th><th>绿但回归</th><th>误判 / 全绿</th><th>非全绿但上游通过</th>
    <th>涉及误判</th><th>重复误判题数</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>
    <p>.63 发生误判的 {prior_miss["planned"]} 道题中，当时已有 {prior_miss["previously_delivered"]} 道最终交付；
    .64 交付 {prior_miss["delivered"]} 道，仍出现误判 {prior_miss["repeated"]} 道。轮次不能当成题数，后续修正通过也保留之前的误判记录。</p>
    <h3>五项同口径对比 · .64 新增检查能区分哪些五绿补丁？</h3>
    <div class="scroll"><table><thead><tr><th>新增检查结果</th><th>判分轮</th><th>上游通过</th>
    <th>未修复</th><th>回归</th><th>上游未过 / 组内轮次</th></tr></thead>
    <tbody>{"".join(details)}</tbody></table></div>
    <p>末三行划分 .64 的五绿轮次。新增两项同时通过才算七项全绿，不以高权重替代通过。断言失败或运行异常为红；无效脚本、不可执行或缺失结果不视为检出。上游通过但新增项红，也可能是检查的预期不正确。三、五、七项覆盖不同，不用扩大后的口径替代历史基线。</p></section>"""


def article(row):
    note = row.get("diagnostic")
    cohort, category, badge, detail = "", "", "", ""
    if note:
        cohort, category = note["group"], escape(note["category"])
        badge = f'<small class="cohort">{GROUPS[cohort]} · {category}</small>'
        detail = f"""<div class="observation"><h3>.63 观察</h3><p>{escape(note["observation"])}</p>
        <h3>待验证假设</h3><p>{escape(note["hypothesis"])}</p>
        <h3>改进措施</h3><p>{escape(note["action"])}</p></div>"""
    tags = "".join(
        f'<span class="tag {row[k]["status"]}">{version} · {escape(row[k]["outcome"])}</span>'
        for k, version in VERSIONS.items()
    )
    flags = []
    for suffix, key in (
        (".63", "old_misses"),
        (".64", "new_misses"),
        (".63 五绿", "old_five"),
        (".64 五绿", "new_five"),
        (".64 七绿", "new_seven"),
    ):
        if row[key]:
            flags.append(
                f'<small class="miss">{suffix} 误判 · 第 {"、".join(map(str, row[key]))} 轮</small>'
            )
    state = row["transition"]
    if row["old_misses"]:
        previous = "、".join(
            f"第 {i} 轮：{v7.GRADES[row['old_grades'][i - 1]]}" for i in row["old_misses"]
        )
        detail += f"<p>.63 三项全绿却未通过上游测试：{previous}。</p>"
    legacy = dict(row, challenge=dict(row["challenge"], strategy=None))
    if not row["challenge"]:
        legacy["challenge"] = {}
    return f"""<article data-project="{escape(row["project"])}" data-state="{state}" data-cohort="{cohort}"
    data-category="{category}" data-before="{"yes" if row["old_misses"] else "no"}"
    data-after="{"yes" if row["new_misses"] else "no"}"
    data-five="{"yes" if row["new_five"] else "no"}" data-seven="{"yes" if row["new_seven"] else "no"}">
    <a href="{escape(row["issue"])}" target="_blank" rel="noopener noreferrer">{escape(row["id"])} ↗</a>
    {badge} {" ".join(flags)}
    <div class="row"><div class="title">{escape(row["question"].strip().splitlines()[0])}
    <code>{escape(row["target"])}</code></div>{tags}<span class="tag {state}">{prior.LABELS[state]}</span></div>
    <details><summary>展开{"诊断、" if note else ""}题面与 .64 候选测试</summary>{detail}
    <pre>{escape(row["question"])}</pre>{v8.challenge_detail(legacy)}
    {v7.execution_table(row["execution"], row.get("grades", ()))}
    {v9.contract_detail(row["contract"])}{judge_detail(row["judge"])}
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
        ("before", ".63 三绿误判", MISS_OPTIONS),
        ("after", ".64 三绿误判", MISS_OPTIONS),
        ("five", ".64 五绿误判", MISS_OPTIONS),
        ("seven", ".64 七绿误判", MISS_OPTIONS),
    ):
        options = "".join(
            f'<option value="{escape(k)}">{label} · {escape(v)}</option>'
            for k, v in choices.items()
        )
        selectors.append(
            f'<select id="{field}" aria-label="{label}"><option value="">全部{label}</option>{options}</select>'
        )
    return "".join(selectors)


STYLE = (
    v9.STYLE.replace("repeat(6,110px)", "repeat(7,98px)")
    + """
.judge,.judge code,.judge pre{white-space:normal;overflow-wrap:anywhere}
.judge pre{white-space:pre-wrap}
[data-weight]{display:inline-block}
.search{flex-wrap:wrap}
"""
)
SCRIPT = v9.SCRIPT.replace('"before","after"', '"before","after","five","seven"')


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
        for k, title in v9.CONTRACT.items()
    )
    limits = "".join(f"<p>{escape(line)}</p>" for line in data["limitations"])
    cases = "".join(article(r) for r in data["results"])
    probes = v9.probe_panel(data).replace("<h2>.63 ", "<h2>.64 ")
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>RepoMind · 100 题首轮复跑 · 1.1.63 → 1.1.64</title>
<style>{base.STYLE}{prior.STYLE}{v6.STYLE}{v7.STYLE}{v8.STYLE}{STYLE}</style></head><body><main>
<header><div class="brand"><span class="mark">R/</span>RepoMind</div><small>SOL 100　/　FIRST VS FIRST</small>
<nav><a href="#judge">独立裁判</a><a href="#signals">自测误判</a><a href="#runs">七版用量</a><a href="#contracts">跨模块检查</a>
<a href="#execution">候选筛选</a><a href="#repos">仓库</a><a href="#cases">逐题对比</a><a href="#method">口径</a></nav></header>
<h1>同一批 100 题：交付率和自测误判</h1>
<p>v1.1.63 → v1.1.64　·　{len(data["projects"])} 个仓库　·　<code>{base.MODEL}</code>　·　同题复跑，非独立盲测。</p>
<div class="hero"><div class="score"><small>首轮完整交付率　/　.63 → .64</small>
<strong>{a["delivery_rate"]:.0%} → {b["delivery_rate"]:.0%}</strong>
<b>净变化 {prior.delta(pair["delta_pp"])} 个百分点</b>
<p>{a["delivered"]} / 100 → {b["delivered"]} / 100　·　补测不回填</p></div>
<div id="legacy" class="panel"><h3>.63 首轮未交付的 28 题</h3>{legacy}
<p>回退指 .62 已交付、.63 确认失败。不可测单列。点击组名可筛选观察与假设。</p></div></div>
<div class="flow">{flow}</div>
<p>两版均可测 {pair["measurable"]} 题。其余题不算新增或回退；这些题的已确认交付净变化 {prior.delta(pair["unavailable_delta"])} 题。</p>
{accuracy(data)}{judge_panel(data)}
<section id="runs" class="panel"><h2>七版首轮 · 交付与用量</h2>{runs(data)}
<p>.64 相比 .63：调用 {usage["calls"]:+,} 次，输入 {usage["input_tokens"]:+,}，输出 {usage["output_tokens"]:+,} token。
含定位与任务内修正；仅统计已回报用量。</p></section>
<section id="contracts" class="panel"><h2>跨模块证据与隐含约束</h2>
<div class="metrics runs">{metrics}</div>
<p>额外检查分别针对迁移行为和兼容约束。换选按同轮原三项排序与最终排序比较，不能与静态排序的换选数相加。</p></section>
{probes}
<section class="panel" id="repos"><h2>各仓库交付 · .63 → .64</h2>{prior.project_table(data)}</section>
<section id="cases"><h2>逐题对比 · .58 至 .62 仅供参考，变化按 .63 → .64 计算</h2>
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
    parser.add_argument("history", type=Path, help="v1.1.63 Comparison JSON")
    parser.add_argument("old", type=Path, help="v1.1.63 Sol100 JSON")
    parser.add_argument("new", type=Path, help="v1.1.64 Sol100 JSON")
    parser.add_argument("--out", type=Path, required=True, help="comparison prefix")
    parser.add_argument(
        "--diagnostics", type=Path, required=True, help="28 previous non-deliveries"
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
        "old_extra_signals",
        "extra_signals",
        "judge_signals",
        "trust",
        "contract_strategies",
    ):
        print(key, result[key])
    for key, group in result["groups"].items():
        print(key, group["delivered"], "/", group["planned"])
