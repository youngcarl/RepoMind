"""Run the isolated RepoMind contract benchmark. No API credentials, live calls or input paths."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "api")]

from scripts.agentbench.protocol import ADAPTERS  # noqa: E402
from scripts.agentbench.runner import evaluate  # noqa: E402


def _write(path: Path, data: str):
    """Do not leave a partially written report after interruption."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf8", newline="\n", dir=path.parent, delete=False
    ) as f:
        temp = Path(f.name)
        try:
            f.write(data)
        except Exception:
            f.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def publish(report, directory: Path):
    from scripts.agentbench.report import render

    stem = "agentbench-" + report["adapter"]
    content = render(report)
    encoded = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    _write(directory / (stem + ".html"), content)
    _write(directory / (stem + ".json"), encoded)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="RepoMind 内置合成协议基准：不调用真实模型，不读取用户仓库。"
    )
    parser.add_argument("--adapter", choices=ADAPTERS, default="openai", help="模拟的传输协议封装")
    parser.add_argument(
        "--oracle", action="store_true", help="附加 Docker 行为对照（需 REPOMIND_VERIFY_SAMPLE=1）"
    )
    parser.add_argument("--out-dir", type=Path, help="导出离线 HTML 和 JSON 报告")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出完整结果")
    args = parser.parse_args(argv)
    try:
        report = evaluate(
            ROOT / ".local" / "agentbench", adapter=args.adapter, with_oracle=args.oracle
        )
        if args.out_dir:
            publish(report, args.out_dir)
    except (RuntimeError, OSError) as exc:
        print(f"基准未完成：{exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    else:
        stats = report["summary"]
        print(f"RepoMind · {args.adapter} 模拟协议（无模型推理，结果不是模型准确率）")
        print(
            f"预期命中 {stats['matched']}/{stats['runs']} · 模拟请求 {stats['calls']} · "
            f"修正 {stats['repaired']} · 已验证交付包 {stats['handoffs']}"
        )
        print(f"目标文件 Hit@3 {stats['retrieved_at_3']}/{stats['cases']}")
        print(
            "Docker 隐藏测试识别近似错误："
            + (f"{stats['semantic_misses']}/{stats['cases']}" if args.oracle else "未执行")
        )
        for row in report["cases"]:
            for run in row["runs"]:
                if not run["matched"]:
                    print(f"FAIL {row['slug']}/{run['scenario']}: {', '.join(run['issues'])}")
        if args.out_dir:
            print(f"报告：{args.out_dir / ('agentbench-' + args.adapter + '.html')}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    # Redirected stdout must also be valid UTF-8 JSON on non-UTF-8 Windows hosts.
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and not stream.isatty():
            stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
