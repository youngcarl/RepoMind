"""Offline, source-checked comparison of opt-in identifier reranking vs unmodified search."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import time
from collections import Counter, defaultdict
from html import escape
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "api")]

from repomind import identifier, indexer  # noqa: E402

from scripts import eval_ranking, eval_retrieval, identifier_cases, ranking_cases  # noqa: E402

MODES = {
    "full": "完整检索",
    "identifier": "标识符增强",
    "no_compact": "去掉名称归一",
    "no_initials": "去掉首字母",
    "no_typo": "去掉纠错",
    "no_suffix": "去掉路径后缀",
}
SETS = {
    "dev": ("开发集", identifier_cases.DEV),
    "holdout": ("保留集", identifier_cases.HOLDOUT),
    "legacy": ("旧题复测", {**eval_retrieval.PROJECTS, **ranking_cases.PROJECTS}),
}


def _run(files, index, query, mode):
    if mode in ("full", "identifier"):
        return indexer.diagnose(files, index, query, mode, limit=20)["results"]
    rules = identifier.RULES - {mode.removeprefix("no_")}
    return indexer._rank(files, index, query, 20, "identifier", True, rules=rules)["results"]


def _predict(files, targets, hits):
    # Empty labels are negative controls. Validate returned evidence on those too,
    # but never treat an arbitrary first file as a target when computing metrics.
    score = eval_ranking.score(files, targets or [next(iter(files))], hits)
    first = hits[0] if hits else {}
    if not targets:
        score = {"retrieved": score["retrieved"], "false_hit": int(bool(hits))}
    return {**score, "alignment": first.get("alignment")}


def _summary(cases, mode):
    positive = [c["runs"][mode] for c in cases if c["targets"]]
    negatives = [c["runs"][mode] for c in cases if not c["targets"]]
    return {
        **{
            metric: sum(r[metric] for r in positive) / len(positive)
            for metric in ("hit@1", "recall@3", "rr@8")
        },
        "false_hits": sum(r["false_hit"] for r in negatives),
        "hits": sum(r["hit@1"] for r in positive),
    }


def variants():
    """Mechanical robustness checks. Never pool these with the authored evaluation."""
    cases = defaultdict(dict)
    for suite in ("dev", "holdout"):
        for project, (source, _) in SETS[suite][1].items():
            questions = defaultdict(lambda: defaultdict(set))
            for path in source:
                if "/" in path:
                    questions["paths"][path.replace("/", "\\")].add(path)
            for chunk in indexer.build_index(source)["chunks"]:
                path, symbol = chunk["path"], chunk["symbol"]
                if symbol == PurePosixPath(path).name:
                    continue
                leaf = symbol.rsplit(".", 1)[-1]
                words = re.findall(r"[A-Z]+(?=[A-Z][a-z]|[^a-zA-Z]|$)|[A-Z]?[a-z]+|\d+", leaf)
                if len(words) < 2:
                    continue
                joined = "".join(words).lower()
                if joined != leaf.lower():
                    questions["joined"][joined].add(path)
                if 3 <= len(words) <= 8 and joined.isalpha():
                    questions["acronyms"]["".join(w[0].upper() for w in words)].add(path)
                if len(joined) >= 7 and joined.isalpha():
                    i = len(joined) // 2
                    questions["missing"][joined[:i] + joined[i + 1 :]].add(path)
            for label, queries in questions.items():
                unique = [
                    (q, sorted(targets))
                    for q, targets in sorted(queries.items())
                    if len(targets) == 1
                ]
                if unique:
                    cases[label][project] = (source, unique)
    return {
        k: ("机械变体 · " + name, cases[k])
        for k, name in (
            ("joined", "去分隔符"),
            ("acronyms", "大写首字母"),
            ("missing", "拼接后缺一字母"),
            ("paths", "反斜杠路径"),
        )
    }


def evaluate():
    suites = {}
    for key, (name, projects) in {**SETS, **variants()}.items():
        cases = []
        for project, (sources, questions) in projects.items():
            files = eval_retrieval.snapshot(sources)
            index = indexer.build_index(files)
            for query, targets in questions:
                runs = {
                    mode: _predict(files, targets, _run(files, index, query, mode))
                    for mode in MODES
                }
                before, after = runs["full"], runs["identifier"]
                metric = "hit@1" if targets else "false_hit"
                delta = (after[metric] - before[metric]) * (1 if targets else -1)
                cases.append(
                    dict(project=project, query=query, targets=targets, runs=runs, delta=delta)
                )
        changes = Counter(c["delta"] for c in cases if c["targets"])
        suites[key] = dict(
            name=name,
            projects=len(projects),
            positive=sum(changes.values()),
            negative=len(cases) - sum(changes.values()),
            gains=changes[1],
            losses=changes[-1],
            metrics={mode: _summary(cases, mode) for mode in MODES},
            cases=cases,
        )
    return suites


def timings(repeat):
    samples = defaultdict(list)
    for _, projects in SETS.values():
        for source, questions in projects.values():
            files = eval_retrieval.snapshot(source)
            index = indexer.build_index(files)
            for query, _ in questions:
                for step in range(repeat + 1):
                    modes = ("full", "identifier")
                    for mode in modes if step % 2 == 0 else reversed(modes):
                        start = time.perf_counter_ns()
                        _run(files, index, query, mode)
                        elapsed = time.perf_counter_ns() - start
                        if step:
                            samples[mode].append(elapsed / 1e6)
    return {
        mode: {
            "n": len(values),
            **{f"p{q}_ms": sorted(values)[math.ceil(len(values) * q / 100) - 1] for q in (50, 95)},
        }
        for mode, values in samples.items()
    }


def _detail(case):
    before, after = (case["runs"][mode] for mode in ("full", "identifier"))

    def paths(rows):
        return " · ".join(map(escape, rows[:3])) or "无结果"

    badge = {1: "改善", -1: "退步", 0: "持平"}[case["delta"]]
    alignment = after["alignment"]
    evidence = "无额外加分"
    if alignment:
        evidence = escape(
            "{query} → {target} · {field} / {rule} +{contribution:g}".format(**alignment)
        )
    target = paths(case["targets"]) if case["targets"] else "负控 · 预期无命中"
    return f"""<details><summary><small class="d{case["delta"]}">{badge}</small> {escape(case["query"])}</summary>
    <p>{escape(case["project"])} / 目标：{target}</p>
    <p>完整检索：{paths(before["retrieved"])}</p><p>标识符增强：{paths(after["retrieved"])}</p>
    <p>增强后首条依据：{evidence}</p></details>"""


def _section(key, suite):
    n = suite["positive"]
    neg = suite["negative"]
    lines = []
    for mode, metrics in suite["metrics"].items():
        bad = f"{metrics['false_hits']}/{neg}" if neg else "—"
        lines.append(f"""<tr><th scope="row">{MODES[mode]}</th><td>{metrics["hits"]}/{n}</td>
        <td>{metrics["recall@3"]:.2%}</td><td>{metrics["rr@8"]:.4f}</td><td>{bad}</td></tr>""")
    cases = sorted(suite["cases"], key=lambda c: (c["delta"] == 0, c["delta"]))
    return f"""<section id="{key}"><h2>{suite["name"]} <small>{suite["projects"]} 个合成项目</small></h2>
    <p>正题 {n} · 负控 {neg}　首位命中改善 <b>{suite["gains"]}</b> 题，退步 <b>{suite["losses"]}</b> 题。</p>
    <div tabindex="0" role="region" aria-label="{suite["name"]}指标"><table>
    <thead><tr><th>排序方式</th><th>首位命中</th><th>Recall@3</th><th>MRR@8</th><th>负控误命中</th></tr></thead>
    <tbody>{"".join(lines)}</tbody></table></div>
    <h3>逐题核对 <small>点击展开前三个文件，变化项优先</small></h3>
    {"".join(map(_detail, cases))}</section>"""


def render(report):
    return (
        """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">
