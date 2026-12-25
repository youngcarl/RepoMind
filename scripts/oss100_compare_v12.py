"""Offline comparison of v1.1.65 vs v1.1.66 and the inline Patch Critic."""

from __future__ import annotations

import argparse
import json
import sys
import zipfile
from collections import Counter, defaultdict
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "api")]
from repomind import critic_rank  # noqa: E402

from scripts import oss100_compare_v11 as v11  # noqa: E402

v6, v10, base, prior, report, require = (
    v11.v6,
    v11.v10,
    v11.base,
    v11.prior,
    v11.report,
    v11.require,
)
PROFILE = "critic-v12"
HISTORY_PIN = "e23e1d15ac70463c03d8b06384d553f615c5c1c83b7230958c7e7b9531a04879"
OLD_PIN = "c31d06d4c5852c8aad23fbbc294db7e0d23626490c55aa17b094615c02d2932f"
REFERENCES = (*v11.REFERENCES, "v63_first")
VERSIONS = {**{k: "." + k[1:3] for k in (*REFERENCES, "v64_first")}, "old": ".65", "new": ".66"}
GROUPS = v11.GROUPS
COUNTS = {"regression": 2, "other": 23}
CHANNELS = {
    "overreach": "修改过度",
    "omission": "遗漏分支",
    "alternative": "竞争解释",
    "interaction": "交互影响",
}
LIMITS = [
    *v11.LIMITS[:3],
    "诊断只覆盖 .65 确认失败的 25 题；其余 5 题不可测，单列且不归为回退。",
    *v11.LIMITS[4:],
]


def annotations(history, diagnostics):
    expected = {
        r["id"]: "regression" if r["transition"] == "regressed" else "other"
        for r in history["results"]
        if r["new"]["status"] == "failed"
    }
    unavailable = [r["id"] for r in history["results"] if r["new"]["status"] == "unavailable"]
    require(
        Counter(expected.values()) == COUNTS
        and len(unavailable) == 5
        and type(diagnostics) is list
        and len(diagnostics) == len(expected),
        "expected exactly 25 measured failures",
    )
    notes = {}
    for item in diagnostics:
        require(
            type(item) is dict
            and set(item) == set(v6.NOTE_FIELDS)
            and all(type(v) is str and v.strip() for v in item.values())
            and item["id"] not in notes
            and expected.get(item["id"]) == item["group"],
            "unexpected diagnostic",
        )
        notes[item["id"]] = item
    return notes


def verify_row(row):
    budget = row.get("critic_budget")
    require(type(budget) is list and len(budget) <= 1, "invalid critic budget")
    v11.verify_row(row, extensions=("critic",), critic_budget=budget)


def validate_new(batch, tasks, archives, reports):
    # validate_batch rebuilds the ordered manifest and checks primary and
    # independent budgets via verify_trace. The original ledger remains intact.
    totals = v11.v7.validate_batch(batch, PROFILE, tasks, archives, reports)
    for row in batch["results"]:
        verify_row(row)
    for k in ("execution", "challenge", "contract", "judge", "policy", "critic"):
        summary = getattr(report, k + "_summary")(batch["results"])
        require(prior.canonical(summary) == prior.canonical(batch.get(k)), k + " summary mismatch")
        totals[k] = summary
    usage = totals["critic"]["usage"]
    require(
        all(
            totals["total_usage"][k] + usage[k] == totals["critic"]["combined_usage"][k]
            for k in base.METRICS
        ),
        "combined usage mismatch",
    )
    return totals


def compare(history, old, new, *, diagnostics):
    require(
        v6.fingerprint(history) == HISTORY_PIN and v6.fingerprint(old) == OLD_PIN,
        "v1.1.65 release mismatch",
    )
    data = v11.pair_runs(
        history,
        old,
        new,
        annotations(history, diagnostics),
        previous=v11.validate_new,
        current=validate_new,
        references=REFERENCES,
        versions=VERSIONS,
        limits=LIMITS,
    )
    # total_usage in the official first-run document deliberately excludes
    # Critic calls. Expose each ledger and compute deltas from the inclusive one.
    combined = data["new_first"]["critic"]["combined_usage"]
    data["primary_usage_delta"] = data["usage_delta"]
    data["usage_delta"] = {
        k: combined[k] - data["old_first"]["total_usage"][k] for k in base.METRICS
    }
    for row, b in zip(data["results"], new[0]["results"], strict=True):
        ledger = report.critic_summary([b])
        row.update(
            critic=b["critic"],
            critic_budget=b["critic_budget"],
            critic_usage=ledger["usage"],
            combined_usage=ledger["combined_usage"],
        )
    require(
        all(
            sum(r["combined_usage"][k] for r in data["results"]) == combined[k]
            for k in base.METRICS
        ),
        "unbalanced per-case usage",
    )
    return data


