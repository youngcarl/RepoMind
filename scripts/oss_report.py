"""Offline paired result report; never run a model, source repository or patch."""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
import tempfile
import zipfile
from hashlib import sha256
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "api"), str(ROOT)]
from repomind import benchmark_profile as matrix  # noqa: E402
from repomind.benchmark_score import score  # noqa: E402
from repomind.handoff_check import verify  # noqa: E402

from scripts.oss_sandbox import CASES, NATIVE, SUITE  # noqa: E402

TITLES = [
    "首尾分隔符",
    "ISO 8601 负时长",
    "长单词连字符换行",
    "非法月份校验",
    "Decimal 容差显示",
    "乱序字典差异",
]


def require(flag, reason):
    if not flag:
        raise ValueError(reason)


def read(path):
    return json.loads(path.read_text("utf8"))


def write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
    os.replace(f.name, path)


def check_runs(batches):
    # One model is displayed for the whole report. Reused task IDs, including
    # failed tasks or tasks copied to a different case, are not independent runs.
    model = batches[0]["results"][0].get("model")
    require(isinstance(model, str) and model.strip(), "missing model")
    tasks = set()
    for batch in batches:
        for first, row in zip(batches[0]["results"], batch["results"], strict=True):
            task = row.get("task")
            require(isinstance(task, str) and task.strip() and task not in tasks, "invalid task")
            tasks.add(task)
            require(row.get("model") == model and row["base"] == first["base"], "mismatched pair")


def check_pass(row, retry):
    native = NATIVE[row["id"]]
    docker = row["docker"]
    require(
        docker["independent"] is True
        and type(docker.get("native")) is int
        and docker["native"] == native
        and row["git_apply"] is True
        and row["browser"]["ok"] is True
        and row["derived"] is True
        and row.get("policy") in ("pass", "review"),
        "missing gate",
    )
    # The original run predates the in-worker candidate check.
    if retry or "candidate_checks" in row:
        trials = row.get("candidate_checks")
        require(isinstance(trials, list) and trials, "missing candidate checks")
        last = trials[-1]
        require(
            isinstance(last, dict)
            and last.get("state") == "passed"
            and last.get("patch") == row["patch"]
            and type(last.get("native")) is int
            and last["native"] == native,
            "candidate mismatch",
        )


def recoverable(trial):
    require(
        trial["delivery_rate"] is not None and len(trial["results"]) == len(CASES), "missing trial"
    )
    return {
        row["id"]: row["task"]
        for row in trial["results"]
        if not row["ok"]
        and row["model"] == "gpt-5.4"
        and row.get("diagnosis") == "provider_truncated"
        and row["stages"] == ["planning", "edit"]
        and row["usage"]["calls"] == row["usage"]["reported_calls"] == 2
    }


