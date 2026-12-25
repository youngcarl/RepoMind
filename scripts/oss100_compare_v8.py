"""Offline paired comparison: pinned v1.1.61 Sol100 vs v1.1.62, first attempts only."""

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
from scripts import oss100_compare_v7 as v7  # noqa: E402

v6, prior, base, require = v7.v6, v7.prior, v7.base, v7.require
# Canonical JSON, independent of filenames, whitespace and key order.
HISTORY_PIN = "81216123883ad4c0942de7ce58a483f3bc562d04e09a2d6423823996d8c32cbc"
OLD_PIN = "b28ba54e5bccc64243f516fd296492b0c0ef3c3cd66b3185c2ad709071a2163e"
PROFILE = "challenge-v8"
GROUPS = v7.GROUPS
COUNTS = {"regression": 5, "unavailable": 1, "other": 25}
CHALLENGE = {
    "mutants": "生成变异",
    "killed": "检出变异",
    "comparisons": "兼容差分比较",
    "drift": "兼容偏差",
    "branch_swaps": "改变静态选择",
    "repairs": "策略修正",
}
EXECUTION = {
    **v7.EXECUTION,
    "red": "复现与边界基线失败",
    "green": "兼容基线通过",
}
VERSIONS = {
    "v58_first": ".58",
    "v59_first": ".59",
    "v60_first": ".60",
    "old": ".61",
    "new": ".62",
}
LIMITS = [
    *v7.LIMITS[:3],
    "分组按 .61 首轮结果确定。观察、假设和改进措施不参与评分；假设尚未证实。",
    "自生成测试和变异仅用于评估与选优，最终交付按上游判定。换选次数不是新增交付数。",
    v7.LIMITS[-1],
]


