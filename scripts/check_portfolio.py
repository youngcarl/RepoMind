"""Cross-check the published portfolio against local retrieval and static fixtures.

This does not run a model, PostgreSQL, containers or the synthetic repository code.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from dataclasses import asdict
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.agentbench.cases import CASES  # noqa: E402
from scripts.agentbench.protocol import SCENARIOS  # noqa: E402
from scripts.eval_retrieval import evaluate  # noqa: E402


def require(ok, message):
    if not ok:
        raise ValueError(message)


class Body(HTMLParser):
    """Read text, not CSS sizes, attributes or comments."""

    def __init__(self):
        super().__init__()
        self.parts = []
        self.visible = False

    def handle_starttag(self, tag, attrs):
        if tag in ("body", "style", "script"):
            self.visible = tag == "body"

    def handle_endtag(self, tag):
        if tag in ("body", "style", "script"):
            self.visible = tag != "body"

    def handle_data(self, data):
        if self.visible:
            self.parts.append(data)


def text(path):
    source = (ROOT / path).read_text(encoding="utf-8")
    if path.endswith(".html"):
        parser = Body()
        parser.feed(source)
        parser.close()
        source = " ".join(parser.parts)
    return re.sub(r"\s+", "", source)


def contains(doc, source, *facts):
    for fact in facts:
        bound = r"(?:(?<![\d.])|(?<=@3))" if fact[0].isdigit() else ""
        require(
            re.search(bound + re.escape(fact), source), f"{doc}: missing or stale claim: {fact}"
        )


def retrieval(page, cv):
    result = evaluate()
    rows = result["cases"]
    n = len(rows)
    projects = len({r["project"] for r in rows})
    hits = second = missed = 0
    recall = 0.0
    for row in rows:
        gold = set(row["targets"])
        paths = row["retrieved"]
        ranks = [i for i, p in enumerate(paths, 1) if p in gold]
        first = min(ranks, default=None)
        hits += first == 1
        second += first == 2
        missed += first is None
        recall += len(gold.intersection(paths[:3])) / len(gold)
        if first == 2:
            require("jobs/retry.py" in gold and ranks == [2, 3], "Mailer example no longer matches")
    top = f"{hits / n * 100:g}%"
    macro = f"{recall / n * 100:g}%"
    require(
        result["hit@1"] == hits / n and result["recall@3"] == recall / n,
        "Retrieval calculation drift",
    )
    for doc, source in (("project.html", page), ("portfolio.md", cv)):
        contains(doc, source, f"{projects}个合成仓库", f"{n}道中文", f"{hits}题首位命中", macro)
    contains(
        "project.html", page, macro + "检索宏平均Recall@3", f"{second}题排第二", f"{missed}题未命中"
    )
    contains(
        "portfolio.md",
        cv,
        "首位命中率" + top,
        f"检索{top}/{macro}",
        f"{missed}题没有命中",
        "排第2、3",
    )
    # The condensed resume repeats the macro score; check every occurrence.
    values = re.findall(r"Recall@3[为达:=：]*([\d.]+%)", cv)
    require(values and set(values) == {macro}, f"portfolio.md: Recall@3 {values} != {macro}")
    print(f"Retrieval: {projects} projects, {n} questions, Hit@1 {top}, macro Recall@3 {macro}.")


def evidence(page, cv):
    oracle = json.loads((ROOT / "scripts/agentbench/decision-oracle.json").read_bytes())
    dataset = json.dumps(
        [asdict(c) for c in CASES], sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )
    require(
        hashlib.sha256(dataset.encode()).hexdigest() == oracle["dataset_sha256"],
        "Stale fixture digest",
    )
    n = len(CASES)
    total = n * len(SCENARIOS)
    negative = n * sum(s.status == "failed" for s in SCENARIOS.values())
    ratio = f"{total}/{total}"
    contains(
        "project.html", page, ratio + "每种协议", f"{negative}条预期失败", "模拟OpenAI", "Anthropic"
    )
    contains(
        "portfolio.md",
        cv,
        "每种协议" + ratio,
        f"{n}个合成项目×{len(SCENARIOS)}种固定响应",
        f"{negative}次预期失败",
        f"{n}个刻意构造的错误",
    )
    report = text("web/public/agentbench-openai.html")
    contains(
        "AgentBench",
        report,
        "场景符合预期" + ratio,
        f"Docker行为验证·{n}/{n}个案例",
        f"{n * sum(s.calls for s in SCENARIOS.values())}次固定响应调用",
    )
    for case in CASES:
        tests = oracle["cases"][case.slug]
        bad = tests["near_miss"]
        require(
            bad["visible"] > 0
            and bad["visible_failed"] == 0
            and 0 < bad["hidden_failed"] <= bad["hidden"]
            and tests["gold"]["hidden_failed"] == 0,
            f"{case.slug}: invalid semantic control",
        )

    sensor = CASES[0]
    require(
        sensor.slug == "sensor"
        and sensor.after.replace("value > limit", "value >= limit") == sensor.near_miss
        and sensor.after != sensor.near_miss,
        "Sensor comparator drift",
    )
    contains(
        "sensor hidden test",
        re.sub(r"\s+", "", sensor.hidden),
        "assertIsNone(first_alarm([9,8,9],8,2))",
    )
    sample = oracle["cases"]["sensor"]["near_miss"]
    visible, hidden = sample["visible"], sample["hidden"]
    contains(
        "project.html",
        page,
        sensor.target,
        "提案value>=limit",
        "修正value>limit",
        "[9,8,9]",
        f"{visible}/{visible}项已有测试",
        f"{hidden - sample['hidden_failed']}/{hidden}项隐藏测试",
    )
    contains("portfolio.md", cv, "9、8、9", "上限8", "严格超限", f"{visible}个已有测试")
    print(
        f"Static fixtures: {total} protocol scenarios ({negative} expected failures), {n} hidden counterexamples."
    )


def main():
    page = text("docs/project.html")
    cv = text("docs/portfolio.md")
    retrieval(page, cv)
    evidence(page, cv)
    # Cross-document consistency only. The database proof is a separate integration test.
    contains("project.html", page, "1/6", "6次评审", "1次生效", "5次返回409")
    contains("portfolio.md", cv, "16次提交", "8个唯一任务", "6个并发评审", "1个200", "5个409")
    print("Portfolio OK")


if __name__ == "__main__":
    try:
        main()
    except (KeyError, ValueError, OSError) as exc:
        raise SystemExit(f"Portfolio check failed: {exc}") from exc