def audit(folder, retry, archive, *, pending=None, iteration=0, trial=0, recovery=None):
    batch = read(folder / "report.json")
    rows = batch["results"]
    expected = [c["id"] for c in CASES]
    followup = pending is not None
    if recovery is not None:
        require(retry and recovery and not trial and not followup, "empty recovery")
        pending = list(recovery)
        require(
            all(
                r.get("recovery_of") == recovery.get(r["id"])
                and r.get("profile") == matrix.PROFILE
                and r["model"] == "gpt-5.4"
                and r["task"] != r["recovery_of"]
                for r in rows
            ),
            "wrong recovery parent",
        )
    else:
        require(not any("recovery_of" in r for r in rows), "recovery is not an independent run")
    if trial:
        require(retry and not followup and 1 <= trial <= 3, "invalid trial")
        require(
            len(rows) == len(CASES)
            and all(
                row.get("profile") == matrix.PROFILE
                and row.get("model") in matrix.MODELS
                and row.get("prompt_sha256") == matrix.profile_digest(case["question"])
                for row, case in zip(rows, CASES, strict=True)
            ),
            "trial prompt or model mismatch",
        )
    elif recovery is None:
        require(not any("profile" in row for row in rows), "trial is not a historical batch")
    if followup:
        require(retry and pending and iteration in (1, 2), "unexpected followup")
        require(
            all(row.get("strategy") == ("contract", "invariants")[iteration - 1] for row in rows),
            "wrong strategy",
        )
    else:
        require(not any("strategy" in r for r in rows), "followup is not a paired batch")
    scheduled = [c for c in CASES if pending is None or c["id"] in pending]
    require(
        batch.get("model_evaluation") is True
        and batch.get("mode") == "openai"
        and len(rows) == len(scheduled)
        and [r["id"] for r in rows] == [c["id"] for c in scheduled],
        "Need a complete official batch",
    )
    require(bool(batch.get("retry")) == retry, "Keep first attempt and second run distinct")
    name = "repeat" if retry else "first"
    if trial:
        name = f"trial-{trial}"
    if followup:
        name = f"followup-{iteration}"
    if recovery is not None:
        name = "recovery"
    for row, c in zip(rows, scheduled, strict=True):
        base = folder / c["id"]
        if recovery is not None:
            require(
                row.get("prompt_sha256") == matrix.profile_digest(c["question"]),
                "recovery prompt mismatch",
            )
        require(read(base / "report.json") == row, "row differs from group report")
        require(
            row["baseline"]["rejected"]
            and row["revision"] == c["revision"]
            and row["issue"] == c["issue"]
            and row["project"] == c["project"],
            "wrong baseline",
        )
        path = base / "candidate.patch"
        if path.exists():
            patch = path.read_bytes()
            if "patch" in row:
                require(sha256(patch).hexdigest() == row["patch"], "wrong patch")
            archive.writestr(name + "/" + c["id"] + "/candidate.patch", patch)
        if row["ok"]:
            require(path.is_file(), "missing patch")
            check_pass(row, retry)
            z = (base / "review.zip").read_bytes()
            anchors = {k: row[k] for k in ("archive", "task", "context", "patch", "result", "base")}
            require(verify(z, expected=anchors)["ok"], "offline mismatch")
            with zipfile.ZipFile(io.BytesIO(z)) as handoff:
                require(handoff.read("change.patch") == patch, "download changed")
                info = json.loads(handoff.read("verification.json"))
                require(
                    info["mode"] == "remote"
                    and info["context"]["provider"] == "openai"
                    and info["model"] == row["model"]
                    and info["usage"] == row["usage"],
                    "handoff run mismatch",
                )
            archive.writestr(name + "/" + c["id"] + "/review.zip", z)
        archive.write(base / "report.json", name + "/" + c["id"] + "/report.json")
    stats = score(rows, expected, remote=True, retry=retry)
    unmeasured = [
        r for r in rows if score([r], expected, remote=True, retry=True)["delivery_rate"] is None
    ]
    if unmeasured:
        # Show a connection outage as missing data, never as a zero or a smaller denominator.
        require(
            trial
            and stats["delivery_rate"] is None
            and stats["behavior_rate"] is None
            and all(
                r.get("diagnosis") == "provider_timeout"
                and r.get("stage") == "failed"
                and r.get("failure") == "not_reviewable"
                and r.get("ok") is False
                and not r.get("behavior_passed")
                and not r.get("http")
                and type(r["usage"]["calls"]) is int
                and type(r["usage"]["reported_calls"]) is int
                and 1 <= r["usage"]["calls"] <= 3
                and r["usage"]["reported_calls"] == r["usage"]["calls"] - 1
                and r.get("stages") == ["planning", "edit", "repair"][: r["usage"]["calls"]]
                for r in unmeasured
            ),
            "Do not publish unavailable rates",
        )
    else:
        require(
            stats["delivery_rate"] is not None and stats["behavior_rate"] is not None,
            "Do not publish unavailable rates",
        )
    if trial or recovery is not None:
        require(
            type(batch.get("planned")) is int
            and batch["planned"] == batch.get("attempted") == len(scheduled)
            and batch.get("delivered") == sum(r["ok"] for r in rows)
            and batch.get("billing_reported_calls")
            == sum(r["usage"]["reported_calls"] for r in rows)
            and all(batch.get(k) == stats[k] for k in ("delivery_rate", "behavior_rate")),
            "trial totals mismatch",
        )
    archive.write(folder / "report.json", name + "/report.json")
    return dict(
        label=name,
        **stats,
        unmeasured=[r["id"] for r in unmeasured],
        attempted=len(rows),
        delivered=sum(r["ok"] for r in rows),
        solved=sum(bool(r.get("behavior_passed")) for r in rows),
        retrieval=sum(bool(r["hit_at_1"]) for r in rows),
        repairs=sum("repair" in r["stages"] for r in rows),
        usage={
            k: sum(r["usage"][k] for r in rows)
            for k in ("calls", "reported_calls", "input_tokens", "output_tokens")
        },
        native_executions=sum(
            r.get("docker", {}).get("native", 0) for r in rows if r.get("behavior_passed")
        ),
        elapsed_seconds=round(sum(r["elapsed"] for r in rows), 2),
        results=rows,
    )