def annotations(history, diagnostics):
    expected = {}
    for r in history["results"]:
        if r["new"]["ok"]:
            continue
        if r["new"]["status"] == "unavailable":
            group = "unavailable"
        elif r["old"]["ok"]:
            group = "regression"
        else:
            group = "other"
        expected[r["id"]] = group
    require(
        Counter(expected.values()) == COUNTS
        and isinstance(diagnostics, list)
        and len(diagnostics) == len(expected),
        "expected 31 diagnostics for the v1.1.61 non-deliveries",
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


def verify_probes(row):
    """Recheck ranking from the public trace, without executing generated source."""
    trace, challenge = row.get("execution"), row.get("challenge")
    require(isinstance(trace, dict) and isinstance(challenge, dict), "missing probe record")
    screening = prior.report.verify_screen(row["screening"], row["budget"], row["ok"])
    private_shape = {}
    if trace:
        require(set(trace) == {"baseline", "rounds", "probes"}, "invalid probe record")
        probes = trace["probes"]
        require(isinstance(probes, list) and len(probes) == 3, "missing probes")
        scripts = []
        for probe in probes:
            source = probe["source"]
            require(
                prior.digest(probe["sha256"])
                and (
                    source is None
                    or (
                        isinstance(source, str)
                        and sha256(source.encode()).hexdigest() == probe["sha256"]
                    )
                ),
                "invalid probe digest",
            )
            # Redacted source remains undisclosed. The ranker only uses recorded outcomes.
            scripts.append("redacted" if source is None else source)
        private_shape = dict(tests=scripts, baseline=trace["baseline"], rounds=trace["rounds"])
    prior.report.verify_execution(private_shape, screening, row, challenge=challenge)


def validate_new(batch, tasks, archives, reports):
    # v7 validates manifest, profile, index policy, first-only identity, events and usage.
    totals = v7.validate_batch(batch, PROFILE, tasks, archives, reports)
    rows = batch["results"]
    for row in rows:
        verify_probes(row)
    for key, fields, summary in (
        ("execution", EXECUTION, prior.report.execution_summary),
        ("challenge", CHALLENGE, prior.report.challenge_summary),
    ):
        counts = summary(rows)
        require(
            all(type(counts[k]) is int and counts[k] >= 0 for k in fields)
            and prior.canonical(batch.get(key)) == prior.canonical(counts),
            f"{key} totals mismatch",
        )
        totals[key] = counts
    return totals


def compare(history, old, new, *, diagnostics):
    require(
        v6.fingerprint(history) == HISTORY_PIN and v6.fingerprint(old) == OLD_PIN,
        "v1.1.61 release mismatch",
    )
    require(isinstance(new, list) and len(new) == 1, "expected one new batch")
    notes = annotations(history, diagnostics)
    references = ("v58_first", "v59_first", "old")
    tasks = {r[k]["task"] for r in history["results"] for k in references if "task" in r[k]}
    reports = {history[k]["report_sha256"] for k in ("v58_first", "v59_first", "old_first")}
    archives = set()
    previous = v7.validate_batch(old[0], v7.PROFILE, tasks, archives, reports)
    require(prior.canonical(previous) == prior.canonical(history["new_first"]), "history mismatch")
    fresh = validate_new(new[0], tasks, archives, reports)
    rows, projects, groups, categories = [], defaultdict(list), defaultdict(list), defaultdict(list)
    for h, a, b in zip(history["results"], old[0]["results"], new[0]["results"], strict=True):
        summary = v6.summarize(a)
        require(
            h["id"] == a["id"] == b["id"] and prior.canonical(h["new"]) == prior.canonical(summary),
            "history row mismatch",
        )
        row = base.select(a, ("id", "issue", "question", "project", "target", "revision"))
        row.update(
            v58_first=h["v58_first"],
            v59_first=h["v59_first"],
            v60_first=h["old"],
            old=summary,
            new=v6.summarize(b),
            execution=b["execution"],
            challenge=b["challenge"],
            challenge_counts=prior.report.challenge_summary([b]),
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
        versions=["1.1.61", "1.1.62"],
        limitations=LIMITS,
        v58_first=history["v58_first"],
        v59_first=history["v59_first"],
        v60_first=history["old_first"],
        old_first=previous,
        new_first=fresh,
        paired=pair,
        usage_delta=usage,
        groups={k: v6.group_stats(groups[k]) for k in GROUPS},
        categories={k: v6.group_stats(v) for k, v in sorted(categories.items())},
        projects={k: prior.paired(v) for k, v in sorted(projects.items())},
        results=rows,
    )


STRATEGIES = {
    "reanchor": "重建编辑锚点",
    "scope": "纠正修改范围",
    "narrow": "缩小改动以保留兼容性",
    "trace": "追踪首个行为偏差",
    "boundary": "检查边界与变体",
    "blind_spot": "查找未覆盖的分支",
    "reinterpret": "重新解读接口约定",
    "contract": "核对相关调用约定",
}
MUTATIONS = {
    "comparison": "比较运算",
    "boolean": "布尔运算",
    "arithmetic": "算术运算",
    "condition": "条件反转",
    "return": "返回值",
}


def challenge_detail(row):
    challenge = row["challenge"]
    counts = row["challenge_counts"]
    metrics = "".join(f"<span>{label} {counts[k]}</span>" for k, label in CHALLENGE.items())
    strategy = challenge.get("strategy")
    if strategy:
        metrics += f"<span>修正策略：{escape(STRATEGIES.get(strategy, strategy))}</span>"
    comparisons = {"equal": "一致", "drift": "偏差", "unknown": "不可比"}
    outcomes = {"killed": "检出", "survived": "未检出", "unknown": "无判定"}
    detail = []
    if row.get("recheck_failure"):
        detail.append("<p>胜出补丁第一次通过，但同一补丁交付复验失败。首轮计为未交付。</p>")
    for n, turn in enumerate(challenge.get("rounds", []), 1):
        verdicts = [
            f"{label}：{comparisons[result]}"
            for label, result in zip("AB", turn["differential"], strict=True)
        ]
        if mutant := turn.get("mutant"):
            kind = mutant["kind"]
            verdicts.append(
                f"{escape(MUTATIONS.get(kind, kind))}变异：{outcomes[mutant['outcome']]}"
            )
        detail.append(f"<p>第 {n} 轮 · 兼容差分　{'　'.join(verdicts)}</p>")
    return f'<div class="chips">{metrics}</div>{"".join(detail)}'


def article(row):
    note = row.get("diagnostic")
    group, category, badge, detail = "", "", "", ""
    if note:
        group, category = note["group"], escape(note["category"])
        badge = f'<small class="cohort">{GROUPS[group]} · {category}</small>'
        detail = f"""<div class="observation"><h3>.61 观察</h3><p>{escape(note["observation"])}</p>
        <h3>待验证假设</h3><p>{escape(note["hypothesis"])}</p>
        <h3>改进措施</h3><p>{escape(note["action"])}</p></div>"""
    state, project = row["transition"], escape(row["project"])
    title = escape(row["question"].strip().splitlines()[0])
    tags = "".join(
        f'<span class="tag {row[k]["status"]}">{version} · {escape(row[k]["outcome"])}</span>'
        for k, version in VERSIONS.items()
    )
    tokens = " → ".join(
        f"{u['input_tokens']:,} / {u['output_tokens']:,}"
        for u in (row["old"]["total_usage"], row["new"]["total_usage"])
    )
    probes = v7.execution_table(row["execution"], row.get("grades", ()))
    return f"""<article data-project="{project}" data-state="{state}" data-cohort="{group}" data-category="{category}">
    <a href="{escape(row["issue"])}" target="_blank" rel="noopener noreferrer">{escape(row["id"])} ↗</a> {badge}
    <div class="row"><div class="title">{title}<code>{escape(row["target"])}</code></div>
    {tags}<span class="tag {state}">{prior.LABELS[state]}</span></div>
    <details><summary>展开{"诊断、" if note else ""}题面、用量与 .62 候选实测</summary>{detail}
    <pre>{escape(row["question"])}</pre>{challenge_detail(row)}{probes}
    <div class="meta"><code>基线 {escape(row["revision"])}</code>
    <span>.61 → .62 已回报 token（输入 / 输出）　{tokens}</span></div></details></article>"""


def first_table(data):
    body = []
    for key, suffix in VERSIONS.items():
        ref = key.endswith("_first")
        stats = data[key if ref else key + "_first"]
        usage = stats["total_usage"]
        body.append(f"""<tr><td>v1.1{suffix}{" · 参考" if ref else ""}</td><td>{stats["delivered"]}</td>
        <td>{stats["failed"]}</td><td>{stats["unavailable"]}</td>
        <td>{stats["first_edit_deliveries"]}</td><td>{stats["repairs"]}</td>
        <td>{usage["reported_calls"]} / {usage["calls"]}</td>
        <td>{usage["input_tokens"]:,}</td><td>{usage["output_tokens"]:,}</td></tr>""")
    return f"""<div class="scroll"><table><thead><tr><th>版本</th><th>已交付</th><th>未通过</th>
    <th>不可测</th><th>无需修正交付</th><th>触发修正</th><th>回报 / 调用</th>
    <th>输入 token</th><th>输出 token</th></tr></thead><tbody>{"".join(body)}</tbody></table></div>"""


def signal_quality(rows):
    """Compare self-checks only to independently graded winners of the same round."""
    groups = defaultdict(Counter)
    repairs = defaultdict(Counter)
    for row in rows:
        challenge = row["challenge"]
        strategy = challenge.get("strategy")
        if strategy:
            repairs[strategy]["attempts"] += 1
            repairs[strategy]["delivered"] += int(row["new"]["ok"])
        for idx, grade in enumerate(row.get("grades", ())):
            if grade not in ("passed", "independent", "upstream"):
                continue
            turn = row["execution"]["rounds"][idx]
            result = turn["results"][turn["selected"]]
            if not result:
                continue
            observation = challenge["rounds"][idx]
            mutant = observation["mutant"]
            labels = ["control_" + observation["differential"][turn["selected"]]]
            if mutant:
                labels.append("mutant_" + mutant["outcome"])
            for label in labels:
                bucket = groups[label]
                bucket["graded"] += 1
                bucket["passed"] += int(grade == "passed")
                bucket["green_failed"] += int(result == ["pass"] * 3 and grade != "passed")
    return {"signals": dict(sorted(groups.items())), "strategies": dict(sorted(repairs.items()))}


def quality_panel(data):
    quality = data.get("signal_quality")
    if not quality:
        return ""
    labels = {
        "control_equal": "兼容值一致",
        "control_drift": "兼容值变化",
        "control_unknown": "兼容值不可比较",
        "mutant_killed": "变异被检出",
        "mutant_survived": "变异存活",
        "mutant_unknown": "变异无判定",
    }
    table = "".join(
        f"<tr><td>{labels[key]}</td><td>{s['graded']}</td><td>{s['passed']}</td>"
        f"<td>{s['green_failed']}</td></tr>"
        for key, s in quality["signals"].items()
    )
    actions = "　".join(
        f"{STRATEGIES[key]} {s['delivered']}/{s['attempts']}"
        for key, s in quality["strategies"].items()
    )
    return f"""<h3>自测信号与上游判定</h3><div class="scroll"><table>
    <thead><tr><th>信号</th><th>有判定的胜出补丁</th><th>上游通过</th><th>自测全绿但上游失败</th></tr></thead>
    <tbody>{table}</tbody></table></div>
    <p>上游通过按候选首次评分统计，交付还需通过同一补丁的复验。同一补丁可能同时有兼容与变异信号，两组不相加。没有上游判定的轮次不进入表格。变异存活不一定代表漏测，也可能是等价改写。</p>
    <h3>调整策略后交付 / 触发题数</h3>
    <p>{actions or "无调整"}</p><p>策略由失败情况决定，样本难度不同；这里统计实际结果，不代表各策略的因果增益。</p>"""


def probe_panel(data):
    new = data["new_first"]

    def stats(section, labels):
        return "".join(
            f'<div data-metric="{k}">{title}<b>{new[section][k]}</b></div>'
            for k, title in labels.items()
        )

    grades = ""
    if "probe_grades" in data:
        s = Counter(data["probe_grades"])
        grades = (
            v7.grade_notes(data)
            + f"""<p>有上游有效判定的换选共 {s["swaps"]} 次，
        其中 {s["swap_passed"]} 次通过。没有对落选方案做上游判定，不能据此推断换选带来的净提升。</p>"""
        )
    return f"""<section id="execution" class="panel"><h2>.62 探针与候选筛选</h2>
    <div class="metrics runs">{stats("execution", EXECUTION)}</div>
    <p>每题的复现、边界、兼容探针由单独的测试步骤生成。基线失败不是标准答案，自测通过也不代表交付。</p>
    {grades}</section>
    <section id="challenge" class="panel"><h2>.62 变异与兼容差分</h2>
    <div class="metrics runs">{stats("challenge", CHALLENGE)}</div>
    <p>检出变异指探针识别出人为引入的改动。兼容偏差按比较次数统计，并非上游回归失败的题数。
    基线兼容通过且两候选的兼容输出一个一致、另一个偏离时，优先选择一致者；否则按探针结果筛选。
    换选按候选筛选轮次计，两处换选统计不相加。</p>{quality_panel(data)}</section>"""


STYLE = """
.row{grid-template-columns:minmax(0,1fr) repeat(5,124px) 88px}
.row .tag:nth-child(-n+4){font-weight:400}
.chips span{overflow-wrap:anywhere;max-width:100%}
#challenge .runs{grid-template-columns:repeat(3,minmax(0,1fr))}
@media(max-width:1100px){.row{grid-template-columns:repeat(6,minmax(0,1fr))}
.row>.title{grid-column:1/-1;grid-row:1}}
@media(max-width:760px){.row,#challenge .runs{grid-template-columns:repeat(2,minmax(0,1fr))}
.row .tag:last-child{grid-column:auto}}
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
        .62 交付 {stats["delivered"]} 题，未通过 {stats["failed"]} 题，不可测 {stats["unavailable"]} 题。</p>""")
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
<title>RepoMind · Sol100 首轮对比 · v1.1.61 → v1.1.62</title>
<style>{base.STYLE}{prior.STYLE}{v6.STYLE}{v7.STYLE}{STYLE}</style></head><body><main>
<header><div class="brand"><span class="mark">R/</span>RepoMind</div><small>SOL 100　/　FIRST VS FIRST</small>
<nav><a href="#legacy">31 题诊断</a><a href="#runs">五版用量</a><a href="#execution">候选执行</a>
<a href="#challenge">变异与差分</a><a href="#repos">分仓库</a><a href="#cases">逐题对比</a><a href="#method">口径</a></nav></header>
<h1>同一批 100 题，首轮交付有何变化？</h1>
<p>v1.1.61 → v1.1.62　·　{len(data["projects"])} 个仓库　·　<code>{base.MODEL}</code>　·　同题复跑，非独立盲测。</p>
<div class="hero"><div class="score"><small>首轮交付率　/　.61 → .62</small>
<strong>{old["delivery_rate"]:.0%} → {new["delivery_rate"]:.0%}</strong>
<b>净变化 {prior.delta(pair["delta_pp"])} 个百分点</b>
<p>{old["delivered"]} / 100 → {new["delivered"]} / 100　·　补测不回填</p></div>
<div class="panel"><h3>.61 未交付的 31 题</h3><div class="metrics">{"".join(metrics)}
<div>两版均可测<b>{pair["measurable"]} / 100</b></div></div></div></div>
<div class="flow">{flow}</div>
<p>两版均可测的题目中，新增交付 {diff["gained"]} 题，回退 {diff["regressed"]} 题。
另有 {diff["unavailable"]} 题至少一次不可测（.61 为 {old["unavailable"]} 题，.62 为 {new["unavailable"]} 题），
不计新增或回退，这部分已确认交付净变化 {prior.delta(pair["unavailable_delta"])} 题。</p>
<section id="legacy" class="panel"><h2>跟踪 .61 首轮未交付的题目</h2>
<p>可测回退：.60 交付、.61 未通过。无有效判定：.61 不可测，本轮即使交付也不计入可测新增。
其他未通过：.61 有判定但未通过，且 .60 未交付。</p>
{"".join(notes)}<p>点击组名筛选题目，展开可查观察、假设和改进措施。</p></section>
<section id="runs" class="panel"><h2>五版首轮 · 交付与用量</h2>{first_table(data)}
<p>.62 相比 .61：调用 {usage["calls"]:+,} 次，输入 {usage["input_tokens"]:+,}，输出 {usage["output_tokens"]:+,} token。
含定位与任务内修正；只统计已回报用量，缺失不推算费用。</p></section>
{probe_panel(data)}
<section class="panel" id="repos"><h2>各仓库首轮交付 · .61 → .62</h2>{prior.project_table(data)}</section>
<section id="cases"><h2>逐题对比 · .58 至 .60 仅供参考，变化按 .61 → .62 计算</h2>
<div class="search"><input id="find" type="search" aria-label="搜索题目" placeholder="搜索题号、题面、路径或诊断">
{"".join(filters)}<button id="reset">重置</button><output id="count" aria-live="polite"></output></div>
<div class="group"><p id="empty" hidden>没有匹配的题目，请更改筛选条件。</p>{cases}</div></section>
<aside id="method"><h3>比较口径与限制</h3>{limits}
<p>题面、基线、源码包及测试用例固定。定位后切片摘要不同 {pair["slice_changed"]} 题，
缺少可比切片 {pair["slice_missing"]} 题。切片变化不等于基线变化。</p>
<p>流程：<code>{old["profile"]} / {old["index_policy"]}</code> → <code>{new["profile"]} / {new["index_policy"]}</code></p>
<p>冻结清单 SHA-256　<code>{data["manifest_sha256"]}</code></p></aside></main><script>{v6.SCRIPT}</script></body></html>"""


def check_failed_replay(item, evidence, digest):
    """A successful candidate check does not imply the delivery replay passed."""
    reason = item.get("failure")
    checks = evidence.get("candidate_checks", [])
    require(
        item.get("ok") is False
        and item.get("behavior_passed") is False
        and reason in ("independent", "upstream")
        and item.get("stage") == evidence.get("stage") == "verification"
        and evidence.get("failure") == reason
        and evidence.get("ok") is False
        and checks
        and checks[-1].get("state") == "passed"
        and item.get("patch") == evidence.get("patch") == checks[-1].get("patch") == digest
        and prior.digest(digest),
        "inconsistent success receipt",
    )
    return reason


def link_grades(data, fresh, evidence):
    v7.link_grades(data, fresh, evidence)
    with zipfile.ZipFile(evidence) as z:
        for row, item in zip(data["results"], fresh[0]["results"], strict=True):
            name = f"first/{row['id']}/challenge.json"
            require(z.getinfo(name).file_size <= 4 << 20, "oversized challenge")
            record = json.loads(z.read(name).decode("utf8"), object_pairs_hook=base.unique)
            require(
                prior.canonical(record) == prior.canonical(row["challenge"]),
                "mismatched challenge file",
            )
            passed = [i for i, state in enumerate(row.get("grades", [])) if state == "passed"]
            if passed:
                require(
                    passed == [len(row["grades"]) - 1],
                    "inconsistent success receipt",
                )
                if row["new"]["status"] == "failed":
                    prefix = f"first/{row['id']}/"
                    evidence_row = json.loads(
                        z.read(prefix + "report.json"), object_pairs_hook=base.unique
                    )
                    file = z.getinfo(prefix + "candidate.patch")
                    require(0 < file.file_size <= 256000, "invalid replay patch")
                    row["recheck_failure"] = check_failed_replay(
                        item, evidence_row, sha256(z.read(file)).hexdigest()
                    )


def publish(history, old, new, out, *, diagnostics, evidence=None):
    targets = {ext: Path(str(out) + ext) for ext in (".json", ".html")}
    inputs = {path.resolve() for path in (history, old, new, diagnostics, evidence) if path}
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
            data["signal_quality"] = signal_quality(data["results"])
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
    parser.add_argument("history", type=Path, help="v1.1.61 Comparison JSON")
    parser.add_argument("old", type=Path, help="v1.1.61 Sol100 JSON")
    parser.add_argument("new", type=Path, help="v1.1.62 Sol100 JSON")
    parser.add_argument("--out", type=Path, required=True, help="output filename prefix")
    parser.add_argument(
        "--diagnostics", type=Path, required=True, help="31 pre-scoring annotations"
    )
    parser.add_argument(
        "--evidence", type=Path, required=True, help="matching v8 Sol100 evidence zip"
    )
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
    for key in ("execution", "challenge"):
        print(key, result["new_first"][key])
    print("probe grades", result["probe_grades"])
    for key, group in result["groups"].items():
        print(key, group["delivered"], "/", group["planned"])
