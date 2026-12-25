"""Bind v1.1.64 and v1.1.65 first runs and audit the policy without executing test text."""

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
from scripts import oss100_compare_v10 as v10  # noqa: E402
from scripts.oss100_calibration_report_v10 import table  # noqa: E402

v6, v7, v8, v9 = v10.v6, v10.v7, v10.v8, v10.v9
base, prior, report, require = v10.base, v10.prior, v10.report, v10.require
PROFILE = "policy-v11"
HISTORY_PIN = "647a3d62fc6bfdf19391a64f8e0ef37811da9b18e55f6087f0af05a9da70d4c6"
OLD_PIN = "e722c6d4f633b5e6d5dd7f4d9a79a8c8891973472c73bce1564751fd1e29cf7c"
REFERENCES = (*v10.REFERENCES, "v62_first")
VERSIONS = {**{k: "." + k[1:3] for k in (*REFERENCES, "v63_first")}, "old": ".64", "new": ".65"}
GROUPS = v10.GROUPS
COUNTS = {"regression": 2, "unavailable": 1, "other": 23}
EXTRA = {"limit_case": "范围边界", "alternate": "不同策略", "roundtrip": "往返不变量"}
LIMITS = [line.replace(".63", ".64") for line in v10.LIMITS] + [
    "原七项仍按实际胜出候选的结果统计。额外三项是筛选证据，不要求十项全绿，不推断落选补丁的上游结果。"
]


def annotations(history, diagnostics):
    expected = {}
    for row in history["results"]:
        if row["new"]["ok"]:
            continue
        expected[row["id"]] = (
            "unavailable"
            if row["new"]["status"] == "unavailable"
            else "regression"
            if row["transition"] == "regressed"
            else "other"
        )
    require(
        Counter(expected.values()) == COUNTS
        and type(diagnostics) is list
        and len(diagnostics) == len(expected),
        "expected all 26 previous non-deliveries",
    )
    notes = {}
    for d in diagnostics:
        require(
            type(d) is dict
            and set(d) == set(v6.NOTE_FIELDS)
            and all(type(v) is str and v.strip() for v in d.values())
            and d["id"] not in notes
            and expected.get(d["id"]) == d["group"],
            "bad diagnostic",
        )
        notes[d["id"]] = d
    return notes


def verify_row(row, *, extensions=(), **context):
    """Restore the original trace shape. Central verifier replays both rankings."""
    trace = row.get("execution")
    extras = {k: row.get(k) for k in ("challenge", "contract", "judge", "policy", *extensions)}
    require(type(trace) is dict and all(type(x) is dict for x in extras.values()), "missing traces")
    screen = report.verify_screen(row["screening"], row["budget"], row["ok"])
    shape = {}
    if trace:
        require(
            set(trace) == {"baseline", "rounds", "probes"}
            and type(trace["probes"]) is list
            and len(trace["probes"]) == 3,
            "invalid execution",
        )
        tests = []
        for p in trace["probes"]:
            src = p["source"]
            require(
                set(p) == {"source", "sha256"}
                and prior.digest(p["sha256"])
                and (
                    src is None
                    or type(src) is str
                    and not base.indexer.is_sensitive(src)
                    and sha256(src.encode()).hexdigest() == p["sha256"]
                ),
                "probe digest mismatch",
            )
            tests.append(src if src is not None else "redacted")
        shape = dict(tests=tests, rounds=trace["rounds"], baseline=trace["baseline"])
    report.verify_execution(shape, screen, row, **extras, **context)


def validate_new(batch, tasks, archives, reports):
    totals = v7.validate_batch(batch, PROFILE, tasks, archives, reports)
    for r in batch["results"]:
        verify_row(r)
    for key in ("execution", "challenge", "contract", "judge", "policy"):
        expected = getattr(report, key + "_summary")(batch["results"])
        require(
            prior.canonical(expected) == prior.canonical(batch.get(key)), key + " summary mismatch"
        )
        totals[key] = expected
    return totals


def compare(history, old, new, *, diagnostics):
    require(
        v6.fingerprint(history) == HISTORY_PIN and v6.fingerprint(old) == OLD_PIN,
        "v1.1.64 release mismatch",
    )
    return pair_runs(
        history,
        old,
        new,
        annotations(history, diagnostics),
        previous=v10.validate_new,
        current=validate_new,
        references=REFERENCES,
        versions=VERSIONS,
        limits=LIMITS,
    )


