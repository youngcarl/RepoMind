"""Offline four-probe patch review. No network, execution of probe code, or score updates."""

import argparse
import json
import os
import sys
import tempfile
from hashlib import sha256
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "api")]
from repomind.probe_rank import RED, STATES  # noqa: E402

from scripts import oss100_report as report  # noqa: E402

require = report.require
# Freeze the source cohorts and their ordering, not just an arbitrary count of 20 + 10.
SCORE_PIN = "e722c6d4f633b5e6d5dd7f4d9a79a8c8891973472c73bce1564751fd1e29cf7c"
CALIBRATION_PIN = "9be4cae90fdfdfbcbf699e803215fa357526fa2a977b58ffb53041d688c30b78"
KINDS = {"old": "历史错误补丁", "control": "正向对照补丁"}
LABELS = {
    "pass": "通过",
    "assertion": "断言失败",
    "exception": "运行异常",
    "invalid": "无效",
    "error": "执行错误",
}
OUTCOMES = ("baseline", "candidate", "reference")


def fingerprint(obj):
    data = json.dumps(
        obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return sha256(data.encode()).hexdigest()


def cohort(scores, calibration):
    require(
        fingerprint(scores) == SCORE_PIN and fingerprint(calibration) == CALIBRATION_PIN,
        "changed v1.1.64 release anchors",
    )
    (batch,) = scores
    require(
        batch["manifest_sha256"] == calibration["manifest"] == report.PIN
        and batch["model"] == calibration["model"] == report.base.MODEL
        and batch["label"] == "first"
        and calibration["label"] == "post_score_only",
        "wrong review protocol",
    )
    old = {r["id"]: r["old"]["patch_sha256"] for r in calibration["results"] if r["old"]}
    controls = [r for r in batch["results"] if r["ok"] and r["id"] not in old][:10]
    expected = {key: ("old", sha) for key, sha in old.items()}
    expected.update({r["id"]: ("control", r["patch"]) for r in controls})
    cases = {r["id"]: r for r in batch["results"]}
    require(
        len(old) == 20
        and len(expected) == 30
        and set(expected) <= cases.keys()
        and len({sha for _, sha in expected.values()}) == 30,
        "review cohort mismatch",
    )
    return expected, cases


def validate(doc, scores, calibration):
    expected, cases = cohort(scores, calibration)
    require(
        type(doc) is dict
        and set(doc) == {"model", "label", "manifest", "results"}
        and doc["model"] == report.base.MODEL
        and doc["label"] == "separate_patch_review"
        and doc["manifest"] == report.PIN
        and type(doc["results"]) is list
        and len(doc["results"]) == len(expected),
        "review header",
    )
    for row in doc["results"]:
        require(
            type(row) is dict
            and set(row) == {"id", "kind", "patch_sha256", "probes", "usage", *OUTCOMES}
            and type(row["id"]) is str
            and row["id"] in expected
            and (row["kind"], row["patch_sha256"]) == expected.pop(row["id"]),
            "unbound or duplicate reviewed patch",
        )
        usage = row["usage"]
        require(
            type(usage) is dict
            and set(usage) == {"input", "output"}
            and all(type(n) is int and n >= 0 for n in usage.values()),
            "invalid token counts",
        )
        require(
            all(
                type(row[key]) is list
                and len(row[key]) == 4
                and all(type(s) is str and s in STATES for s in row[key])
                for key in OUTCOMES
            ),
            "invalid review outcomes",
        )
        probes = row["probes"]
        require(type(probes) is list and len(probes) == 4, "expected four probes")
        for probe in probes:
            require(type(probe) is dict and set(probe) == {"source", "sha256"}, "probe fields")
            source = probe["source"]
            require(
                type(source) is str
                and source.strip()
                and len(source) <= 4096
                and not report.base.indexer.is_sensitive(source)
                and probe["sha256"] == sha256(source.encode()).hexdigest(),
                "invalid or sensitive review probe",
            )
    require(not expected, "incomplete cohort")
    return cases


def red_after_green(before, after):
    """One-based probe positions. Invalid and infrastructure errors never vote."""
    return [
        i
        for i, (left, right) in enumerate(zip(before, after, strict=True), 1)
        if left == "pass" and right in RED
    ]


def signals(row):
    # Compute the deployable rules without access to reference states or group labels.
    baseline, candidate = row["baseline"], row["candidate"]
    blind = red_after_green(baseline, candidate)
    measurable = any(
        a == "pass" and b in ("pass", *RED) for a, b in zip(baseline, candidate, strict=True)
    )
    reference = row["reference"]
    forward = red_after_green(reference, candidate)
    reverse = red_after_green(candidate, reference)
    return dict(
        blind=blind,
        measurable=measurable,
        strict=len(blind) >= 2,
        forward=forward,
        reverse=reverse,
        clean=bool(forward) and not reverse,
    )


def summarize(rows):
    stats = {}
    for kind in KINDS:
        group = [r for r in rows if r["kind"] == kind]
        items = [signals(r) for r in group]
        stats[kind] = dict(
            n=len(group),
            **{
                key: sum(bool(it[key]) for it in items)
                for key in ("measurable", "blind", "strict", "forward", "reverse", "clean")
            },
            mixed=sum(bool(it["forward"] and it["reverse"]) for it in items),
            blind_pairs=sum(len(it["blind"]) for it in items),
            forward_pairs=sum(len(it["forward"]) for it in items),
            reverse_pairs=sum(len(it["reverse"]) for it in items),
            unusable=sum(
                s in ("invalid", "error") for row in group for key in OUTCOMES for s in row[key]
            ),
        )
    return stats


def rate(num, denom):
    return f"{num}/{denom}（{num / denom:.0%}）"


def positions(indices):
    return "、".join(map(str, indices)) or "无"


def case_card(row, case):
    flags = signals(row)
    key = escape(row["id"])
    title = escape(case["question"].splitlines()[0])
    verdict = (
        "≥2 项报警"
        if flags["strict"]
        else "1 项报警"
        if flags["blind"]
        else "未报警"
        if flags["measurable"]
        else "无可比原版绿项"
    )
    rows = []
    for i, probe in enumerate(row["probes"], 1):
        cells = "".join(
            f'<td class="{row[k][i - 1]}">{LABELS[row[k][i - 1]]}</td>' for k in OUTCOMES
        )
        votes = [
            text
            for k, text in (("blind", "盲报"), ("forward", "正向"), ("reverse", "反向"))
            if i in flags[k]
        ]
        rows.append(f"<tr><th>{i}</th>{cells}<td>{' · '.join(votes) or '—'}</td></tr>")
    snippets = "".join(
        f"<details><summary>探针 {i} · <code>{p['sha256'][:12]}</code></summary>"
        f"<pre>{escape(p['source'])}</pre></details>"
        for i, p in enumerate(row["probes"], 1)
    )
    return f"""<details class="case">
    <summary><b>{key}</b>　{verdict}<span>正向 {positions(flags["forward"])} · 反向 {positions(flags["reverse"])} · 净命中 {"是" if flags["clean"] else "否"}</span></summary>
    <h3>{title}</h3><p>待审补丁 <code>{row["patch_sha256"]}</code></p>
    <p>探针编号：盲报 {positions(flags["blind"])}　·　输入 {row["usage"]["input"]:,} / 输出 {row["usage"]["output"]:,} tokens</p>
    <div class="scroll"><table><thead><tr><th>探针</th><th>原版</th><th>待审补丁</th><th>上游参考</th><th>信号</th></tr></thead>
    <tbody>{"".join(rows)}</tbody></table></div>{snippets}</details>"""


STYLE = """
*{box-sizing:border-box}body{background:#f1f5f9;color:#183045;margin:0;font:16px/1.7 system-ui,sans-serif}
main{max-width:1060px;padding:36px 18px;margin:auto}h1,h2,h3{line-height:1.3}h1{font-size:clamp(29px,4vw,45px)}
small,a,summary span,.pass{color:#056c5d}small{font-weight:bold;letter-spacing:.13em}a{margin-right:18px}
section,.case{padding:18px;background:white;border:1px solid #d6e0eb;border-radius:12px;margin:14px 0}
h2{margin-top:1.5em}section h2{margin-top:0}.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%}
th,td{text-align:left;white-space:nowrap;border-bottom:1px solid #d9e5eb;padding:10px}thead{background:#eef5f7}
summary{cursor:pointer;overflow-wrap:anywhere}summary span{display:block;font-size:14px;padding-left:1.25em}
details[open]>summary{padding-bottom:10px}code,pre{font:14px/1.55 ui-monospace,monospace;overflow-wrap:anywhere}
pre{white-space:pre-wrap;padding:12px;background:#eff5f9}.assertion,.exception{color:#ad4210}
.invalid,.error,footer{color:#556577}footer{padding:20px 0;font-size:14px}
"""


def render(doc, cases):
    rows = doc["results"]
    stats = summarize(rows)
    blind, replay, sections = [], [], []
    for kind, name in KINDS.items():
        s = stats[kind]
        n = s["n"]
        blind.append(f"""<tr><th>{name}</th><td>{s["measurable"]}/{n}</td>
        <td>{rate(s["blind"], n)}</td><td>{rate(s["strict"], n)}</td><td>{s["blind_pairs"]}/{4 * n}</td></tr>""")
        replay.append(f"""<tr><th>{name}</th><td>{rate(s["forward"], n)}</td><td>{rate(s["reverse"], n)}</td>
        <td>{s["mixed"]}/{n}</td><td>{rate(s["clean"], n)}</td>
        <td>{s["forward_pairs"]} / {s["reverse_pairs"]}</td></tr>""")
        cards = "".join(case_card(r, cases[r["id"]]) for r in rows if r["kind"] == kind)
        sections.append(f"""<h2 id="{kind}">{name} · {n} 份</h2>
        <p>展开查看每条探针及其三次执行记录。该组无效或执行错误 {s["unusable"]}/{n * 12} 次。</p>{cards}""")
    old, ctrl = stats["old"], stats["control"]
    usage = {k: sum(r["usage"][k] for r in rows) for k in ("input", "output")}
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline';base-uri 'none';form-action 'none'">
<title>RepoMind · 独立补丁审查复核</title><style>{STYLE}</style></head><body><main>
<small>REPOMIND · v1.1.65　/　独立补充实验</small><h1>四项审查能发现哪些补丁风险？</h1>
<p>以一项信号报警：20 份历史错误补丁中标出 <b>{old["blind"]} 份</b>，10 份正向对照中误报 <b>{ctrl["blind"]} 份</b>。
要求至少两项时分别为 <b>{old["strict"]} 份</b>和 <b>{ctrl["strict"]} 份</b>。没有报警不等于补丁正确。</p>
<nav><a href="#blind">盲报</a><a href="#replay">参考回放</a><a href="#old">历史错误</a><a href="#control">正向对照</a></nav>
<section id="blind"><h2>一、看不到参考补丁时</h2>
<p>只比较同一探针的原版与待审补丁。原版通过、待审补丁断言失败或运行异常，记一个报警信号。两档阈值均以整组补丁为分母；有可比项指至少一个原版通过且待审结果可用的探针。</p>
<div class="scroll"><table><thead><tr><th>样本</th><th>有可比项</th><th>至少 1 项</th><th>至少 2 项</th><th>报警探针</th></tr></thead><tbody>{"".join(blind)}</tbody></table></div>
<p>正向对照是已通过当时评分的候选，不是上游参考。对这组的报警按该评分口径记为误报。原版行为也可能正是待修复的缺陷；同一补丁的多项信号未必独立。</p></section>
<section id="replay"><h2>二、加入上游参考后复盘</h2>
<p>正向：同一探针参考通过、待审失败。反向：待审通过、参考失败。净命中：至少一项正向且没有反向。正反并存计入两列，不简单相减。无效和执行错误都不算失败信号。</p>
<div class="scroll"><table><thead><tr><th>样本</th><th>正向</th><th>反向</th><th>正反并存</th><th>净命中</th><th>探针数 正 / 反</th></tr></thead><tbody>{"".join(replay)}</tbody></table></div>
<p>回放不要求原版通过，因此与盲报不是同一指标。正向对照出现差异仅表示与参考行为不一致；参考回放不能当作实际盲判成绩。</p></section>
<section><h2>样本与边界</h2><p>历史错误：v1.1.64 校准集中的 20 份 v1.1.62 失败补丁。正向对照：排除这 20 道题后，按 v1.1.64 首轮记录顺序取前 10 份已交付补丁。样本非随机，不能据此推断总体准确率。</p>
<p>评审代理只接收题面、原版公开上下文和一份未标注对错的补丁，每份生成 4 个探针，封存后分别评测。此实验不并入十项主协议，不改变正式百题解题率。</p>
<p>模型 <code>{report.base.MODEL}</code> · 输入 {usage["input"]:,} / 输出 {usage["output"]:,} tokens。离线复核只验证记录结构、样本身份和脚本摘要并重算计数，不执行探针，不独立证明封存顺序或评测过程。</p></section>
{"".join(sections)}
<footer>复核记录指纹 <code>{fingerprint(doc)}</code></footer></main></body></html>"""


def publish(source, out):
    require(
        out.suffix.lower() == ".html"
        and not out.is_symlink()
        and source.resolve() != out.resolve(),
        "expected a separate HTML output",
    )
    folder = source.parent
    doc = report.base.read(source)
    scores = json.loads(
        report.base.blob(folder / "RepoMind-v1.1.64-Sol100.json", 32 << 20).decode("utf8"),
        object_pairs_hook=report.base.unique,
    )
    calibration = report.base.read(folder / "RepoMind-v1.1.64-Calibration.json")
    cases = validate(doc, scores, calibration)
    data = render(doc, cases).encode()
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as folder_name:
        staged = Path(folder_name) / out.name
        staged.write_bytes(data)
        os.replace(staged, out)
    return summarize(doc["results"])


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    print(json.dumps(publish(args.source, args.out), sort_keys=True))
