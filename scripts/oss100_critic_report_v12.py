"""Offline paired alarm calibration; no provider, candidate selection or test execution."""

import argparse
import json
import os
import sys
import tempfile
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "api")]
from repomind import critic_rank  # noqa: E402

from scripts import oss100_critic_report as legacy  # noqa: E402

require = legacy.require
read = legacy.report.base.read
ROLES = ("越界", "遗漏", "竞争需求", "交互")


def validate(doc, scores, calibration):
    require(type(doc) is dict and type(doc.get("results")) is list, "review document")
    rows = []
    for row in doc["results"]:
        require(
            type(row) is dict
            and type(row.get("repeat")) is list
            and len(row["repeat"]) == 4
            and all(type(x) is str and x in legacy.STATES for x in row["repeat"]),
            "repeat states",
        )
        rows.append({k: v for k, v in row.items() if k != "repeat"})
    return legacy.validate(dict(doc, results=rows), scores, calibration)


def alarms(row):
    return critic_rank.signals(row["baseline"], row["repeat"], row["candidate"])


def summary(rows):
    stats = {}
    for kind in legacy.KINDS:
        group = [r for r in rows if r["kind"] == kind]
        votes = [alarms(r) for r in group]
        stats[kind] = dict(
            n=len(group),
            original=sum(bool(legacy.signals(r)["blind"]) for r in group),
            stable=sum(bool(v) for v in votes),
            strong=sum(critic_rank.strong(v) for v in votes),
            reference=sum(bool(legacy.signals(r)["forward"]) for r in group),
            unstable=sum(
                a != b for r in group for a, b in zip(r["baseline"], r["repeat"], strict=True)
            ),
            unavailable=sum(
                s in ("invalid", "error")
                for r in group
                for k in ("baseline", "repeat", "candidate")
                for s in r[k]
            ),
        )
    return stats


def render(doc, cases):
    stats = summary(doc["results"])
    table = ""
    cards = ""
    for kind, name in legacy.KINDS.items():
        s = stats[kind]
        cells = "".join(
            "<td>" + legacy.rate(s[k], s["n"]) + "</td>"
            for k in ("original", "stable", "strong", "reference")
        )
        table += f"<tr><th>{name}</th>{cells}</tr>"
        cards += f"<h2>{name}</h2><p>两次原版运行不同：{s['unstable']}/{4 * s['n']}；原版两次与候选一次中无效或执行错误：{s['unavailable']}/{12 * s['n']}。</p>"
        for r in doc["results"]:
            if r["kind"] != kind:
                continue
            hit = alarms(r)
            verdict = "强报警" if critic_rank.strong(hit) else "仅提示" if hit else "无信号"
            title = escape(cases[r["id"]]["question"].splitlines()[0])
            cards += f'<details class="case"><summary>{escape(r["id"])} · {verdict}<span>{title}</span></summary>'
            cards += '<div class="scroll"><table><tr><th>角色</th><th>原版</th><th>复测</th><th>补丁</th><th>参考（事后）</th></tr>'
            for i, role in enumerate(ROLES):
                cells = "".join(
                    f'<td class="{r[k][i]}">{legacy.LABELS[r[k][i]]}</td>'
                    for k in ("baseline", "repeat", "candidate", "reference")
                )
                cards += f"<tr><th>{role}{' *' if i in hit else ''}</th>{cells}</tr>"
            cards += "</table></div>"
            for role, p in zip(ROLES, r["probes"], strict=True):
                cards += (
                    f"<details><summary>{role}</summary><pre>{escape(p['source'])}</pre></details>"
                )
            cards += "</details>"
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline';base-uri 'none';form-action 'none'">
<title>RepoMind · Patch Critic 校准</title><style>{legacy.STYLE}</style></head><body><main>
<small>REPOMIND　/　v1.1.66　/　独立校准</small>
<h1>弱提示与换选门槛</h1>
<p>上版单项规则命中 18/20、误报 3/10。本次对同一批补丁重新生成测试，不继承旧脚本。
同口径单项规则与新门槛并列，避免只提高门槛掩盖召回损失。</p>
<section><div class="scroll"><table><tr><th>样本</th><th>单项（原规则）</th><th>双跑稳定 ≥1</th><th>强报警</th><th>事后参考差异</th></tr>{table}</table></div>
<p>原版连续两次绿、补丁断言失败或出现异常才记稳定信号（*）。强报警要求至少两个角色，且包含遗漏或交互。
实战还必须有另一候选保住全部稳定绿项，且不丢掉先前可信检查。此处只有一份待审补丁，强报警不等于实际换选或误杀。</p>
<p>最后一列另用参考补丁绿、待审补丁红来诊断，不进入线上裁判。20 个历史错例与 10 个通过上游测试的正例不是独立新样本；
正例仅表示通过指定评分，不代表绝无缺陷。无信号也不是正确性证明。</p></section>
{cards}<footer>记录指纹 <code>{legacy.fingerprint(doc)}</code></footer></main></body></html>"""


def publish(source, out):
    require(
        out.suffix.lower() == ".html"
        and not out.is_symlink()
        and out.resolve() != source.resolve(),
        "separate output",
    )
    folder = source.parent
    doc = read(source)
    scores = json.loads(
        legacy.report.base.blob(folder / "RepoMind-v1.1.64-Sol100.json", 32 << 20).decode("utf8"),
        object_pairs_hook=legacy.report.base.unique,
    )
    cases = validate(doc, scores, read(folder / "RepoMind-v1.1.64-Calibration.json"))
    data = render(doc, cases).encode()
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as d:
        path = Path(d) / out.name
        path.write_bytes(data)
        os.replace(path, out)
    return summary(doc["results"])


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    print(json.dumps(publish(args.source, args.out), sort_keys=True))