def outcome(r):
    if r["ok"]:
        return "修正后通过" if "repair" in r["stages"] else "通过"
    reason = r.get("diagnosis") or r.get("failure")
    checks = r.get("candidate_checks") or []
    if checks:
        state = checks[-1].get("state")
        if reason == "test_failed" and state in ("independent", "upstream", "scope"):
            reason = state
        if reason == "edit_invalid":
            return "修正补丁无效"
    return {
        "independent": "独立测试未通过",
        "test_failed": "容器测试未通过",
        "upstream": "上游回归未通过",
        "edit_invalid": "补丁无效",
        "scope": "超出改动范围",
        "provider_protocol": "响应格式不合格",
        "provider_timeout": "连接异常 · 缺测",
        "provider_truncated": "输出截断",
        "edit_scope": "文件选择越界",
        "python_syntax": "语法错误",
        "checks_failed": "校验未通过",
    }.get(reason, reason or "未交付")


def check_followups(batches, extra):
    seen = {r["task"] for b in batches for r in b["results"]}
    bases = {r["id"]: r["base"] for r in batches[-1]["results"]}
    for b in extra:
        models = set()
        for row in b["results"]:
            task = row["task"]
            models.add(row["model"])
            require(isinstance(task, str) and task.strip() and task not in seen, "invalid task")
            seen.add(task)
            require(row["base"] == bases[row["id"]], "different followup base")
        require(
            len(models) == 1 and all(isinstance(m, str) and m.strip() for m in models),
            "mixed or missing followup model",
        )


def audit_external(folder, repeat, archive):
    """Package delivered independent repairs without producing any automatic score."""
    batch = read(folder / "report.json")
    pending = [r for r in repeat["results"] if not r.get("behavior_passed")]
    rows = batch["results"]
    require(
        pending
        and batch.get("mode") == "external"
        and batch.get("model_evaluation") is False
        and batch.get("billing_reported_calls") == 0
        and all(batch[k] is None for k in ("behavior_rate", "delivery_rate", "first_round_rate"))
        and [r["id"] for r in rows] == [r["id"] for r in pending],
        "external coverage mismatch",
    )
    seen = {r["task"] for r in repeat["results"]}
    for row, failed in zip(rows, pending, strict=True):
        item = row["id"]
        base = folder / item
        require(
            row == read(base / "report.json")
            and row["mode"] == "external"
            and all(
                row[k] == failed[k] for k in ("base", "project", "revision", "issue", "baseline")
            )
            and row["task"] not in seen
            and row["stage"] == "verified"
            and row["ok"] is True
            and row["behavior_passed"] is True
            and row["derived"] is True
            and row["git_apply"] is True
            and row["policy"] in ("pass", "review")
            and row["docker"]["independent"] is True
            and type(row["docker"]["native"]) is int
            and row["docker"]["native"] == NATIVE[item],
            "invalid external delivery",
        )
        seen.add(row["task"])
        patch = (base / "candidate.patch").read_bytes()
        z = (base / "review.zip").read_bytes()
        anchors = {k: row[k] for k in ("archive", "task", "patch", "result", "base")}
        require(
            sha256(z).hexdigest() == row["archive"]
            and sha256(patch).hexdigest() == row["patch"]
            and verify(z, expected=anchors)["ok"],
            "external handoff mismatch",
        )
        with zipfile.ZipFile(io.BytesIO(z)) as handoff:
            info = json.loads(handoff.read("verification.json"))
            require(
                handoff.read("change.patch") == patch
                and info["mode"] == "external"
                and info["usage"]["calls"] == info["usage"]["reported_calls"] == 0
                and info["intake"]["raw_sha256"] == row["patch"],
                "external patch mismatch",
            )
        archive.writestr("external/patches/" + item + ".patch", patch)
        archive.writestr("external/" + item + "/review.zip", z)
        archive.write(base / "report.json", "external/" + item + "/report.json")
    archive.write(folder / "report.json", "external/report.json")
    return rows