def severity(signals):
    if critic_rank.strong(signals):
        return "strong"
    return "advisory" if signals else "quiet"


def critic_quality(data):
    """Only a winning diff with an aligned receipt can have an upstream grade."""
    summary = data["new_first"]["critic"]
    swaps = v11.outcomes()
    reasons = defaultdict(v11.outcomes)
    channels = {k: Counter(controls=0, prior=0, winner=0, winner_passed=0) for k in CHANNELS}
    signals = {k: v11.outcomes() for k in ("strong", "advisory", "quiet", "unknown")}
    counts = Counter(sealed=0, provisional_alerts=0, provisional_strong=0, swaps=0)
    for row in data["results"]:
        trace = row["critic"]
        row.update(critic_alerts=[], critic_strong=[], critic_swaps=[])
        if not trace:
            continue
        baseline, again = trace["baseline"], trace["repeat"]
        for slot, first, second in zip(channels.values(), baseline, again, strict=bool(baseline)):
            slot["controls"] += int(first == second == "pass")
        grades = {i: grade for i, grade, _ in v10.winners(row)}
        for i, t in enumerate(trace["rounds"], 1):
            prior_index, chosen = t["prior"], t["selected"]
            before, after = t["results"][prior_index], t["results"][chosen]
            moved = prior_index != chosen
            if moved:
                counts["swaps"] += 1
                row["critic_swaps"].append(i)
            alerts = critic_rank.signals(baseline, again, before)
            if alerts:
                row["critic_alerts"].append(i)
            if critic_rank.strong(alerts):
                row["critic_strong"].append(i)
            if trace["status"] == "sealed" and before:
                counts["sealed"] += 1
                counts["provisional_alerts"] += int(bool(alerts))
                counts["provisional_strong"] += int(critic_rank.strong(alerts))
                for index in alerts:
                    channels[tuple(CHANNELS)[index]]["prior"] += 1
            if i not in grades:
                continue
            grade = grades[i]
            winner = critic_rank.signals(baseline, again, after)
            for index in winner:
                bucket = channels[tuple(CHANNELS)[index]]
                bucket["winner"] += 1
                bucket["winner_passed"] += int(grade == "passed")
            # No usable baseline or missing results must not be labelled green.
            controls = [
                n for n, (a, b) in enumerate(zip(baseline, again, strict=True)) if a == b == "pass"
            ]
            valid = after and any(after[j] in ("pass", "assertion", "exception") for j in controls)
            level = severity(winner) if valid else "unknown"
            groups = [signals[level], reasons[t["reason"]]]
            if moved:
                groups.append(swaps)
            for g in groups:
                g["graded"] += 1
                g[grade] += 1
    graded = data["new_signals"]["graded"]
    require(
        counts["swaps"] == summary["swaps"]
        and swaps["graded"] <= counts["swaps"]
        and sum(g["graded"] for g in signals.values()) == graded
        and sum(g["graded"] for g in reasons.values()) == graded,
        "critic alignment mismatch",
    )
    swaps["ungraded"] = counts["swaps"] - swaps["graded"]
    data["critic_signals"] = dict(
        rounds=counts,
        swaps=swaps,
        channels=channels,
        winners=signals,
        reasons=dict(sorted(reasons.items())),
    )


def link_grades(data, new, evidence):
    v11.link_grades(data, new, evidence)
    with zipfile.ZipFile(evidence) as z:
        for r in new[0]["results"]:
            for key in ("critic", "critic_budget"):
                member = z.getinfo(f"first/{r['id']}/{key}.json")
                require(member.file_size <= 4 << 20, "oversized critic evidence")
                value = json.loads(z.read(member).decode("utf8"), object_pairs_hook=base.unique)
                require(prior.canonical(value) == prior.canonical(r[key]), "mismatched " + key)
    critic_quality(data)


FLAGS = {
    **{
        k: (field, title.replace(".65", ".66").replace(".64", ".65"))
        for k, (field, title) in v11.FLAGS.items()
    },
    "swap": ("policy_swaps", "最终与七项不同"),
    "alert": ("critic_alerts", "初选有警报"),
    "strong": ("critic_strong", "初选强警报"),
    "moved": ("critic_swaps", "Critic 换选"),
}
REASONS = {
    "unavailable": "无可用证据",
    "quiet": "无警报",
    "advisory": "仅提示",
    "conflict": "对手也有冲突",
    "unpaired": "无法成对评估",
    "protected": "保留已有高分检查",
    "corroborated": "交叉支持换选",
}
STATUS = {"idle": "未触发", "sealed": "已封存", "error": "未完成"}
SCRIPT = v6.SCRIPT.replace('"category"', ",".join(f'"{k}"' for k in ("category", *FLAGS)))
STYLE = (
    v11.STYLE
    + """
.critic{overflow-wrap:anywhere}.critic pre{white-space:pre-wrap;overflow-wrap:anywhere}
#critic table,#usage table{white-space:nowrap}
"""
)


