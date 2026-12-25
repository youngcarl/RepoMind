"""Offline trust audit for v11. Reads JSON only; never executes submitted programs."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "api")]
from repomind import policy_rank  # noqa: E402

from scripts import oss100_calibration_report_v10 as v10  # noqa: E402
from scripts import oss100_compare_v11 as paired  # noqa: E402

require, pin, table, frac = paired.require, v10.pin, v10.table, v10.frac
NAMES = (*v10.NAMES, *paired.EXTRA.values())
RUNS = {"old": ".64 正式", "pre": ".65 预校准", "post": ".65 正式"}
PREF = {"reference": "偏向参考", "wrong": "偏向错误", "tie": "弃权"}
# Frozen before the policy-v11 run; includes reference/old outcomes, not just suite IDs.
OLD_PIN = "818ae69a8ffa42bce653e024dab373661a018201c80f23a9737752b778f1558a"
PARTS = ("execution", "contract", "judge", "policy")


def preference(row):
    """Never pass the label or fabricated observations to the selector."""
    pair = [row["old"]["states"], row["reference"]]

    def choose(values, fallback):
        if len(row["scores"]) == 7:
            return v10.decide(values, row["scores"], row["baseline"], fallback)
        return policy_rank.decide(
            values, row["scores"], row["baseline"], fallback, fallback, ["unknown"] * 2
        )[0]

    votes = [choose(pair, i) for i in (0, 1)]
    require(
        votes in ([0, 0], [1, 1], [0, 1])
        and all(votes[i] == 1 - choose(pair[::-1], 1 - i) for i in (0, 1)),
        "order-dependent selector",
    )
    return "reference" if votes == [1, 1] else "wrong" if votes == [0, 0] else "tie"


def summarize(rows):
    """Reuse width-independent v10 counters, replacing all preference counts."""
    counts = v10.summarize(rows)
    if len(rows[0]["scores"]) == 7:
        return counts
    counts.update(
        green_10=sum(r["reference"] == ["pass"] * 10 for r in rows),
        first_seven_detected=0,
        trusted_reverse=0,
        preferred_reference=0,
        preferred_wrong=0,
        abstained=0,
    )
    for r in rows:
        if r["old"] is None:
            continue
        hits, reverse = v10.signals(r)
        counts["first_seven_detected"] += int(any(i < 7 for i in hits))
        counts["trusted_reverse"] += int(any(r["scores"][i] >= policy_rank.TRUST for i in reverse))
        vote = preference(r)
        counts["abstained" if vote == "tie" else "preferred_" + vote] += 1
    return counts


def validate_policy(doc, controls, *, pre, profile=paired.PROFILE):
    expected = {"label", "proof", "manifest", "model", "summary", "results", "profile"}
    if pre:
        expected.add("sealed")
    require(
        type(doc) is dict
        and set(doc) == expected
        and doc["label"] == ("pre_registered" if pre else "post_score_only")
        and doc["profile"] == profile
        and doc["manifest"] == paired.report.PIN
        and doc["model"] == paired.base.MODEL
        and paired.prior.digest(doc["proof"]),
        "incorrect policy calibration source",
    )
    rows = doc["results"]
    require(
        type(rows) is list and len(rows) == len(controls) == (20 if pre else 100),
        "incomplete replay",
    )
    patches = []
    for r, identity in zip(rows, controls, strict=True):
        require(
            type(r) is dict
            and set(r) == {"id", "control_sha", "scores", "baseline", "reference", "old"}
            and (r["id"], r["control_sha"]) == identity
            and paired.report._states(r["baseline"], 10)
            and paired.report._states(r["reference"], 10)
            and type(r["scores"]) is list
            and len(r["scores"]) == 10
            and all(type(x) is int and 0 <= x <= 100 for x in r["scores"]),
            "invalid replay row",
        )
        old = r["old"]
        if old is not None:
            require(
                type(old) is dict
                and set(old) == {"rounds", "patch_sha256", "states"}
                and paired.report._states(old["states"], 10),
                "invalid historical states",
            )
            patches.append((r["id"], old["rounds"], old["patch_sha256"]))
    require(len(patches) == 20 and pin(patches) == v10.PATCHES, "historical patch set mismatch")
    require(pin(doc["summary"]) == pin(summarize(rows)), "summary mismatch")


def bind_suite(suite, row):
    require(suite["id"] == row["id"], "unpaired suite")
    if not suite["execution"]:
        require(
            row["reference"] == row["baseline"] == ["invalid"] * 10
            and row["scores"] == [0] * 10
            and (row["old"] is None or row["old"]["states"] == ["invalid"] * 10),
            "unbound empty suite",
        )
        return
    require(
        row["baseline"] == sum((suite[k]["baseline"] for k in PARTS), [])
        and pin(row["scores"]) == pin(suite["policy"]["weights"]),
        "unbound policy weights or baseline",
    )


def validate(old, pre, post, scores):
    controls = v10.check_results(old, True)
    require(pin(old) == OLD_PIN, "changed .64 historical replay")
    validate_runs(old, pre, post, scores, controls, verifier=paired)


def validate_runs(old, pre, post, scores, controls, *, verifier):
    """Both versions seal ten unconditioned probes. Only the formal trace type differs."""
    matched = [(r["id"], r["control_sha"]) for r in old["results"] if r["old"] is not None]
    validate_policy(pre, matched, pre=True, profile=verifier.PROFILE)
    validate_policy(post, controls, pre=False, profile=verifier.PROFILE)
    require(len({old["proof"], pre["proof"], post["proof"]}) == 3, "duplicate proof")
    sealed = pre["sealed"]
    require(
        type(sealed) is list
        and len(sealed) == 20
        and pin(sealed) == pre["proof"]
        and pin([(r["id"], r["sha256"]) for r in sealed]) == v10.CASES,
        "invalid seal or source",
    )
    for s, r in zip(sealed, pre["results"], strict=True):
        require(
            set(s) == {"id", "sha256", "usage", "challenge", *PARTS} and bool(s["execution"]),
            "unsealed source",
        )
        usage = s["usage"]
        require(
            type(usage) is list
            and len(usage) == 2
            and all(e["status"] == "complete" and e["output"] is not None for e in usage),
            "incomplete seal usage",
        )
        calls = [
            dict(calls=1, reported_calls=1, input_tokens=e["input"], output_tokens=e["output"])
            for e in usage
        ]
        paired.report.verify_trace(
            usage, dict(profile=paired.PROFILE, ok=False, locator_usage=calls[0], usage=calls[1])
        )
        # No selected patches exist at pre-registration. Recompute scores with zero rounds.
        paired.verify_row(dict(s, budget=usage, screening=[], ok=False))
        bind_suite(s, r)
    require(type(scores) is list and len(scores) == 1, "expected one formal first run")
    batch = scores[0]
    require(post["proof"] == batch["report_sha256"], "post-score proof mismatch")
    verifier.validate_new(batch, set(), set(), set())
    for s, r in zip(batch["results"], post["results"], strict=True):
        require(s["control_sha"] == r["control_sha"], "mismatched control")
        bind_suite(s, r)


def buckets(rows):
    if len(rows[0]["scores"]) == 7:
        return v10.buckets(rows)

    def section(start, end):
        projected = []
        for r in rows:
            view = {key: r[key][start:end] for key in ("reference", "scores")}
            view["old"] = {"states": r["old"]["states"][start:end]} if r["old"] else None
            projected.append(view)
        return v10.buckets(projected)

    data = section(0, 7)
    extra = section(7, 10)
    for k, v in data["bands"].items():
        v.update(extra["bands"][k])
    for name, slot in zip(NAMES[7:], v10.NAMES[:3], strict=True):
        data["channels"][name] = extra["channels"][slot]
    return data


def outcome(row):
    result = v10.outcome(row)
    if row["old"]:
        result["preference"] = preference(row)
    for kind in ("hits", "reverse"):
        result["trusted_" + kind] = [
            i for i in result[kind] if row["scores"][i - 1] >= policy_rank.TRUST
        ]
    result["net_clean"] = bool(result["hits"] and not result["reverse"]) if row["old"] else None
    return result


def marginal(cohort):
    out = {}
    for n in (7, 10):
        rows = [(v10.signals(r), r["scores"]) for r in cohort]
        marks = [
            ([i for i in hit if i < n], [i for i in reverse if i < n], w)
            for (hit, reverse), w in rows
        ]
        out[str(n)] = dict(
            detected=sum(bool(h) for h, _, _ in marks),
            trusted_detected=sum(any(w[i] >= policy_rank.TRUST for i in h) for h, _, w in marks),
            reverse_patches=sum(bool(v) for _, v, _ in marks),
            trusted_reverse=sum(any(w[i] >= policy_rank.TRUST for i in v) for _, v, w in marks),
            net_clean=sum(bool(h) and not v for h, v, _ in marks),
        )
    out["delta"] = {k: v - out["7"][k] for k, v in out["10"].items()}
    return out


def build(old, pre, post, scores):
    validate(old, pre, post, scores)
    return assemble(old, pre, post, version="1.1.65")


def assemble(old, pre, post, *, version):
    trials = {}
    results = {}
    for phase, doc in (("old", old), ("pre", pre), ("post", post)):
        rows = doc["results"]
        cohort = [r for r in rows if r["old"]]
        same = summarize(cohort)
        same.setdefault("abstained", 20 - same["preferred_wrong"] - same["preferred_reference"])
        trials[phase] = dict(
            proof=doc["proof"],
            fingerprint=pin(doc),
            summary=doc["summary"],
            matched=same,
            marginal=None if len(rows[0]["scores"]) == 7 else marginal(cohort),
            **buckets(rows),
        )
        for r in rows:
            patch = r["old"]
            entry = results.setdefault(
                r["id"],
                dict(
                    id=r["id"],
                    control_sha=r["control_sha"],
                    patch_sha256=patch["patch_sha256"] if patch else None,
                    rounds=patch["rounds"] if patch else [],
                    trials={},
                ),
            )
            entry["trials"][phase] = outcome(r)
    return dict(
        version=version,
        model=post["model"],
        manifest=post["manifest"],
        threshold=policy_rank.TRUST,
        channel_order=list(NAMES),
        channel_index_base=1,
        controls=[i + 1 for i in policy_rank.CONTROLS],
        hypotheses=[i + 1 for i in policy_rank.POLICIES],
        trials=trials,
        results=list(results.values()),
    )


def stage_table(trials, runs=RUNS):
    rows = []
    for k, title in runs.items():
        m = trials[k]["matched"]
        cells = (
            frac(m["detected"], 20),
            m["trusted_detected"],
            m["assertion_detected"],
            m["reverse_patches"],
            m["net_clean"],
            m["preferred_reference"],
            m["preferred_wrong"],
            m["abstained"],
        )
        rows.append(f"<tr><th>{title}</th>" + "".join(f"<td>{v}</td>" for v in cells) + "</tr>")
    return table(
        [
            "历史补丁",
            "检出 / 20",
            "高分检出",
            "断言检出",
            "反向",
            "净识别",
            "偏向参考",
            "偏向错误",
            "弃权",
        ],
        "".join(rows),
    )


def marginal_table(trials, runs=RUNS):
    rows = []
    for phase in ("pre", "post"):
        for size, title in (("7", "前 7 项"), ("10", "全部 10 项"), ("delta", "边际变化")):
            m = trials[phase]["marginal"][size]
            labels = [f"{v:+d}" if size == "delta" else str(v) for v in m.values()]
            rows.append(
                f"<tr><th>{runs[phase]} · {title}</th>"
                + "".join(f"<td>{v}</td>" for v in labels)
                + "</tr>"
            )
    return table(["同轮 · 补丁数", "检出", "高分检出", "反向", "高分反向", "净识别"], "".join(rows))


def card(row, runs=RUNS):
    flags = []
    lines = []
    badges = []
    for phase, r in row["trials"].items():
        marks = {
            "hit": r["hits"],
            "rev": r["reverse"],
            "bad": r["high_errors"],
            "clean": r["net_clean"],
            "trust": r["trusted_hits"],
            "extra": r["hits"] and min(r["hits"]) > 7,
            "wrong": r["preference"] == "wrong",
            "tie": r["preference"] == "tie",
            "ref": r["preference"] == "reference",
        }
        flags.extend(phase + "-" + k for k, v in marks.items() if v)
        tag = PREF.get(r["preference"], "")
        notes = (" · 高分命中" if marks["trust"] else "") + (" · 净识别" if marks["clean"] else "")
        badges.append(f"<span>{runs[phase]} · {v10.compact(r)}{notes} {tag}</span>")
        cells = []
        for j, (status, w) in enumerate(zip(r["reference"], r["scores"], strict=True)):
            other = r["historical"][j] if r["historical"] else None
            cls = "hit" if j + 1 in r["hits"] else "rev" if j + 1 in r["reverse"] else ""
            badge = "bad" if j + 1 in r["high_errors"] else ""
            hint = f"{NAMES[j]} · 原版 {v10.LABELS[r['baseline'][j]]} · 参考 {v10.LABELS[status]} · 历史 {v10.LABELS.get(other, '无样本')}"
            cells.append(
                f'<td class="{cls}" title="{hint}"><span class="{status}">{v10.SYMBOLS[status]}</span> / <span class="{other or "empty"}">{v10.SYMBOLS.get(other, "–")}</span><small class="{badge}">{w} 分</small></td>'
            )
        if len(r["scores"]) == 7:
            cells.append('<td colspan="3">旧版未设置</td>')
        lines.append(f"<tr><th>{runs[phase]}<small>{tag}</small></th>{''.join(cells)}</tr>")
    matrix = table(
        ["参考 / 旧", *[f"{i} {n}" for i, n in enumerate(NAMES, 1)]], "".join(lines), "matrix"
    )
    patch = row["patch_sha256"]
    note = (
        f"<p>历史补丁 · 第 {'、'.join(map(str, row['rounds']))} 轮 <code>{patch}</code></p>"
        if patch
        else ""
    )
    return f"""<details class="case" data-old="{int(bool(patch))}" data-flags="{" ".join(flags)}">
    <summary><strong>{escape(row["id"])}</strong><div class="marks">{"".join(badges)}</div></summary>
    {matrix}<p>参考摘要 <code>{row["control_sha"]}</code></p>{note}</details>"""


def render(data, *, runs=RUNS, note=""):
    trials = data["trials"]
    version = escape(data["version"])
    previous = runs["old"].split()[0]
    current = runs["post"].split()[0]
    old_count = len(trials["old"]["channels"])
    post = trials["post"]
    m = post["summary"]
    cards = (
        (
            "正式 · 识别历史错误补丁",
            frac(m["detected"], 20),
            f"高分识别 {m['trusted_detected']} 份，净识别 {m['net_clean']} 份",
        ),
        (
            "正式 · 明确偏向参考",
            frac(m["preferred_reference"], 20),
            f"偏向错误 {m['preferred_wrong']} 份，弃权 {m['abstained']} 份",
        ),
        (
            "正式 · 高分检查在参考修复上通过",
            frac(m["trusted_pass"], m["trusted"]),
            f"100 题中前七项全绿 {m['green_7']} 题，十项全绿 {m['green_10']} 题",
        ),
    )
    metrics = "".join(
        f'<div class="metric">{label}<b>{value}</b><small>{note}</small></div>'
        for label, value, note in cards
    )
    articles = "".join(
        card(row, runs) for row in sorted(data["results"], key=lambda r: r["patch_sha256"] is None)
    )
    proofs = "".join(f"<p>{runs[k]}　<code>{v['proof']}</code></p>" for k, v in trials.items())
    phases = "".join(f'<option value="{k}">{runs[k]}</option>' for k in ("post", "pre", "old"))
    flags = {
        "hit": "有命中",
        "trust": "有高分命中",
        "extra": "仅新增通道命中",
        "rev": "有反向",
        "clean": "净识别",
        "bad": "有高分红",
        "ref": "偏向参考",
        "wrong": "偏向错误",
        "tie": "弃权",
    }
    choices = "".join(f'<option value="{k}">{v}</option>' for k, v in flags.items())
    bands = "".join(
        f"<details><summary>{runs[k]} · {n}</summary>{v10.breakdown(trials[k]['bands'], '权重')}</details>"
        for k, n in (("pre", "20 题 × 10 项"), ("old", f"100 题 × {old_count} 项"))
    )
    script = v10.SCRIPT.replace(
        "group&&el.dataset.old!==group",
        "(group&&el.dataset.old!==group)||($('phase').value==='pre'&&el.dataset.old!=='1')",
    )
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>RepoMind · 测试裁判校准 · {version}</title><style>{v10.STYLE}summary{{cursor:pointer}}.matrix td{{min-width:88px}}</style></head><body><main>
<header><div class="brand">R/　REPOMIND　{version}</div><nav><a href="#pair">配对复测</a><a href="#extra">边际贡献</a><a href="#trust">可信度</a><a href="#cases">逐题</a><a href="#limits">核验口径</a></nav></header>
<div class="hero"><div class="kickers">TEST CALIBRATION　/　{escape(data["model"])}</div>
<h1>测出差异后，裁判选对了吗？</h1>
<p>命中 ≠ 选对。用同一套检查比较参考修复与已知错误补丁。即使某项命中，裁判也可能因证据冲突而弃权，甚至偏向错误补丁。以下是评分后离线复测，不是解题成功率。</p><div class="cards">{metrics}</div></div>
<section id="pair"><h2>20 份历史错误补丁 · 三次独立计数</h2>
<p>{previous} 正式为历史基线；{current} 预校准单独封存 20 题；{current} 正式 100 题中只有这 20 题有可复测的错误补丁。每行使用相同的 20 份补丁，不相加，不是盲测。</p>
{stage_table(trials, runs)}{f"<p>{escape(note)}</p>" if note else ""}
<p>参考通过、旧补丁触发断言或异常算命中，反过来算反向。每份补丁各计一次，两者可重合。净识别只计有命中且无反向的补丁。高分要求命中项权重 ≥ {policy_rank.TRUST}。断言检出不含仅触发异常的情形。</p>
<p>判定偏好：依次假定默认选择两种实现，再交换候选顺序并同步交换默认位置。只有结果与顺序无关且两种默认下都选同一实现，才记为明确偏好；否则保留默认，记作弃权。未记录的控制差分按未知处理，不模拟静态筛选。</p></section>
<section id="extra"><h2>从七项到十项，新增检查贡献了什么？</h2>
<p>仅比较 {current} 同一轮内前七项与全部十项的覆盖。保持原有权重，既统计新增识别，也统计新增反向。不是重跑 {previous}，也不代表多解出了相应题数。</p>
{marginal_table(trials, runs)}
<p>正式 20 题共 {m["detection_pairs"]} 个通道命中、{m["reverse_pairs"]} 个反向。表内按补丁去重，同一补丁增加多个命中不会重复计入。</p></section>
<section id="trust"><h2>正式 100 题 · 1,000 项检查的可信度分层</h2>
<p>权重不是正确概率。绿色条表示参考通过率。红指断言或异常；不可判包含无效或执行错误，仍计入总数。高分红需复核，不等于参考修复错误。最后两列只统计配对 20 题的通道数。</p>
{v10.breakdown(post["bands"], "权重")}{bands}
<h3>正式复测 · 每个通道 100 题</h3>
<p>表格从 1 开始编号。第 3、5、7 项是控制；第 6、9 项是待证假设，不能独立决定胜负。新增三项分别检查范围边界、不同策略、往返不变量。</p>
{v10.breakdown(post["channels"], "检查通道")}</section>
<section id="cases"><h2>逐题证据 · 先列 20 道配对题</h2>
<p>每格按「参考 / 旧补丁」排列，下方为权重。✓ 通过，断 断言失败，异 异常，缺 无效，错 执行错误，– 无历史补丁。<b class="hit">绿底命中</b>　<b class="rev">红底反向</b>　<b class="bad">黄底高分红</b></p>
<div class="toolbar"><input id="query" type="search" aria-label="按题号筛选" placeholder="搜索仓库或题号">
<select id="scope" aria-label="样本范围"><option value="">全部 100 题</option><option value="1">配对 20 题</option><option value="0">仅参考 80 题</option></select>
<select id="phase" aria-label="信号轮次">{phases}</select><select id="flag" aria-label="信号"><option value="">不限信号</option>{choices}</select>
<button id="reset">重置</button><output id="count" aria-live="polite"></output></div><p hidden id="empty">没有匹配的题目。</p>
{articles}</section>
<section id="limits"><h2>核验范围与限制</h2>
<p>离线核验 {previous} 归档、{current} 预校准封存、正式首轮报告与各项结果的绑定，复算可信度和裁判偏好。未执行输入中的脚本。预校准、历史回放与正式复测均不能回填上游评分。</p>
<p>参考修复通过不证明检查有效，旧补丁未被识别也不代表正确。通道之间及同仓库内的结果可能相关，不能当作独立样本推断泛化率。</p>
<details><summary>来源摘要</summary><p>清单 <code>{data["manifest"]}</code></p>{proofs}</details></section></main>
<script>{script}</script></body></html>"""