def pair_runs(history, old, new, notes, *, previous, current, references, versions, limits):
    """Compare already pinned histories. Recompute current and previous first runs."""
    require(type(new) is list and len(new) == 1, "expected one first batch")
    past_key = next(k for k in versions if k.endswith("_first") and k not in references)
    tasks = {
        r[k]["task"] for r in history["results"] for k in (*references, "old") if "task" in r[k]
    }
    reports = {history[k]["report_sha256"] for k in (*references, "old_first")}
    archives = set()
    left = previous(old[0], tasks, archives, reports)
    require(
        prior.canonical(left) == prior.canonical(history["new_first"]),
        "historical summary mismatch",
    )
    right = current(new[0], tasks, archives, reports)

    # These inputs are immutable and content-pinned, including the historical
    # winner-to-grade alignment. Only recompute the aggregate partitions.
    past = [dict(r) for r in history["results"]]
    three = v9.audit_signals(past, history["probe_grades"], "old_misses")
    five = v9.extra_signals(past, three)
    prior_data = dict(history, results=past)
    v10.judge_quality(prior_data)
    seven = prior_data["judge_signals"]
    require(
        three == history["new_signals"]
        and five == history["extra_signals"]
        and seven == history["judge_signals"],
        "historical grade mismatch",
    )
    rows = []
    groups, projects, categories = defaultdict(list), defaultdict(list), defaultdict(list)
    for h, a, b in zip(past, old[0]["results"], new[0]["results"], strict=True):
        require(
            h["id"] == a["id"] == b["id"]
            and prior.canonical(h["new"]) == prior.canonical(v6.summarize(a)),
            "bad historical identity",
        )
        r = base.select(
            h, (*references, "id", "project", "question", "target", "revision", "issue")
        )
        r.update(
            **{past_key: h["old"]},
            old=h["new"],
            new=v6.summarize(b),
            old_grades=h.get("grades", []),
            old_misses=h["old_misses"],
            old_five=h["new_five"],
            old_seven=h["new_seven"],
            transition=prior.transition(a, b),
            challenge_counts=report.challenge_summary([b]),
            slice_changed=a["base"] != b["base"] if "base" in a and "base" in b else None,
            **base.select(b, ("execution", "contract", "challenge", "judge", "policy")),
        )
        if note := notes.get(r["id"]):
            r["diagnostic"] = note
            groups[note["group"]].append(r)
            categories[note["category"]].append(r)
        elif a["status"] == "unavailable":
            r["cohort"] = "unavailable"
            groups["unavailable"].append(r)
        projects[r["project"]].append(r)
        rows.append(r)
    pair = prior.paired(rows)
    pair["measurable"] = len(rows) - pair["transitions"]["unavailable"]
    return dict(
        model=base.MODEL,
        manifest_sha256=report.PIN,
        versions=["1.1" + versions[k] for k in ("old", "new")],
        limitations=limits,
        **base.select(history, references),
        **{past_key: history["old_first"]},
        old_first=left,
        new_first=right,
        paired=pair,
        usage_delta={k: right["total_usage"][k] - left["total_usage"][k] for k in base.METRICS},
        projects={k: prior.paired(v) for k, v in sorted(projects.items())},
        groups={k: v6.group_stats(groups[k]) for k in GROUPS},
        categories={k: v6.group_stats(v) for k, v in sorted(categories.items())},
        old_signals=three,
        old_extra_signals=five,
        old_judge_signals=seven,
        old_trust=history["trust"],
        results=rows,
    )


def outcomes():
    return Counter(graded=0, passed=0, independent=0, upstream=0)


