"""Self-contained, offline visualization of v9 post-score controls."""

import argparse
import json
import os
import tempfile
from collections import Counter
from html import escape
from pathlib import Path

LABELS = {
    "pass": "通过",
    "assertion": "断言失败",
    "exception": "运行异常",
    "invalid": "无效",
    "error": "执行错误",
}
RED = ("assertion", "exception")
NAMES = ("复现", "边界", "保留", "迁移", "兼容")


def strip(values):
    if len(values) != 5 or any(v not in LABELS for v in values):
        raise ValueError("expected five verdicts")
    return "".join(
        f'<span class="{s}" title="{k}：{LABELS[s]}">{LABELS[s]}</span>'
        for k, s in zip(NAMES, values, strict=True)
    )


def render(scores, cal):
    if (
        cal["label"] != "post_score_only"
        or cal["report_sha256"] != scores["report_sha256"]
        or scores["profile"] != "contract-v9"
        or len({r["id"] for r in scores["results"]}) != 100
    ):
        raise ValueError("wrong batch")
    old, allcases = [], []
    size = hit = green = valid_control = three = red_to_green = 0
    counts = Counter()
    for row, control in zip(scores["results"], cal["results"], strict=True):
        if (
            row["id"] != control["id"]
            or row["control_sha"] != control["control_sha"]
            or control.get("unapplied")
        ):
            raise ValueError("control mismatch")
        key = escape(row["id"])
        ref = control["reference"]
        baseline = row["execution"]["baseline"] + row["contract"]["baseline"]
        counts.update(ref)
        valid_control += int(ref == ["pass"] * 5)
        three += int(ref[:3] == ["pass"] * 3)
        red_to_green += sum(a in RED and b == "pass" for a, b in zip(baseline, ref, strict=True))
        lines = f'<div class="line"><b>参考修复</b>{strip(ref)}</div>'
        if control["old"]:
            size += 1
            states = control["old"]["states"]
            distinguish = any(a == "pass" and b in RED for a, b in zip(ref, states, strict=True))
            hit += int(distinguish)
            green += int(states == ["pass"] * 5)
            status = (
                "识别" if distinguish else "旧补丁全绿" if states == ["pass"] * 5 else "未能区分"
            )
            old.append(
                f'<article><h3>{key}<em>{status}</em></h3>{lines}<div class="line"><b>旧错误补丁</b>{strip(states)}</div></article>'
            )
        allcases.append(
            f'<article><h3>{key}</h3><div class="line"><b>原版</b>{strip(baseline)}</div>{lines}</article>'
        )
    numbers = cal["summary"]
    if (size, hit, green, valid_control, three) != (
        numbers["old_patches"],
        numbers["detected"],
        numbers["undistinguished_all_green"],
        numbers["all_five_pass"],
        numbers["first_three_pass"],
    ):
        raise ValueError("count mismatch")
    header = (
        '<div class="line header"><b>检查对象</b>'
        + "".join(f"<span>{n}</span>" for n in NAMES)
        + "</div>"
    )
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>RepoMind · 评分后校准</title>
<style>
*{{box-sizing:border-box}}body{{background:#f3f5f7;color:#172f40;font:16px/1.7 system-ui,sans-serif;margin:0}}
main{{max-width:980px;margin:auto;padding:32px 18px 72px}}small{{letter-spacing:.09em;font-weight:700;color:#24605e}}
h1{{font-size:clamp(24px,4vw,38px);line-height:1.35}}h2,summary{{font-size:21px;font-weight:700;margin-top:34px}}
h3{{font-size:16px;margin:0 0 10px;overflow-wrap:anywhere}}em{{font:500 13px system-ui;color:#9d4325;margin-left:10px}}
summary{{cursor:pointer}}.stats{{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;color:white}}
.stats div{{background:#14384b;padding:14px;border-radius:10px}}strong{{display:block;font-size:clamp(18px,4vw,34px)}}
article{{padding:15px;border-radius:12px;background:white;margin:9px 0;border:1px solid #dae4e9}}
.line{{display:grid;gap:6px;grid-template-columns:1.2fr repeat(5,1fr);text-align:center;font-size:14px;margin:6px 0}}
.header{{position:sticky;top:0;padding:12px 15px;font-weight:700;background:#e3eaee;border-radius:7px}}
.line span{{padding:6px 0;border-radius:5px}}.pass{{background:#d5f1e7;color:#0c5741}}
.assertion,.exception{{background:#ffe4d5;color:#852f19}}.error,.invalid{{background:#e7ebf1;color:#494f57}}b{{align-self:center}}
@media(max-width:580px){{.line{{font-size:12px;gap:3px}}article, .header{{padding:9px 6px}}.stats{{font-size:12px;gap:5px}}.stats div{{padding:8px}}}}
</style><main><small>REPOMIND / 1.1.63　·　独立复核</small>
<h1>新测试能识别上轮的错误补丁吗？</h1>
<div class="stats"><div><strong>{hit}/{size}</strong>可靠识别</div><div><strong>{green}/{size}</strong>旧错误补丁五项全绿</div>
<div><strong>{valid_control}/100</strong>参考修复五项全绿</div></div>
<p>只有同一项测试在参考修复上通过、在已知错误补丁上断言失败或出现运行异常，才算识别。无效、超时、双方一起失败都不算。参考修复是已通过选定上游用例的对照，不能代表唯一正确实现。</p>
<h2>旧错误补丁对照 · {size} 份</h2>
<p>上轮 45 次误判中，仅这 {size} 份保留了摘要匹配的补丁，均为连续两轮误判题的第二次候选。该子集不是随机样本，不能外推到另外 {45 - size} 轮。回放在首轮评分后进行，不改变成绩。</p>
{header}{"".join(old)}
<details><summary>展开原版和参考修复 · 100 题</summary>
<p>参考修复通过原三项的有 {three} 题。500 项检查中，参考修复上通过 {counts["pass"]} 项、断言失败 {counts["assertion"]} 项、运行异常 {counts["exception"]} 项、无效或执行错误 {counts["invalid"] + counts["error"]} 项。其中 {red_to_green} 项在原版失败或异常、在参考修复上通过。</p>
{header}{"".join(allcases)}</details></main></html>"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scores", type=Path)
    parser.add_argument("calibration", type=Path)
    args = parser.parse_args()
    (scores,) = json.loads(args.scores.read_bytes())
    content = render(scores, json.loads(args.calibration.read_bytes()))
    target = args.calibration.with_suffix(".html")
    if target.resolve() in {args.scores.resolve(), args.calibration.resolve()}:
        raise ValueError("input collision")
    with tempfile.NamedTemporaryFile("wb", delete=False, dir=target.parent) as f:
        f.write(content.encode("utf8"))
    os.replace(f.name, target)
    print(target)