def publish(old, pre, post, out):
    return publish_report(old, pre, post, out, version="1.1.65", builder=build, renderer=render)


def publish_report(old, pre, post, out, *, version, builder, renderer):
    scores = post.with_name(f"RepoMind-v{version}-Sol100.json")
    sources = (old, pre, post, scores)
    paths = {p.resolve() for p in sources}
    targets = {ext: Path(str(out) + ext) for ext in (".json", ".html")}
    require(
        len(paths) == 4
        and all(
            p.resolve() not in paths and not p.is_symlink() and not p.is_dir()
            for p in targets.values()
        ),
        "unsafe output path",
    )
    try:
        data = builder(*(paired.prior.read(p) for p in sources))
        payloads = {".json": paired.base.encode(data), ".html": renderer(data).encode("utf8")}
    except (KeyError, TypeError, IndexError, AttributeError, OverflowError) as exc:
        raise ValueError("invalid calibration input") from exc
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as work:
        for ext, payload in payloads.items():
            (Path(work) / ("report" + ext)).write_bytes(payload)
        for ext, path in targets.items():
            os.replace(Path(work) / ("report" + ext), path)
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old", type=Path, help=".64 Calibration JSON")
    parser.add_argument("pre", type=Path, help=".65 PreCalibration JSON")
    parser.add_argument("post", type=Path, help=".65 Calibration next to .65 Sol100 JSON")
    parser.add_argument("--out", required=True, type=Path, help="output prefix")
    try:
        report = publish(**vars(parser.parse_args()))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    for phase, trial in report["trials"].items():
        print(phase, trial["summary"])