def policy_quality(data):
    swaps = outcomes()
    channels = {
        k: Counter(trusted=0, green=0, green_failed=0, red=0, red_passed=0, unknown=0)
        for k in EXTRA
    }
    partition = {k: outcomes() for k in ("extra_pass", "extra_red", "extra_unknown")}
    reasons = defaultdict(outcomes)
    policy = data["new_first"]["policy"]
    for row in data["results"]:
        trace = row["policy"]
        row["policy_swaps"] = [
            i for i, t in enumerate(trace.get("rounds", ()), 1) if t["prior"] != t["selected"]
        ]
        row["policy_red"] = []
        if not trace:
            continue
        for channel, w in zip(channels.values(), trace["weights"][7:], strict=True):
            channel["trusted"] += int(w >= v10.TRUST)
        for i, grade, main in v10.winners(row):
            turn = trace["rounds"][i - 1]
            extra = turn["results"][turn["selected"]]
            totals = [reasons[turn["reason"]]]
            if i in row["policy_swaps"]:
                totals.append(swaps)
            for channel, res in zip(channels.values(), extra, strict=True):
                v10.count_outcome(channel, res, grade)
            if main == ["pass"] * 7:
                if extra == ["pass"] * 3:
                    key = "extra_pass"
                elif any(s in v10.RED for s in extra):
                    key = "extra_red"
                    row["policy_red"].append(i)
                else:
                    key = "extra_unknown"
                totals.append(partition[key])
            for bucket in totals:
                bucket["graded"] += 1
                bucket[grade] += 1
    seven = data["judge_signals"]["seven_green"]
    require(
        all(sum(part[k] for part in partition.values()) == n for k, n in seven.items()),
        "inconsistent seven-green partition",
    )
    require(
        swaps["graded"] <= policy["swaps"]
        and sum(part["graded"] for part in reasons.values()) == data["new_signals"]["graded"],
        "policy alignment mismatch",
    )
    swaps["ungraded"] = policy["swaps"] - swaps["graded"]
    data["policy_signals"] = dict(
        swaps=swaps, channels=channels, seven_green=partition, reasons=dict(sorted(reasons.items()))
    )


def link_grades(data, new, evidence):
    # Includes scores.json, per-case reports, selected hashes, replays, all v7-v10
    # traces, budget, patches and review.zip. Then bind the v11 trace separately.
    v10.link_grades(data, new, evidence)
    with zipfile.ZipFile(evidence) as z:
        for row in new[0]["results"]:
            member = z.getinfo(f"first/{row['id']}/policy.json")
            require(member.file_size <= 4 << 20, "oversized policy trace")
            saved = json.loads(z.read(member).decode("utf8"), object_pairs_hook=base.unique)
            require(
                prior.canonical(saved) == prior.canonical(row["policy"]), "mismatched policy trace"
            )
    policy_quality(data)


def cells(values):
    return "<tr>" + "".join(f"<td>{escape(str(v))}</td>" for v in values) + "</tr>"


def runs(data, versions=VERSIONS):
    body = []
    for k, suffix in versions.items():
        r = data[k if k.endswith("_first") else k + "_first"]
        u = r["total_usage"]
        body.append(
            cells(
                [
                    suffix,
                    r["delivered"],
                    r["first_edit_deliveries"],
                    r["failed"],
                    r["unavailable"],
                    r["repairs"],
                    f"{u['reported_calls']} / {u['calls']}",
                    f"{u['input_tokens']:,}",
                    f"{u['output_tokens']:,}",
                ]
            )
        )
    return table(
        [
            "版本",
            "交付",
            "无需修正",
            "失败",
            "不可测",
            "修正",
            "回执 / 调用",
            "输入 token",
            "输出 token",
        ],
        "".join(body),
    )


def signals(data, versions=VERSIONS):
    body = []
    for key, version, prefix in (
        ("old_signals", versions["old"], "old_"),
        ("new_signals", versions["new"], ""),
    ):
        m = data[key]
        three = dict(
            graded=m["green"],
            passed=m["green"] - m["green_failed"],
            independent=m["independent"],
            upstream=m["upstream"],
        )
        for n, b in (
            (3, three),
            (5, data[prefix + "extra_signals"]["five_green"]),
            (7, data[prefix + "judge_signals"]["seven_green"]),
        ):
            body.append(
                cells(
                    [
                        version,
                        n,
                        b["graded"],
                        b["passed"],
                        b["independent"],
                        b["upstream"],
                        v10.ratio(b["independent"] + b["upstream"], b["graded"]),
                    ]
                )
            )
    return table(
        ["版本", "检查数", "全绿轮数", "上游通过", "未修复", "回归", "误判 / 全绿"], "".join(body)
    )