def critic_detail(row):
    trace = row["critic"]
    if not trace:
        return "<p>本题没有候选审查记录。</p>"

    def states(vals):
        return " / ".join(v11.v9.LABELS[v] for v in vals) if vals else "未执行"

    rounds = "".join(
        f"""<p>第 {i} 轮 · 十项 → 最终 {"AB"[t["prior"]]} → {"AB"[t["selected"]]} · {REASONS.get(t["reason"], escape(t["reason"]))}
        <br>A：{states(t["results"][0])}<br>B：{states(t["results"][1])}</p>"""
        for i, t in enumerate(trace["rounds"], 1)
    )
    scripts = "".join(
        f"""<h4>{name}</h4><pre>{escape(p["source"] or "脚本已隐藏")}</pre>"""
        for name, p in zip(CHANNELS.values(), trace["probes"], strict=bool(trace["probes"]))
    )
    return f"""<div class="critic"><h3>Patch Critic · {STATUS[trace["status"]]}</h3>
    <p>首轮审查目标 <code>{escape(trace["target"] or "无")}</code> · 请求 {row["critic_usage"]["calls"]} 次</p>
    <p>原版：{states(trace["baseline"])}<br>复测：{states(trace["repeat"])}</p>{rounds}{scripts}</div>"""


def critic_panel(data):
    stats = data["new_first"]["critic"]
    signals = data["critic_signals"]
    swaps, counts = signals["swaps"], signals["rounds"]
    metrics = "".join(
        f'<div data-metric="{k}">{title}<b>{stats[k]}</b></div>'
        for k, title in (
            ("tasks", "有审查记录"),
            ("sealed", "封存"),
            ("idle", "未触发"),
            ("errors", "未完成"),
            ("tests", "额外检查"),
            ("swaps", "审查换选"),
        )
    )
    channels = v11.table(
        ["检查角色", "原版两次通过", "初选警报", "胜出者警报", "有警报但上游通过"],
        "".join(
            v11.cells(
                [
                    label,
                    *(
                        signals["channels"][k][m]
                        for m in ("controls", "prior", "winner", "winner_passed")
                    ),
                ]
            )
            for k, label in CHANNELS.items()
        ),
    )
    buckets = v11.table(
        ["胜出候选", "有判定轮数", "通过", "未修复", "回归"],
        "".join(
            v11.cells(
                [
                    name,
                    *(
                        signals["winners"][k][m]
                        for m in ("graded", "passed", "independent", "upstream")
                    ),
                ]
            )
            for k, name in (
                ("strong", "强警报"),
                ("advisory", "一般警报"),
                ("quiet", "无警报"),
                ("unknown", "无法判定"),
            )
        ),
    )
    reasons = v11.table(
        ["审查决定", "总轮数", "有判定", "通过", "未修复", "回归"],
        "".join(
            v11.cells(
                [
                    REASONS.get(k, k),
                    count,
                    *(
                        signals["reasons"].get(k, {}).get(m, 0)
                        for m in ("graded", "passed", "independent", "upstream")
                    ),
                ]
            )
            for k, count in sorted(stats["reasons"].items())
        ),
    )
    return f"""<section id="critic" class="panel"><h2>Patch Critic · 初选补丁经得起反例吗？</h2>
    <div class="metrics runs">{metrics}</div>
    <p>审查器针对第一份初选补丁提出四项检查。原版连续两次通过、候选却触发断言或异常，才记警报。至少两个角色报警且包含遗漏或交互，才算强警报。对手还必须保留原先通过的高分检查。候选缺失、执行失败不当作换选胜利。</p>
    <p>封存并执行初选的 {counts["sealed"]} 轮中，{counts["provisional_alerts"]} 轮有警报，{counts["provisional_strong"]} 轮为强警报。任务内修正另计轮次，不是额外题目。</p>
    {reasons}<p>换选后上游通过 {swaps["passed"]} 轮，未修复 {swaps["independent"]} 轮，回归 {swaps["upstream"]} 轮，无判定 {swaps["ungraded"]} 轮。初选落选者没有配对上游分数，不能据此计算净增交付。</p>
    {channels}<p>原版两次通过按题计；初选警报按轮计。胜出者两列仅计有上游判定的轮次。多个角色可同时报警。</p>
    <h3>胜出补丁与上游结果</h3>{buckets}<p>此处重新检查最终胜出者，而非沿用初选补丁的警报。无警报不等于正确；无可比较检查不计作通过。</p></section>"""


