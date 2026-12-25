"""Build the blind review lab from isolated, fixed synthetic inputs only."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import secrets
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "api")]

from repomind.api import create_app  # noqa: E402
from repomind.config import Config, Principal  # noqa: E402
from repomind.worker import work_once  # noqa: E402

from scripts.agentbench import runner  # noqa: E402
from scripts.agentbench.cases import CASES  # noqa: E402
from scripts.agentbench.protocol import BASE_URL, MODEL, Replay  # noqa: E402
from scripts.eval_agent import _write  # noqa: E402

OUTPUT = ROOT / "web/src/decision-lab.json"
BASELINE = ROOT / "scripts/agentbench/decision-oracle.json"
# Reproduce one distinguishing example per fixed behavioral test suite.
NOTES = {
    "sensor": (
        "读数 [9, 8, 9]，上限 8，连续 2 次 → None",
        "等于上限的 8 会打断计数。使用 >= 会把中间的读数当成第二次超限，在下标 1 提前报警。",
    ),
    "feed": (
        "仅有两条记录 [(8, 'x'), (7, 'y')]，每页 2 条 → 下一页游标为 None",
        "恰好装满一页不代表还有下一页。只有剩余条数严格大于页大小时才需要生成游标。",
    ),
    "tags": (
        "['Straße', 'STRASSE'] → ['Straße']",
        "lower() 会留下 ß 和 ss 的区别。用 casefold() 计算去重键，同时保留首次出现的 NFC 显示文本。",
    ),
    "clips": (
        "[(1, 12), (4, 7), (10, 14)] → [(1, 14)]",
        "第二个区间完全嵌在第一个里面。直接写入 7 会缩短右边界，导致最后一段无法合并。要取两个右端点的最大值。",
    ),
    "aisle": (
        "地图 ['#.']，起点和终点都是 (0, 0) → None",
        "起终点相同也可能落在货架上。先检查两个端点是否能通行，再判断是否需要移动。",
    ),
}


def _require(condition, label):
    if not condition:
        raise RuntimeError(f"评审挑战校验失败：{label}")


def _results(with_oracle):
    saved = json.loads(BASELINE.read_text("utf8"))
    _require(saved["dataset_sha256"] == runner.dataset_digest(), "内置用例版本")
    _require(set(saved["cases"]) == set(NOTES) == {case.slug for case in CASES}, "题目清单")
    for slug, metrics in saved["cases"].items():
        _require(runner.oracle_valid(metrics), "对照组")
        if with_oracle:
            if os.getenv("REPOMIND_VERIFY_SAMPLE") != "1":
                raise RuntimeError("Docker 验收需设置 REPOMIND_VERIFY_SAMPLE=1")
            from scripts.agentbench.oracle import run_oracle

            current = run_oracle(slug)
            _require(runner.oracle_valid(current) and metrics == current, slug)
    return saved["cases"]


def _choice(client, cfg, reviewer, case, symbol, preview, request, scenario, metrics, scratch):
    # Capture only transport-bound business fields. Do not serialize task objects,
    # raw event strings, provider envelopes, HTTP headers, IDs or timestamps.
    replay = Replay(case, scenario, cfg.provider)
    sizes = []
    diagnostic = ""
    rejected_edit = ""

    def capture(req):
        nonlocal diagnostic, rejected_edit
        result = replay(req)
        body = json.loads(json.loads(req.content)["messages"][-1]["content"])
        if "evidence" in body:
            sizes.append(sum(len(s["snippet"]) for s in body["evidence"]))
        else:
            sizes.append(sum(map(len, body["sources"].values())))
        if "diagnostic" in body:
            diagnostic = body["diagnostic"]
            rejected_edit = body["previous_edits"][0]["after"]
        return result

    task = (
        client.post(
            "/api/tasks",
            json=dict(
                **request, mode="remote", confirm_remote=True, context_digest=preview["digest"]
            ),
            headers={"Idempotency-Key": f"decision-{case.slug}-{scenario}"},
        )
        .raise_for_status()
        .json()
    )
    url = "/api/tasks/" + task["id"]
    _require(work_once(cfg, client.app.state.sessions, httpx.MockTransport(capture)), "领取任务")
    job = client.get(url).raise_for_status().json()
    _require(not replay.issues and job["status"] == "pending_review", "模拟协议和队列")
    _require([ch["status"] for ch in job["checks"]] == ["passed"] * 3 + ["skipped"], "静态检查")
    _require(
        client.get(url + "/context", headers=reviewer).raise_for_status().json() == preview, "授权"
    )
    refs = client.get(url + "/references", headers=reviewer).raise_for_status().json()
    _require(refs["status"] == "recorded", "登记")
    (item,) = [obj for obj in refs["items"] if obj["mention"] == symbol]
    (candidate,) = item["candidates"]
    _require(candidate["path"] == case.target and candidate["symbol"] == symbol, "符号归属")
    expected = scenario == "repair"
    _require(len(sizes) == replay.calls == job["usage"]["calls"] == 2 + expected, "调用预算")
    _require(
        bool(diagnostic) == expected and rejected_edit == (")" if expected else ""), "修正反馈"
    )
    stages = [
        dict(**frame, characters=size, coverage=grade)
        for frame, size, grade in zip(refs["stages"], sizes, candidate["coverage"], strict=True)
    ]
    patch = job["diff"]
    _require(hashlib.sha256(patch.encode()).hexdigest() == refs["patch_sha256"], "补丁摘要")
    # Apply with Git, compare the whole tree, then and only then associate counts.
    label = runner._patch_label(case, patch, scratch)
    _require(label == ("gold" if expected else "near_miss"), "补丁归属")
    counts = metrics[label]
    approve = counts["hidden_failed"] == 0
    issues = []
    delivered = runner._review(client, url, reviewer, job, case, approve, issues)
    _require(not issues and delivered == approve, "交付门禁")
    return dict(
        patch=patch,
        patch_sha256=refs["patch_sha256"],
        decision="approve" if approve else "reject",
        diagnostic=diagnostic,
        rejected_edit=rejected_edit,
        stages=stages,
        hunks=candidate["hunks"],
        **counts,
    )


def generate(*, with_oracle=False, adapter="openai"):
    """Reconstruct in a fresh workspace. The dataset and targets are not caller inputs."""
    _require(adapter in ("openai", "anthropic"), "未知协议")
    metrics = _results(with_oracle)
    scratch = ROOT / ".local" / "decision"
    scratch.mkdir(parents=True, exist_ok=True)
    rows = []
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        dev, other = secrets.token_hex(24), secrets.token_hex(24)
        cfg = Config(
            database=f"sqlite:///{Path(tmp).resolve().as_posix()}/replay.db",
            demo=False,
            embedded=False,
            provider=adapter,
            base_url=BASE_URL,
            model=MODEL,
            key="fixture-only",
            keys={
                dev: Principal("Decision", "Author", "developer"),
                other: Principal("Decision", "Reviewer", "reviewer"),
            },
        )
        reviewer = {"Authorization": "Bearer " + other}
        with TestClient(create_app(cfg), headers={"Authorization": "Bearer " + dev}) as client:
            for i, original in enumerate(CASES):
                symbol = next(
                    node.name
                    for node in ast.parse(original.before).body
                    if isinstance(node, ast.FunctionDef)
                )
                case = replace(
                    original, prompt=original.prompt + f" 修改 `{original.target}` 的 `{symbol}`。"
                )
                repo = runner._upload(client, case)
                request = dict(repo_id=repo["id"], prompt=case.prompt, excluded_paths=[])
                preview = (
                    client.post("/api/context/preview", json=request).raise_for_status().json()
                )
                pair = ("near_miss", "repair") if not i % 2 else ("repair", "near_miss")
                choices = [
                    _choice(
                        client,
                        cfg,
                        reviewer,
                        case,
                        symbol,
                        preview,
                        request,
                        scenario,
                        metrics[case.slug],
                        Path(tmp),
                    )
                    for scenario in pair
                ]
                example, lesson = NOTES[case.slug]
                rows.append(
                    dict(
                        slug=case.slug,
                        title=case.title,
                        prompt=case.prompt,
                        target=case.target,
                        symbol=symbol,
                        example=example,
                        lesson=lesson,
                        choices=choices,
                    )
                )
    return {"version": 1, "cases": rows}


def main():
    parser = argparse.ArgumentParser(description="离线重建评审挑战，不请求真实模型")
    parser.add_argument(
        "--oracle", action="store_true", help="实际运行内置 Docker 验收并核对锁定结果"
    )
    parser.add_argument("--adapter", choices=["openai", "anthropic"], default="openai")
    parser.add_argument("--write", action="store_true", help="显式更新前端数据；默认仅核对")
    args = parser.parse_args()
    result = generate(with_oracle=args.oracle, adapter=args.adapter)
    data = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    if args.write:
        _write(OUTPUT, data)
    elif not OUTPUT.exists() or OUTPUT.read_bytes() != data.encode():
        raise SystemExit("评审挑战与当前源码不一致。请先核对变更。")
    print(
        "5 cases, 10 reviewed patches, 25 mock calls;",
        args.adapter,
        "Docker verified" if args.oracle else "frozen oracle",
        "; no live inference",
    )


if __name__ == "__main__":
    main()