def policy_panel(data):
    s = data["policy_signals"]
    swaps = s["swaps"]
    raw = data["new_first"]["policy"]
    metrics = "".join(
        f'<div data-metric="{k}">{title}<b>{raw[k]}</b></div>'
        for k, title in (
            ("tasks", "有策略记录"),
            ("tests", "十项检查总数"),
            ("trusted", "策略权重 ≥ 60"),
            ("swaps", "改变七项排序"),
        )
    )

    def breakdown(labels, groups):
        rows = "".join(
            cells(
                [
                    name,
                    *(
                        groups[k][field]
                        for field in ("graded", "passed", "independent", "upstream")
                    ),
                ]
            )
            for k, name in labels.items()
        )
        return table(["额外三项", "轮数", "上游通过", "未修复", "回归"], rows)

    partitions = breakdown(
        {"extra_pass": "均通过", "extra_red": "至少一项红", "extra_unknown": "无红但不完整"},
        s["seven_green"],
    )
    slots = table(
        ["通道", "高分脚本", "通过", "通过但上游失败", "红", "红但上游通过", "不可判"],
        "".join(
            cells(
                [
                    label,
                    *(
                        s["channels"][key][k]
                        for k in (
                            "trusted",
                            "green",
                            "green_failed",
                            "red",
                            "red_passed",
                            "unknown",
                        )
                    ),
                ]
            )
            for key, label in EXTRA.items()
        ),
    )
    reasons = table(
        ["决策依据", "总轮数", "获判轮数", "上游通过", "未修复", "回归"],
        "".join(
            cells(
                [
                    reason,
                    count,
                    *(
                        s["reasons"].get(reason, {}).get(k, 0)
                        for k in ("graded", "passed", "independent", "upstream")
                    ),
                ]
            )
            for reason, count in sorted(raw["reasons"].items())
        ),
    )
    return f"""<section id="policy" class="panel"><h2>策略选择 · 额外三项提供了什么证据？</h2>
    <div class="metrics runs">{metrics}</div>
    <p>同一轮先计算七项规则会选哪个候选，再看最终选择是否不同。换选后通过上游 {swaps["passed"]} 轮，未修复 {swaps["independent"]} 轮，回归 {swaps["upstream"]} 轮，无判定 {swaps["ungraded"]} 轮。落选者没有配对上游分数，不能推算净提升。</p>
    {reasons}<p>protection：优先保留原行为。corroborated：多项证据一致。conflict / rival / abstain：证据矛盾、存在相反解释或证据不足，沿用执行前筛选。unpaired：不能成对执行，保留七项排序。</p>
    <h3>有上游判定的胜出候选</h3>{slots}
    <p>高分脚本按题计；其余按轮计，包含任务内修正。断言失败或异常为红，无效检查和执行错误单列。</p>
    <h3>只看 .{data["versions"][1].split(".")[-1]} 的七项全绿轮次</h3>{partitions}
    <p>额外三项用于区分候选，不要求十项全绿。额外项红但上游通过时，测试预期也可能有误。</p></section>"""


def policy_detail(p):
    if not p:
        return "<p>无额外策略记录。</p>"

    def states(values):
        return " / ".join(v9.LABELS[s] for s in values) if values else "未执行"

    weights = "、".join(str(w) for w in p["weights"])
    tests = "".join(
        f"<h4>{name}</h4><pre>{escape(probe['source'] or '脚本已隐藏')}</pre>"
        for name, probe in zip(EXTRA.values(), p["probes"], strict=True)
    )
    rounds = "".join(
        f"""<p>第 {i} 轮　A：{states(r["results"][0])}　B：{states(r["results"][1])}　
        七项 → 最终：{"AB"[r["prior"]]} → {"AB"[r["selected"]]}　<code>{escape(r["reason"])}</code></p>"""
        for i, r in enumerate(p["rounds"], 1)
    )
    return f"""<div class="policy"><h3>额外策略证据</h3><p>原版：{states(p["baseline"])}<br>复测：{states(p["repeat"])}</p>
    <p>十项权重：<span class="weights">{weights}</span></p>{rounds}{tests}</div>"""


FLAGS = {
    "before": ("old_misses", ".64 三绿误判"),
    "after": ("new_misses", ".65 三绿误判"),
    "five": ("new_five", ".65 五绿误判"),
    "prevseven": ("old_seven", ".64 七绿误判"),
    "seven": ("new_seven", ".65 七绿误判"),
    "swap": ("policy_swaps", "策略换选"),
    "red": ("policy_red", "七绿后新增红"),
}