def usage_panel(data):
    old, new = data["old_first"], data["new_first"]
    critic = new["critic"]
    delta = data["usage_delta"]
    ledgers = (
        (".65 合计", old["total_usage"]),
        (".66 主流程", new["total_usage"]),
        (".66 Critic", critic["usage"]),
        (".66 合计", critic["combined_usage"]),
    )
    summary = v11.table(
        ["账目", "调用", "回执", "输入 token", "输出 token"],
        "".join(v11.cells([name, *(f"{u[k]:,}" for k in base.METRICS)]) for name, u in ledgers),
    )
    # Preserve primary usage in the machine-readable export; the nine-run
    # human-facing series uses actual totals, including the separate calls.
    view = dict(data, new_first=dict(new, total_usage=critic["combined_usage"]))
    return f"""<section id="usage" class="panel"><h2>审查成本与总调用</h2>{summary}
    <p>较 .65，合计调用 {delta["calls"]:+,} 次，输入 {delta["input_tokens"]:+,}、输出 {delta["output_tokens"]:+,} token。审查预算单列，不重复计入主流程。调用含未获回执者，token 只计已回报部分。</p></section>
    <section id="runs" class="panel"><h2>九版首轮 · 含审查用量</h2>{v11.runs(view, VERSIONS)}</section>"""


def render(data):
    a, b, pair = data["old_first"], data["new_first"], data["paired"]
    flow = "".join(
        f'<button data-state="{k}" class="{k}">{prior.LABELS[k]} ↘<b>{n}</b></button>'
        for k, n in pair["transitions"].items()
    )
    groups = "".join(
        f"""<p><button data-cohort="{k}">{GROUPS[k]} {s["planned"]} 题 ↘</button>
          交付 {s["delivered"]}，未通过 {s["failed"]}，不可测 {s["unavailable"]}</p>"""
        for k, s in data["groups"].items()
    )
    rows = "".join(
        v11.article(r, versions=VERSIONS, flags=FLAGS, extension=critic_detail(r))
        for r in data["results"]
    )
    limits = "".join(f"<p>{escape(line)}</p>" for line in data["limitations"])
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
    <title>RepoMind · 100 题首轮 · 1.1.65 → 1.1.66</title>
    <style>{base.STYLE}{prior.STYLE}{v6.STYLE}{v11.v7.STYLE}{v11.v8.STYLE}{STYLE}</style></head>
    <body><main><header><div class="brand"><span class="mark">R/</span>RepoMind</div>
    <nav><a href="#critic">补丁审查</a><a href="#signals">自测误判</a><a href="#usage">成本</a><a href="#cases">逐题</a></nav></header>
    <h1>100 题复测 · Patch Critic 与交付率</h1>
    <p>v1.1.65 → v1.1.66 · {len(data["projects"])} 个仓库 · <code>{data["model"]}</code> · 同题调参后复测，非独立盲测。</p>
    <div class="hero"><div class="score"><small>首轮完整交付率 · .65 → .66</small>
    <strong>{a["delivery_rate"]:.0%} → {b["delivery_rate"]:.0%}</strong><b>净变化 {prior.delta(pair["delta_pp"])} 个百分点</b>
    <p>{a["delivered"]} / 100 → {b["delivered"]} / 100 · 补测不回填</p></div>
    <div class="panel"><h3>.65 失败 25 题 · 另有 5 题不可测</h3>{groups}
    <p>回退指 .64 已交付、.65 确认失败。不可测单列，不附失败诊断。</p></div></div>
    <div class="flow">{flow}</div><p>两版均可测 {pair["measurable"]} 题。其余题不计新增或回退，已确认交付净变化 {prior.delta(pair["unavailable_delta"])} 题。</p>
    {critic_panel(data)}{usage_panel(data)}
    <section id="signals" class="panel"><h2>同口径 · 自测全绿但上游未过</h2>{v11.signals(data, VERSIONS)}
    <p>每轮只计有上游判定的最终胜出补丁，各组相互包含。下方以七项为对照，不与 Critic 相对十项初选的换选次数相加。</p></section>
    {v11.policy_panel(data)}
    <section class="panel"><h2>仓库交付 · .65 → .66</h2>{prior.project_table(data)}</section>
    <section id="cases"><h2>逐题审查与诊断</h2><div class="search"><input id="find" type="search" aria-label="搜索" placeholder="题号、题面或诊断">
    {v11.filters(data, FLAGS)}<button id="reset">重置</button><output id="count" aria-live="polite"></output></div>
    <div class="group"><p id="empty" hidden>没有匹配的题目。</p>{rows}</div></section>
    <aside><h3>口径与限制</h3>{limits}<p>冻结清单 SHA-256 <code>{data["manifest_sha256"]}</code></p></aside></main><script>{SCRIPT}</script></body></html>"""


def publish(history, old, new, out, *, diagnostics, evidence):
    return v11.publish_pair(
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
    for k in ("paired", "usage_delta", "critic_signals", "new_signals", "judge_signals"):
        print(k, result[k])