<title>标识符增强实验 · RepoMind</title>
<style>
*{box-sizing:border-box}body{background:#f5f7fb;color:#18243c;font:16px/1.65 system-ui,sans-serif;margin:0}
main{max-width:980px;margin:auto;padding:3vw}header,section{border:1px solid #dfe5ec;background:white;border-radius:18px;padding:clamp(14px,3vw,32px);margin-bottom:18px}
header{background:#14223f;color:white}header small,a{color:#9beadd}a{margin-right:1rem}
h1,h2,h3{line-height:1.35}h1,h2{margin:8px 0}small{color:#596887;font-size:14px;font-weight:500}
p{margin:.5em 0}div{overflow:auto}table{width:100%;border-collapse:collapse;white-space:nowrap;font-variant-numeric:tabular-nums}
th,td{text-align:right;padding:9px;border-bottom:1px solid #e2e7ed}th:first-child{text-align:left}
tbody tr:nth-child(2){background:#e0f6ee;color:#005947;font-weight:700}
summary{cursor:pointer;padding:12px 0}details{border-bottom:1px solid #e2e7ed;overflow-wrap:anywhere}
details p{padding-left:18px;font-size:14px;color:#42506b}summary small{margin-right:6px}
.d1,b{color:#006958}.d-1{color:#ae372a}:focus-visible{outline:3px solid #ee995d;outline-offset:-2px}
</style></head><body><main><header><small>REPOMIND　/　离线检索实验</small>
<h1>拼错一个字母，还能找到实现吗？</h1>
<p>对照完整检索和标识符增强。开发集、保留集分仓；旧题单独复测。均为合成查询，不代表模型准确率。实验不改变 Agent 选取的上下文。</p>
<nav><a href="#dev">开发集</a><a href="#holdout">保留集</a><a href="#legacy">旧题复测</a><a href="#joined">机械变体</a></nav></header>
<section><h2>怎样读表</h2><p>每题最多 20 个片段，逐字核对行号后按首次出现的文件去重。正题统计首位命中、前三文件平均召回率、前八平均倒数排名。负控中任何结果均计误命中，不参与正题均值。</p>
<p>每次从增强模式中关闭一种规则；余下规则仍可接替。首位变化以是否命中目标为准，负控以是否返回结果为准。路径与符号奖励取最大值，不沿导入图扩散。</p>
<p>机械变体是看过主实验结果后补做的压力样本，按新项目中符号和路径生成、剔除多文件歧义。没有计入人工题或计时，不能用来推断实际查询分布。</p></section>
"""
        + "".join(_section(key, suite) for key, suite in report.items())
        + "</main></body></html>\n"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path)
    parser.add_argument(
        "--repeat",
        type=int,
        choices=range(1, 51),
        help="Also time local ranking without indexing, database or network",
    )
    args = parser.parse_args()
    report = evaluate()
    for key, suite in report.items():
        print(key, suite["positive"], "gains", suite["gains"], "losses", suite["losses"])
        for mode, row in suite["metrics"].items():
            print(
                mode,
                row["hits"],
                round(row["recall@3"], 4),
                round(row["rr@8"], 4),
                "false",
                row["false_hits"],
            )
    if args.out_dir:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        eval_ranking._write(
            args.out_dir / "identifier-lab.json",
            json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        )
        eval_ranking._write(args.out_dir / "identifier-lab.html", render(report))
    if args.repeat:
        print("local diagnostic latency", timings(args.repeat))


if __name__ == "__main__":
    main()