def article(row, *, versions=VERSIONS, flags=FLAGS, extension=""):
    note = row.get("diagnostic", {})
    group = note.get("group", row.get("cohort", ""))
    category = escape(note.get("category", ""))
    state = row["transition"]
    detail = ""
    if note:
        detail = f"""<div class="observation"><h3>{GROUPS[group]} · {category}</h3>
            <p>{escape(note["observation"])}</p><h4>待验证假设</h4><p>{escape(note["hypothesis"])}</p>
            <h4>改进措施</h4><p>{escape(note["action"])}</p></div>"""
    attrs = " ".join(f'data-{f}="{"yes" if row[k] else "no"}"' for f, (k, _) in flags.items())
    marks = "".join(
        f'<small class="miss">{title} · 第 {"、".join(map(str, row[k]))} 轮</small>'
        for k, title in flags.values()
        if row[k]
    )
    tags = "".join(
        f'<span class="tag {row[k]["status"]}">{versions[k]} · {escape(row[k]["outcome"])}</span>'
        for k in ("old", "new")
    )
    legacy = dict(row, challenge=dict(row["challenge"], strategy=None) if row["challenge"] else {})
    return f"""<article data-project="{escape(row["project"])}" data-state="{state}" data-cohort="{group}" data-category="{category}" {attrs}>
    <a href="{escape(row["issue"])}" target="_blank" rel="noopener noreferrer">{escape(row["id"])} ↗</a> {marks}
    <div class="row"><div class="title">{escape(row["question"].strip().splitlines()[0])}<code>{escape(row["target"])}</code></div>
    {tags}<span class="tag {state}">{prior.LABELS[state]}</span></div>
    <details><summary>查看{GROUPS.get(group, "")}题面与候选证据</summary>{detail}<pre>{escape(row["question"])}</pre>
    {extension}{policy_detail(row["policy"])}{v10.judge_detail(row["judge"])}{v9.contract_detail(row["contract"])}
    {v7.execution_table(row["execution"], row.get("grades", ()))}{v8.challenge_detail(legacy)}
    <p>基线 <code>{escape(row["revision"])}</code></p></details></article>"""


def filters(data, flags=FLAGS):
    fields = [
        ("project", "仓库", {k: k for k in data["projects"]}),
        ("state", "变化", prior.LABELS),
        ("cohort", "分组", GROUPS),
        ("category", "诊断", {k: k for k in data["categories"]}),
    ]
    fields.extend((key, title, {"yes": "有", "no": "无"}) for key, (_, title) in flags.items())
    output = []
    for key, title, choices in fields:
        options = "".join(
            f'<option value="{escape(v)}">{title} · {escape(label)}</option>'
            for v, label in choices.items()
        )
        output.append(
            f'<select id="{key}" aria-label="{title}"><option value="">全部{title}</option>{options}</select>'
        )
    return "".join(output)


STYLE = (
    v10.STYLE.replace("repeat(7,98px)", "repeat(2,125px)")
    + """
.policy pre,.policy code{overflow-wrap:anywhere;white-space:pre-wrap}.policy{min-width:0}
#policy table,#signals table{white-space:nowrap}.search{position:static}
"""
)
SCRIPT = v6.SCRIPT.replace('"category"', ",".join(f'"{k}"' for k in ("category", *FLAGS)))