def trial_panel(trials):
    """Keep new full batches separate from historical runs and selective retries."""
    if not trials:
        return ""
    cards, columns, rows = [], [], []
    for ix, run in enumerate(trials, start=1):
        model = escape(run["results"][0]["model"])
        usage = run["usage"]
        label = f"T{ix:02d} · {model}"
        columns.append(f"<th>{label}</th>")
        complete = run["delivery_rate"] is not None
        scoreline = f"{run['delivery_rate']:.1%}" if complete else "缺测"
        counts = (
            f"{run['delivered']} / 6 题交付"
            if complete
            else f"{run['delivered']} 题交付 · {len(run['unmeasured'])} 题缺测，不计成功率"
        )
        cards.append(
            f'<article class="experiment"><span>{label}</span><strong>{scoreline}</strong>'
            f"<p>{counts}</p><hr><p>{usage['reported_calls']} 次用量回执 / {usage['calls']} 次请求"
            f"<br>输入 {usage['input_tokens']:,} · 输出 {usage['output_tokens']:,} tokens</p></article>"
        )
    for ix, title in enumerate(TITLES):
        cells = []
        for trial_ix, run in enumerate(trials, start=1):
            r = run["results"][ix]
            label = f"T{trial_ix:02d} · {escape(r['model'], quote=True)}"
            cells.append(
                f'<td data-label="{label}" class="{"ok" if r["ok"] else "fail"}">'
                f"{escape(outcome(r))}</td>"
            )
        rows.append(
            f"<tr><td><b>{title}</b><br><code>{CASES[ix]['project']}</code></td>"
            + "".join(cells)
            + "</tr>"
        )
    return (
        "<h2>新版全量实测 · 行为矩阵</h2>"
        "<p>每批从原始版本重新解答全部六题。相同问题和提示，不复用历史补丁。"
        "不同模型使用各自的推理配置；只比较完整批次，不跨批拼分。</p>"
        '<section class="trials">' + "".join(cards) + "</section>"
        '<div class="table experiments"><table><thead><tr><th>任务</th>'
        + "".join(columns)
        + "</tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table></div>"
    )


def recovery_panel(recovered):
    if not recovered:
        return ""
    record = recovered[0]
    titles = {c["id"]: title for c, title in zip(CASES, TITLES, strict=True)}
    items = "".join(
        f"<li>{titles[row['id']]}：{escape(outcome(row))} · "
        f"{row['usage']['reported_calls']} 次用量回执</li>"
        for row in record["results"]
    )
    return (
        "<aside><b>编辑截断专项复测 · 单独计分</b>"
        f"<p>只复测最后一批因编辑截断未通过的题目。交付 {record['delivered']} / "
        f"{record['attempted']}，不回填完整批次。</p><ul>{items}</ul></aside>"
    )