def render(data):
    a, b, pair = data["old_first"], data["new_first"], data["paired"]
    u = data["usage_delta"]
    flow = "".join(
        f'<button data-state="{key}" class="{key}">{prior.LABELS[key]} ↘<b>{n}</b></button>'
        for key, n in pair["transitions"].items()
    )
    groups = "".join(
        f"""<p><button data-cohort="{k}">{GROUPS[k]} {s["planned"]} 题 ↘</button>
        交付 {s["delivered"]}，未通过 {s["failed"]}，不可测 {s["unavailable"]}</p>"""
        for k, s in data["groups"].items()
    )
    rows = "".join(article(r) for r in data["results"])
    limits = "".join(f"<p>{escape(line)}</p>" for line in data["limitations"])
    judge = (
        v10.judge_panel(data)
        .replace("独立裁判 · 仓库行为与可信度", "原七项 · 证据与权重")
        .replace("改变五项排序的轮数", "最终与五项排序不同")
        .replace(
            "先保留可信的既有行为，再奖励修复；同分沿用五项排序。",
            "此区换选按最终结果与五项排序比较，不与策略区相加。",
        )
    )
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
    <title>RepoMind · 100 题首轮复跑 · 1.1.64 → 1.1.65</title><style>{base.STYLE}{prior.STYLE}{v6.STYLE}{v7.STYLE}{v8.STYLE}{STYLE}</style></head>
    <body><main><header><div class="brand"><span class="mark">R/</span>RepoMind</div>
    <nav><a href="#signals">自测误判</a><a href="#policy">策略换选</a><a href="#judge">原七项</a><a href="#runs">历次首轮</a><a href="#cases">逐题</a></nav></header>
    <h1>同一批 100 题 · 策略证据与交付率</h1><p>v1.1.64 → v1.1.65 · {len(data["projects"])} 个仓库 · <code>{data["model"]}</code> · 已用于调参，非独立盲测。</p>
    <div class="hero"><div class="score"><small>首轮完整交付率 · .64 → .65</small><strong>{a["delivery_rate"]:.0%} → {b["delivery_rate"]:.0%}</strong>
    <b>净变化 {prior.delta(pair["delta_pp"])} 个百分点</b><p>{a["delivered"]} / 100 → {b["delivered"]} / 100 · 补测不回填</p></div>
    <div class="panel"><h3>.64 首轮未交付的 26 题</h3>{groups}<p>回退仅指 .63 已交付、.64 确认失败。</p></div></div>
    <div class="flow">{flow}</div><p>两版均可测 {pair["measurable"]} 题。其余题不计新增或回退，其已确认交付净变化 {prior.delta(pair["unavailable_delta"])} 题。</p>
    <section class="panel" id="signals"><h2>同口径比较 · 自测全绿但上游未过</h2>{signals(data)}
    <p>每轮只计有上游判定的胜出补丁；任务内修正会多出轮次。各组相互包含，不能相加。</p></section>
    {policy_panel(data)}{judge}
    <section class="panel" id="runs"><h2>八版首轮 · 交付与用量</h2>{runs(data)}
    <p>相比 .64，调用 {u["calls"]:+,} 次，输入 {u["input_tokens"]:+,}，输出 {u["output_tokens"]:+,} token。仅计已回报用量。</p></section>
    <section class="panel"><h2>各仓库交付 · .64 → .65</h2>{prior.project_table(data)}</section>
    <section id="cases"><h2>逐题证据</h2><div class="search"><input id="find" type="search" aria-label="搜索" placeholder="题号、题面或诊断">
    {filters(data)}<button id="reset">重置</button><output id="count" aria-live="polite"></output></div>
    <div class="group"><p id="empty" hidden>没有匹配的题目。</p>{rows}</div></section>
    <aside><h3>口径与限制</h3>{limits}<p>冻结清单 SHA-256 <code>{data["manifest_sha256"]}</code></p></aside></main><script>{SCRIPT}</script></body></html>"""


def publish(history, old, new, out, *, diagnostics, evidence):
    return publish_pair(
        history,
        old,
        new,
        out,
        diagnostics=diagnostics,
        evidence=evidence,
        compare=compare,
        link=link_grades,
        render=render,
    )


def publish_pair(history, old, new, out, *, diagnostics, evidence, compare, link, render):
    inputs = {p.resolve() for p in (history, old, new, diagnostics, evidence)}
    targets = {ext: Path(str(out) + ext) for ext in (".json", ".html")}
    require(
        len(inputs) == 5
        and all(
            p.resolve() not in inputs and not p.is_dir() and not p.is_symlink()
            for p in targets.values()
        ),
        "unsafe comparison paths",
    )
    try:
        fresh = prior.read(new)
        data = compare(
            prior.read(history), prior.read(old), fresh, diagnostics=prior.read(diagnostics)
        )
        link(data, fresh, evidence)
        payload = {".json": base.encode(data), ".html": render(data).encode()}
    except (
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
        OverflowError,
        zipfile.BadZipFile,
    ) as exc:
        raise ValueError("invalid comparison inputs") from exc
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        for ext, blob in payload.items():
            (Path(tmp) / ext).write_bytes(blob)
        for ext, target in targets.items():
            os.replace(Path(tmp) / ext, target)
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("history", "old", "new"):
        parser.add_argument(key, type=Path)
    for key in ("out", "diagnostics", "evidence"):
        parser.add_argument("--" + key, type=Path, required=True)
    try:
        result = publish(**vars(parser.parse_args()))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    for k in (
        "paired",
        "usage_delta",
        "old_signals",
        "new_signals",
        "old_judge_signals",
        "judge_signals",
        "policy_signals",
    ):
        print(k, result[k])