def render(batches, extra=(), external=(), trials=(), recovered=()):
    model = batches[0]["results"][0]["model"]
    cards = table = details = comparison = ""
    for x in batches:
        kind = "首轮" if x["label"] == "first" else "全量复测"
        u = x["usage"]
        cards += f"""<article><span>{kind} · 完整交付</span><strong>{x["delivery_rate"]:.1%}</strong>
        <div class="bar"><i style="width:{100 * x["delivery_rate"]:.2f}%"></i></div><p>交付 {x["delivered"]}/6　行为通过 {x["solved"]}/6　检索首位 {x["retrieval"]}/6</p></article>"""
        details += f"<p>{kind}　{u['reported_calls']} 次调用，输入 {u['input_tokens']:,} / 输出 {u['output_tokens']:,} tokens。{x['repairs']} 题触发修正，合计用时 {x['elapsed_seconds']:.1f} 秒。</p>"
    if len(batches) > 1:
        gains = [
            b["id"]
            for a, b in zip(batches[0]["results"], batches[1]["results"])
            if b["ok"] and not a["ok"]
        ]
        losses = [
            b["id"]
            for a, b in zip(batches[0]["results"], batches[1]["results"])
            if a["ok"] and not b["ok"]
        ]
        delta = (batches[1]["delivery_rate"] - batches[0]["delivery_rate"]) * 100
        previous, current = [x["usage"] for x in batches]
        tokens = sum(current[k] - previous[k] for k in ("input_tokens", "output_tokens"))
        calls = current["reported_calls"] - previous["reported_calls"]
        change = f"{delta:+.1f}" if delta else "0"
        comparison = (
            f"<aside><b>成功率变化 {change} 个百分点</b>　新增通过 {len(gains)} 题，退步 {len(losses)} 题。"
            f"<br>相对首轮：API 请求 {calls:+d} 次，输入与输出合计 {tokens:+,} tokens。"
            "两轮独立计分，不挑选每题的最佳结果。</aside>"
        )
    additional = ""
    if extra:
        additional = "<h2>追加验证 · 只重跑未通过题</h2><p>分母为前一批未通过题数，可能更换模型。不计入两轮完整成绩。</p>"
        titles = {c["id"]: t for c, t in zip(CASES, TITLES, strict=True)}
        for index, x in enumerate(extra, start=1):
            u = x["usage"]
            m = escape(x["results"][0]["model"])
            additional += (
                f"<article><span>追加 {index} · {m}</span>"
                f"<strong>{x['delivered']} / {x['attempted']}</strong>"
                f"<p>{u['reported_calls']} 次调用，输入 {u['input_tokens']:,} / "
                f"输出 {u['output_tokens']:,} tokens。</p><ul>"
            )
            for r in x["results"]:
                additional += f"<li>{titles[r['id']]}：{escape(outcome(r))}</li>"
            additional += "</ul></article>"
    if external:
        executed = sum(r["docker"]["native"] for r in external)
        titles = {c["id"]: t for c, t in zip(CASES, TITLES, strict=True)}
        additional += (
            "<h2>独立工程修复 · 不计入自动成绩</h2><article>"
            f"<b>{len(external)} 份补丁完成交付　·　相关上游测试通过 {executed} 项</b>"
            "<p>从原始版本导入另写的补丁，走外部送审流程。未调用模型。"
            "以下各题均已复现原始问题，导入后通过独立断言、相关上游测试、"
            "独立账号 API 评审、交付包验证与快照派生。</p><ul>"
        )
        for r in external:
            additional += (
                f"<li>{titles[r['id']]}：{r['docker']['native']} 项上游测试通过"
                f" · <code>external/patches/{r['id']}.patch</code></li>"
            )
        additional += "</ul></article>"
    for i, c in enumerate(CASES):
        rows = [x["results"][i] for x in batches]
        labels = "".join(
            f"""<td class="{"ok" if r["ok"] else "fail"}">{escape(outcome(r))}</td>""" for r in rows
        )
        table += f"""<tr><td><b>{c["project"].split("/")[1]}</b><br><code>{c["revision"][:9]}</code></td>
        <td><a href="{escape(c["issue"], quote=True)}">{TITLES[i]}</a><br><code>{c["target"]}</code></td>{labels}</tr>"""
    header = "<th>全量复测</th>" if len(batches) > 1 else ""
    return f"""<!doctype html><html lang=zh-CN><meta charset=utf-8>
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>RepoMind · 真实开源任务评测</title>
<style>
*{{box-sizing:border-box}} body{{margin:0;background:#f5f7fa;color:#13253c;font:15px/1.65 system-ui,'Microsoft YaHei',sans-serif}}
main{{margin:0 auto;max-width:1120px;padding:46px 22px}} h1{{font-size:clamp(26px,4vw,38px);letter-spacing:-.04em;line-height:1.18;margin:15px 0}} h2{{font-size:19px;margin-top:30px}}
small{{font-weight:700;letter-spacing:.11em;color:#106953}} p{{color:#495e73;margin:6px 0}}
section{{display:grid;gap:14px;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));margin:28px 0}}
article,.table{{background:white;border:1px solid #d9e1e7;border-radius:16px;overflow:auto}}article{{padding:22px 24px}}
strong{{display:block;font-size:44px;line-height:1.45;letter-spacing:-.03em}}.bar{{height:6px;border-radius:4px;background:#e1e9ef;margin:2px 0 14px}}
i{{display:block;background:#167e68;height:100%;border-radius:4px}}span{{font-weight:600;color:#405974}}table{{width:100%;text-align:left;border-collapse:collapse;white-space:nowrap}}
td,th{{padding:13px 19px;border-bottom:1px solid #ecf0f3}}th{{font-size:13px;background:#edf2f6}}tr:last-child td{{border:none}}
a{{color:#104f87;text-decoration:none;font-weight:600}}a:hover{{text-decoration:underline}}code{{font-size:12px;color:#65778a}}.ok{{color:#08715b}}.fail{{color:#974f20}}
aside{{background:#e8f1ee;padding:16px 20px;border-radius:12px;margin:28px 0}}@media print{{main{{padding:0}}article{{break-inside:avoid}}}}
code{{overflow-wrap:anywhere}} article+article{{margin-top:12px}}section article+article{{margin-top:0}}ul{{padding-left:20px;margin-bottom:0}}
hr{{height:1px;background:#dee6ee;border:0;margin:14px 0}}
article.experiment{{background:#112840;border-color:#304763;min-width:0}}.experiment strong{{color:white}}
.experiment span{{color:#88e2c2}} .experiment p{{color:#e0ebf5;font-size:14px}} .experiment hr{{background:#375169}}
@media(max-width:960px){{
main{{padding:26px 16px}}section{{grid-template-columns:1fr 1fr;gap:8px;margin:18px 0}}article{{padding:14px}}
section span,section p{{font-size:12px}}strong{{font-size:30px}}aside{{margin:16px 0;padding:14px}}
table,tbody,td{{display:block;white-space:normal}}thead{{position:absolute;clip-path:inset(100%);width:1px;height:1px;overflow:hidden}}
tr{{display:grid;grid-template-columns:1fr 1fr;gap:4px 10px;padding:12px 14px;border-bottom:1px solid #d9e1e7}}
td{{border:0;padding:0;min-width:0}}td:nth-child(-n+2){{grid-column:1/-1}}td br{{display:none}}td code{{margin-left:10px;font-size:11px}}
td:nth-child(n+3){{font-size:13px}}td:nth-child(n+3)::before{{display:block;color:#566d81;font-size:11px;margin-top:4px}}
td:nth-child(3)::before{{content:"首轮"}}td:nth-child(4)::before{{content:"全量复测"}}
section.trials{{grid-template-columns:1fr}} .trials article{{padding:18px}}
.experiments td[data-label]{{grid-column:1/-1;display:flex;align-items:center;justify-content:space-between;gap:10px;font-size:13px}}
.experiments td[data-label]::before{{content:attr(data-label);color:#526981;font-size:12px}}
}}
</style><main><small>REPOMIND　/　OPENAI API　/　06 CASES</small><h1>真实开源问题：从需求到补丁交付</h1>
<p>OpenAI 官方 API　·　固定历史版本　·　3 个项目，6 项任务</p>
{trial_panel(trials)}{recovery_panel(recovered)}{"<h2>历史对照 · 初始两轮</h2>" if trials else ""}<p>历史模型：{escape(model)}</p>
<section>{cards}</section>{comparison}<h2>逐题结果</h2><div class=table><table><thead><tr><th>项目 / 基线</th><th>上游问题 / 文件</th><th>首轮</th>{header}</tr></thead><tbody>{table}</tbody></table></div>
<h2>运行记录</h2>{details}{additional}
<aside><b>判分口径</b><br>原版须先复现问题。模型补丁需通过 Git 应用、完整基线上的独立容器断言与相关上游测试。完整交付还要求 Chrome 独立身份自动审核、下载、离线核验和派生快照均成功。自动审批不是人工验收。每轮每题最多 3 次请求，含至多一次修正。</aside>
<p>检索从公开源码自动筛选候选片段，未向模型提供参考补丁或独立测试代码；内置样例检查跳过不计为通过。未跑三个上游项目的所有测试。题目为人工选取的历史问题，可能已出现在训练数据中。结果只适用于这 6 题，不能推算通用修复率。</p></main></html>"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first", type=Path)
    parser.add_argument("--repeat", type=Path, action="append", default=[])
    parser.add_argument("--trial", type=Path, action="append", default=[])
    parser.add_argument(
        "--recovery", type=Path, help="Separate edit-truncation rerun of the last trial."
    )
    parser.add_argument("--followup", action="append", type=Path, default=[])
    parser.add_argument(
        "--external", type=Path, help="Validated engineering delivery, excluded from scores."
    )
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    require(len(args.repeat) <= 1, "use --trial for additional full runs")
    args.repeat = args.repeat[0] if args.repeat else None
    require(not args.trial or (args.repeat and len(args.trial) <= 3), "invalid trial series")
    args.out.parent.mkdir(exist_ok=True, parents=True)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as evidence:
        batches = [audit(args.first, False, evidence)]
        if args.repeat:
            require(args.first.resolve() != args.repeat.resolve(), "duplicate run")
            batches.append(audit(args.repeat, True, evidence))
        check_runs(batches)
        extra = []
        require(not args.followup or (args.repeat and len(args.followup) <= 2), "invalid followups")
        last = batches[-1]
        for ix, folder in enumerate(args.followup, start=1):
            pending = [r["id"] for r in last["results"] if not r.get("behavior_passed")]
            last = audit(folder, True, evidence, pending=pending, iteration=ix)
            extra.append(last)
        trials = [
            audit(folder, True, evidence, trial=ix) for ix, folder in enumerate(args.trial, start=1)
        ]
        recovered = []
        if args.recovery:
            require(trials, "recovery requires a trial")
            parents = recoverable(trials[-1])
            recovered.append(audit(args.recovery, True, evidence, recovery=parents))
        check_followups(batches, extra + trials + recovered)
        require(not args.external or args.repeat, "external evidence requires a paired run")
        external = audit_external(args.external, batches[1], evidence) if args.external else []
        page = render(batches, extra, external, trials, recovered).encode()
        summary = (
            json.dumps(batches + extra + trials + recovered, indent=2, ensure_ascii=False) + "\n"
        ).encode()
        evidence.writestr("index.html", page)
        evidence.writestr("scores.json", summary)
        for f in (SUITE / "controls").glob("*LICENSE.txt"):
            evidence.write(f, "licenses/" + f.name)
    for ext, data in ((".zip", buffer.getvalue()), (".html", page), (".json", summary)):
        write(Path(str(args.out) + ext), data)
    for row in batches + extra + trials + recovered:
        print(
            row["label"],
            row["solved"],
            row["delivered"],
            row["delivery_rate"],
            row["usage"]["calls"],
            "receipts",
            row["usage"]["reported_calls"],
        )


if __name__ == "__main__":
    main()
