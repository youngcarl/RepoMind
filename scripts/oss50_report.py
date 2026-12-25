"""Audit and publish a 50-task run using saved records only; no model or repository execution."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import tempfile
import zipfile
from collections import Counter
from hashlib import sha256
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))
from repomind import benchmark_score, indexer  # noqa: E402
from repomind.handoff_archive import MAX_ARCHIVE_BYTES, read_archive  # noqa: E402
from repomind.handoff_check import verify  # noqa: E402

MODEL = "gpt-6.2-sol"
ANCHORS = ("archive", "task", "base", "patch", "context", "result")
METRICS = ("calls", "reported_calls", "input_tokens", "output_tokens")
IDENTITY = ("id", "project", "revision", "issue", "fixture_sha256")
CASE = (*IDENTITY, "question", "target", "sha256", "fail", "keep", "verified")
OPTIONAL = ("group", "control_sha", "test_patch_sha")
PUBLIC = (
    *IDENTITY,
    *ANCHORS,
    "mode",
    "model",
    "ok",
    "stage",
    "profile",
    "edit_reason",
    "behavior_passed",
    "elapsed",
    "hit_at_1",
    "retrieval_top3",
    "stages",
    "failure",
    "diagnosis",
    "http",
    "derived",
    "verified",
    "worker_checks",
    "policy",
    "git_apply",
    "usage",
    "idempotency",
    "source_spans",
    "inventory_size",
)
STATUS = {"delivered": "已交付", "failed": "未通过", "unavailable": "测量异常"}
REASONS = {
    "independent": "问题未修复",
    "upstream": "回归测试未通过",
    "scope": "改动越界",
    "gate": "策略未通过",
    "git_apply": "补丁无法应用",
    "static": "静态检查未通过",
    "test_failed": "容器测试未通过",
    "edit_invalid": "补丁无效",
    "edit_scope": "编辑越界",
    "edit_budget": "编辑超限",
    "plan_scope": "计划越界",
    "python_syntax": "语法错误",
    "sensitive_edit": "敏感改动",
    "risk_scan": "风险检查未通过",
    "checks_failed": "校验未通过",
    "provider_protocol": "响应格式错误",
    "provider_refused": "模型拒答",
    "provider_tool": "工具调用错误",
    "provider_truncated": "输出截断",
    "provider_timeout": "请求超时",
}


def require(condition, msg):
    if not condition:
        raise ValueError(msg)


def select(obj, keys):
    return {k: obj[k] for k in keys if k in obj}


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate JSON field")
    return obj


def blob(path, limit):
    require(
        path.is_file() and not path.is_symlink() and path.stat().st_size <= limit,
        f"missing or invalid {path.name}",
    )
    return path.read_bytes()


def read(path):
    data = json.loads(blob(path, 2 << 20).decode("utf8"), object_pairs_hook=unique)
    require(isinstance(data, dict), "expected JSON object")
    return data


def encode(obj):
    text = json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    # A Python token containing a triple-quoted word starts with a JSON-escaped
    # quote. Check the original string too; the escape itself isn't a password.
    triple = '\\"' * 3
    if triple in text and indexer.is_sensitive(text):

        def check_literals(value):
            if isinstance(value, str):
                require(not indexer.is_sensitive(value), "sensitive evidence")
            elif isinstance(value, dict):
                for k, v in value.items():
                    check_literals(k)
                    check_literals(v)
            elif isinstance(value, (list, tuple)):
                for v in value:
                    check_literals(v)

        check_literals(obj)
        # Only a short, single-word triple-quoted token fixture. Keep every
        # other alert unchanged and require a byte-for-byte string round trip.
        fixture = re.compile(
            r"(?:(?<=\btoken = )|(?<=\\ntoken = ))'"
            + re.escape(triple)
            + r"[a-zA-Z]{1,10}"
            + re.escape(triple)
            + r"'"
        )
        safe = fixture.sub(lambda m: m.group().replace("'", "\\u0027"), text)
        require(json.loads(safe) == json.loads(text), "serialization mismatch")
        text = safe
    require(not indexer.is_sensitive(text), "sensitive evidence")
    return text.encode()


def add(z, name, data):
    # Fixed ZIP metadata permits byte-for-byte comparisons of repeated exports.
    z.writestr(zipfile.ZipInfo(name), data, compress_type=zipfile.ZIP_DEFLATED)


def check_case(c):
    require(set(CASE) <= c.keys(), "incomplete manifest")
    project, key = c["project"], c["id"]
    require(
        re.fullmatch(r"[\w-]+/[\w-][\w.-]*", project, re.ASCII)
        and re.fullmatch(re.escape(project.replace("/", "__")) + r"-[0-9]+", key, re.I)
        and c["issue"] == f"https://github.com/{project}/pull/{key.rsplit('-', 1)[1]}",
        "invalid case id or GitHub link",
    )
    require(
        re.fullmatch(r"[0-9a-f]{40}", c["revision"])
        and all(re.fullmatch(r"[0-9a-f]{64}", c[k]) for k in ("sha256", "fixture_sha256"))
        and type(c["verified"]) is bool
        and indexer.is_safe_path(c["target"])
        and c["target"].endswith(".py")
        and isinstance(c["question"], str)
        and 5 <= len(c["question"].strip()) <= 1300,
        "invalid case metadata",
    )
    require(all(isinstance(c[k], list) and c[k] for k in ("fail", "keep")), "empty test set")
    nodes = c["fail"] + c["keep"]
    require(
        all(isinstance(n, str) and "::" in n for n in nodes) and len(set(nodes)) == len(nodes),
        "invalid test set",
    )


def usage(obj):
    if obj is None:
        return dict.fromkeys(METRICS, 0)
    require(
        isinstance(obj, dict)
        and obj.keys() == set(METRICS)
        and all(type(n) is int and n >= 0 for n in obj.values())
        and obj["reported_calls"] <= obj["calls"],
        "invalid usage",
    )
    return obj


def public_row(raw):
    # Never zip an entire run directory or serialize arbitrary exception detail.
    r = select(raw, PUBLIC)
    for name, keys in {
        "slice": ("entries", "python_files", "matched", "selected", "masked_files", "bytes"),
        "locator": ("usage", "paths", "focus", "count", "lexical_fallback", "unsolved_path"),
        "baseline": ("rejected", "outcomes"),
        "docker": ("independent", "native", "outcomes"),
        "browser": ("ok", "approval", "hunks", "windows"),
    }.items():
        if raw.get(name) is not None:
            r[name] = select(raw[name], keys)
    if "reserved" in raw:
        r["reserved"] = [
            select(w, ("path", "characters", "truncated", "intervals")) for w in raw["reserved"]
        ]
    if "candidate_checks" in raw:
        r["candidate_checks"] = [
            select(t, ("patch", "state", "native")) for t in raw["candidate_checks"]
        ]
    return r


def check_behavior(r, c):
    passed = dict.fromkeys(c["fail"] + c["keep"], "passed")
    n = len(passed)
    docker = r.get("docker", {})
    require(
        r.get("git_apply") is True
        and r.get("policy") in ("pass", "review")
        and docker.get("independent") is True
        and type(docker.get("native")) is int
        and docker["native"] == n
        and docker.get("outcomes") == passed,
        "incomplete checkout tests",
    )
    trials = r.get("candidate_checks", [])
    require(
        trials
        and trials[-1].get("state") == "passed"
        and trials[-1].get("patch") == r.get("patch")
        and type(trials[-1].get("native")) is int
        and trials[-1]["native"] == n,
        "candidate mismatch",
    )


def handoff(r, folder, patch):
    require(
        r.get("browser", {}).get("ok") is True
        and r.get("derived") is True
        and all(r.get(k) for k in ANCHORS),
        "missing delivery gate",
    )
    data = blob(folder / "review.zip", MAX_ARCHIVE_BYTES)
    verdict = verify(data, expected=select(r, ANCHORS))
    require(verdict["ok"] and verdict["expectations"] == sorted(ANCHORS), "anchor mismatch")
    files = read_archive(data)
    info = json.loads(files["verification.json"])
    require(
        files["change.patch"].encode() == patch
        and info["mode"] == "remote"
        and info["context"]["provider"] == "openai"
        and info["model"] == r["model"]
        and r["usage"] == info["usage"],
        "handoff mismatch",
    )
    require(not any(indexer.is_sensitive(t) for t in files.values()), "sensitive handoff")
    return data


def classify(r, status):
    if status == "delivered":
        return "修正后交付" if "repair" in r["stages"] else "已交付"
    why = r.get("diagnosis") or r.get("failure") or ""
    trials = r.get("candidate_checks")
    if why == "test_failed" and trials:
        why = trials[-1].get("state", why)
    if status == "failed":
        return REASONS.get(why, "未通过")
    if r.get("behavior_passed"):
        return "交付环节异常"
    if (
        r.get("stage") == "locating"
        or r.get("http")
        or why.startswith(("provider_", "locator", "HTTP"))
    ):
        return "获取失败"
    return "测量异常"


def audit_one(z, folder, label, c, seen):
    key = c["id"]
    root = folder / key
    require(root.resolve().parent == folder.resolve() and not root.is_symlink(), "case directory")
    prefix = f"{label}/{key}/"
    r = public_row(read(root / "report.json"))
    require(
        all(c[k] == r.get(k) for k in IDENTITY)
        and r.get("model") == MODEL
        and r.get("mode") == "openai"
        and type(r.get("ok")) is bool
        and type(r.get("behavior_passed", False)) is bool,
        "mismatched report",
    )
    task = r.get("task")
    if task is not None:
        require(
            isinstance(task, str) and task.strip() and task not in seen, "invalid or reused task"
        )
        seen.add(task)
    require(
        type(r.get("elapsed")) in (int, float)
        and math.isfinite(r["elapsed"])
        and r["elapsed"] >= 0,
        "invalid elapsed",
    )
    locator = r.get("locator", {})
    paths = locator.get("paths", [])
    require(
        isinstance(paths, list)
        and all(isinstance(p, str) for p in paths)
        and isinstance(locator.get("focus", ""), str)
        and type(r.get("hit_at_1", False)) is bool,
        "invalid retrieval",
    )
    lexical = r.get("retrieval_top3", [])
    if "retrieval_top3" in r:
        require(
            isinstance(lexical, list)
            and all(isinstance(p, str) for p in lexical)
            and r.get("hit_at_1") is bool(lexical and lexical[0] == c["target"]),
            "inconsistent retrieval",
        )
    work, search = usage(r.get("usage")), usage(locator.get("usage"))
    baseline = r.get("baseline")
    expected = {**dict.fromkeys(c["fail"], "failed"), **dict.fromkeys(c["keep"], "passed")}
    if baseline is not None:
        require(
            baseline.get("rejected") is True and baseline.get("outcomes") == expected,
            "invalid baseline",
        )
    if r.get("behavior_passed"):
        require(task and baseline and r.get("patch"), "missing baseline or patch")
        check_behavior(r, c)
    behavior, delivery = benchmark_score._outcome(r)
    measured = bool(
        task
        and baseline
        and search["calls"] == search["reported_calls"] > 0
        and delivery is not None
        and not any(t.get("state") == "unavailable" for t in r.get("candidate_checks", []))
    )
    if r["ok"]:
        require(
            measured
            and behavior is True
            and delivery is True
            and paths
            and "focus" in locator
            and ("worker_checks" not in r or r["worker_checks"] == ["passed"] * 3 + ["skipped"])
            and ("verified" not in r or r["verified"] == sorted(ANCHORS)),
            "unproven success",
        )
    else:
        require(r.get("failure") or r.get("diagnosis"), "missing failure")
    status = "delivered" if r["ok"] else "failed" if measured else "unavailable"
    path = root / "candidate.patch"
    patch = None
    if path.exists() or r.get("patch") or r["ok"]:
        patch = blob(path, 256000)
        require(not indexer.is_sensitive(patch.decode()), "sensitive patch")
        if "patch" in r:
            require(sha256(patch).hexdigest() == r["patch"], "patch mismatch")
        add(z, prefix + "candidate.patch", patch)
    if r["ok"]:
        add(z, prefix + "review.zip", handoff(r, root, patch))
    add(z, prefix + "report.json", encode(r))
    return dict(
        **c,
        status=status,
        outcome=classify(r, status),
        ok=r["ok"],
        behavior_passed=bool(r.get("behavior_passed")),
        baseline_reproduced=bool(baseline),
        locator_top1=paths[0] if paths else None,
        retrieval_top1=lexical[0] if lexical else None,
        locator_fallback=locator.get("lexical_fallback") is True,
        hit_at_1=r.get("hit_at_1"),
        locator_hit=paths[0] == c["target"] if paths else None,
        elapsed=r["elapsed"],
        usage=work,
        locator_usage=search,
        repaired="repair" in r.get("stages", []),
        **select(r, (*ANCHORS, "stage", "failure", "diagnosis", "http", "profile", "edit_reason")),
    )


def totals(rows):
    n = len(rows)
    counts = Counter(r["status"] for r in rows)
    projects = {}
    for r in rows:
        bucket = projects.setdefault(
            r["project"], dict(planned=0, delivered=0, failed=0, unavailable=0)
        )
        bucket["planned"] += 1
        bucket[r["status"]] += 1
    calls = {
        part: {m: sum(r[part][m] for r in rows) for m in METRICS}
        for part in ("usage", "locator_usage")
    }
    no_path = [r for r in rows if r["target"] not in r["question"]]
    return dict(
        without_explicit_path=len(no_path),
        hits_without_explicit_path=sum(r["locator_hit"] is True for r in no_path),
        planned=n,
        delivered=counts["delivered"],
        failed=counts["failed"],
        unavailable=counts["unavailable"],
        delivery_rate=counts["delivered"] / n,
        lower_bound=counts["unavailable"] > 0,
        **calls,
        total_usage={m: sum(a[m] for a in calls.values()) for m in METRICS},
        verified=sum(r["verified"] for r in rows),
        behavior_passed=sum(r["behavior_passed"] for r in rows),
        reproduced=sum(r["baseline_reproduced"] for r in rows),
        repairs=sum(r["repaired"] for r in rows),
        retrieval_hits=sum(r["hit_at_1"] is True for r in rows),
        locator_hits=sum(r["locator_hit"] is True for r in rows),
        locator_fallbacks=sum(r["locator_fallback"] for r in rows),
        elapsed_seconds=round(sum(r["elapsed"] for r in rows), 2),
        outcomes=dict(Counter(r["outcome"] for r in rows)),
        projects=projects,
        **{k + "_count": sum(len(r[k]) for r in rows) for k in ("fail", "keep")},
    )


def audit(z, folder, label, seen, pending=None, parent=None, *, expected=50):
    content = blob(folder / "manifest.json", 2 << 20)
    doc = json.loads(content.decode("utf8"), object_pairs_hook=unique)
    require(
        doc.keys() <= {"label", "model", "cases", "parent_sha256"}
        and doc.get("parent_sha256", parent) == parent,
        "invalid manifest or parent digest",
    )
    require(
        doc.get("model") == MODEL
        and doc.get("label") == label
        and isinstance(doc.get("cases"), list),
        "wrong model or batch label",
    )
    cases = doc["cases"]
    require(
        (len(cases) == expected if pending is None else 1 <= len(cases) <= len(pending))
        and len({c["id"].casefold() for c in cases}) == len(cases),
        "wrong batch size or duplicate",
    )
    for c in cases:
        require(c.keys() <= set(CASE + OPTIONAL), "unexpected manifest field")
        check_case(c)
        if pending is not None:
            require(pending.get(c["id"]) == c, "retry must use unchanged failed cases only")
    encode(doc)
    add(z, label + "/manifest.json", content)
    rows = []
    for c in cases:
        try:
            rows.append(audit_one(z, folder, label, c, seen))
        except ValueError as exc:
            raise ValueError(f"{label}/{c['id']}: {exc}") from exc
    return dict(
        label=label,
        model=MODEL,
        manifest_sha256=sha256(content).hexdigest(),
        **totals(rows),
        results=rows,
    )


def combined_coverage(first, retry):
    """Union by case, not task or attempt. Neither round's result is overwritten."""
    original = {row["id"] for row in first["results"] if row["ok"]}
    successful = {row["id"] for row in retry["results"] if row["ok"]}
    union = original | successful
    unknown = {
        row["id"]
        for batch in (first, retry)
        for row in batch["results"]
        if row["status"] == "unavailable"
    } - union
    return dict(
        cumulative_ids=[r["id"] for r in first["results"] if r["id"] in union],
        cumulative_delivered=len(union),
        cumulative_rate=len(union) / first["planned"],
        cumulative_unavailable=len(unknown),
        new_deliveries=len(successful - original),
        cumulative_usage={m: first["total_usage"][m] + retry["total_usage"][m] for m in METRICS},
    )


STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f6f6f2;color:#182e2a;font:15px/1.6 system-ui,"Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1190px;margin:auto;padding:32px 32px 62px}
a{color:#125989;font-weight:600;text-decoration:none}a:hover{text-decoration:underline}
header,nav,.line,.meta,.search{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
header{border-bottom:1px solid #d4ded9;padding-bottom:16px}
.brand{font-size:20px;font-weight:850;letter-spacing:-.06em}
.mark{color:#fff;background:#136657;padding:7px 10px;border-radius:8px;margin-right:8px;font:700 16px monospace}
small,code{font:13px/1.6 ui-monospace,Consolas,monospace;overflow-wrap:anywhere}
nav a{padding-left:8px;color:#146453}h1{font-size:clamp(26px,4.5vw,46px);letter-spacing:-.04em;margin:24px 0 6px;line-height:1.25}
h2{margin:32px 0 8px;font-size:22px}h3{font-size:17px;margin:0}p{margin:4px 0 14px;color:#52645f}
.hero{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin:20px 0 12px}
.score,.panel,.group,aside{border-radius:16px;background:white;border:1px solid #dce3df}
.score,.panel,aside{padding:22px 25px}
.score{background:#113e37;color:#fff;border:0}
strong{font-size:clamp(42px,6.5vw,70px);line-height:1.3;letter-spacing:-.04em}
.score b{font-size:21px;color:#b6efda}
.stack{display:flex;overflow:hidden;background:#c7cdd6;border-radius:4px;height:10px;margin:10px 0 14px}
.stack i{display:block;background:#58d5ae}.stack i+i{background:#efbd84}
.legend{font-size:14px;color:#ddf4ed;display:flex;gap:10px 22px;flex-wrap:wrap}.legend span:before{content:'●';color:#58d5ae;margin-right:5px}
.legend span+span:before{color:#efbd84}.legend span+span+span:before{color:#c7cdd6}
.metrics{display:grid;grid-template-columns:1fr 1fr;gap:18px}
.metrics div{display:grid;gap:2px;color:#52645f;font-size:14px}.metrics b{font-size:24px;line-height:1.3;color:#182e2a}
.meta{font-size:14px;color:#52645f}.panel p:last-child,aside p:last-child{margin:0}
table{border-collapse:collapse;width:100%;text-align:right;font-size:14px}
td,th{padding:8px;border-bottom:1px solid #e6ebe8;white-space:nowrap}th:first-child,td:first-child{text-align:left}
.scroll{overflow:auto;margin-top:10px}.chips{display:flex;gap:6px;flex-wrap:wrap;margin:15px 0}
.chips span{padding:4px 9px;border-radius:5px;background:#e9eeeb;font-size:13px}
.search{margin:20px 0}input,select{background:#fff;border:1px solid #c3d1cb;border-radius:8px;color:#203932;font:inherit;padding:9px 12px;max-width:100%}
input{flex:1;min-width:140px}output{font-size:14px;color:#52645f}
.group{overflow:hidden;margin-bottom:16px}
.group>.line{padding:14px 20px;background:#e6eee8}
.group>.line span{font-size:13px;color:#435c54}
article{border-top:1px solid #e6ebe8;padding:14px 20px}
.row{display:grid;grid-template-columns:100px 1fr 128px 130px;gap:12px;align-items:start}
.title{font-weight:620;overflow-wrap:anywhere}
.row code{display:block;font-size:12px;color:#52645f;margin-top:3px}
.tag{border-radius:7px;padding:3px 7px;font-size:13px;text-align:center;font-weight:650}
.delivered{color:#076046;background:#d7f2e6}.failed{color:#87400f;background:#ffebd6}.unavailable{color:#48476f;background:#ebeaf8}
summary{cursor:pointer;color:#51665f;font-size:13px;margin-top:6px}
pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f5f7f5;padding:15px;border-radius:9px;font-size:13px}
aside{margin-top:26px}aside p{font-size:14px;margin:9px 0}.note{color:#824114;font-weight:600}
[hidden]{display:none!important}
@media(max-width:780px){main{padding:20px 14px 42px}.hero{grid-template-columns:1fr;gap:10px}
.score,.panel,aside{padding:16px}.row{grid-template-columns:1fr auto;gap:6px}
.row>.title{grid-row:2;grid-column:1/-1}.row>.checks{grid-row:3;grid-column:1/-1}
.row .checks code{display:inline;margin-left:12px}.group>.line,article{padding:12px}
.search{display:grid;grid-template-columns:1fr auto;gap:6px}input{grid-column:1/-1;width:100%}
.metrics b{font-size:22px}.metrics div{font-size:13px}.meta{gap:4px}.metrics{gap:12px}
header small{font-size:11px}}
@media print{main{padding:0}.search,nav{display:none}.score{print-color-adjust:exact}article,.hero{break-inside:avoid}.group{overflow:visible}}
"""

SCRIPT = """
for(const section of document.querySelectorAll('section')){
 const field=section.querySelector('input'), filter=section.querySelector('select');
 function update(){
  const q=field.value.trim().toLowerCase();let count=0;
  for(const g of section.querySelectorAll('.group')){
   let shown=0;
   for(const r of g.querySelectorAll('article')){
    r.hidden=(filter.value && filter.value!==r.dataset.status) ||
       !(g.querySelector('h3').textContent+' '+r.textContent).toLowerCase().includes(q);
    if(!r.hidden)shown++;
   }
   g.hidden=!shown;count+=shown;
  }
  section.querySelector('output').textContent=count?'显示 '+count+' 题':'没有匹配的题目';
 }
 field.addEventListener('input',update);filter.addEventListener('change',update);
 update();
}
"""


def article(r, label):
    link = r["issue"]
    num = link.rsplit("/", 1)[1]
    question = escape(r["question"].strip())
    locator = {True: "命中", False: "未命中", None: "无记录"}[r["locator_hit"]]
    lexical = {True: "命中", False: "未命中", None: "无记录"}[r["hit_at_1"]]
    checks = f"{len(r['fail'])} 修复 · {len(r['keep'])} 回归"
    details = f"定位首选：{locator}　词法首选：{lexical}　主流程 {r['usage']['calls']} 次请求　定位 {r['locator_usage']['calls']} 次请求"
    files = "　".join(
        (
            "定位首选文件：" + escape(r["locator_top1"] or "—"),
            "词法首选文件：" + escape(r["retrieval_top1"] or "—"),
        )
    )
    failure = r.get("diagnosis") or r.get("failure")
    if failure:
        details += "　异常代码：" + escape(failure)
    source = "Verified" if r["verified"] else "SWE-bench"
    if "budget" in r:
        source = "SWE-rebench"
        details += "<br>阶段 · 推理 · 输出 / 上限：" + "　".join(
            f"{escape(a['stage'])} · {escape(a['effort'])} · {a['output'] if a['output'] is not None else '—'}/{a['limit']} ({escape(a['status'])})"
            for a in r["budget"]
        )
    return f"""<article data-status="{r["status"]}"><div class="row">
    <div><a href="{link}" rel="noopener noreferrer" target="_blank">#{num} ↗</a>
    <code>{source}</code></div>
    <div class="title">{question.splitlines()[0]}<code>{escape(r["target"])}</code></div>
    <div class="checks">{checks}<code>定位 {locator}</code></div>
    <span class="tag {r["status"]}">{r["outcome"]}</span></div>
    <details><summary>题面与记录 · {r["elapsed"]:,.1f} 秒</summary>
    <pre>{question}</pre><p>{details}<br><code>{files}</code></p>
    <a href="https://github.com/{r["project"]}/commit/{r["revision"]}" rel="noopener noreferrer" target="_blank">基线 {r["revision"][:10]} ↗</a>
    　<code>{label}/{r["id"]}/report.json</code></details></article>"""


def section(b, *, size=50):
    label = b["label"]
    n = b["planned"]
    title = f"首轮 · 全部 {size} 题" if label == "first" else "复测 · 首轮未交付题的子集"
    note = (
        "首轮成绩固定，复测不回填。"
        if label == "first"
        else f"仅反映本轮选择的 {n} 题，不能与首轮的 {size} 题直接比较。"
    )
    if label == "guard":
        title = "复杂度检查修正 · 首轮 Python 检查未放行的题目"
    if label == "recovery":
        title = "连接中断补测 · 从原始基线重新运行"
    if b["unavailable"]:
        note += ' <span class="note">测量异常计入分母，不计为成功；所示比例为交付下限。</span>'
    coverage = ""
    if label == "retry":
        coverage = f"""<div class="panel"><h3>跨轮去重交付 · {b["cumulative_delivered"]} / {size} 题（{b["cumulative_rate"]:.1%}）</h3>
        <p>复测新增交付 {b["new_deliveries"]} 题。每题只计一次，任一轮交付即可，不能视为首轮成绩。
        两轮共请求 {b["cumulative_usage"]["calls"]:,} 次。仍有 {b["cumulative_unavailable"]} 题涉及测量异常且未交付。</p></div>"""
    groups = []
    for project, p in sorted(b["projects"].items()):
        entries = "".join(article(r, label) for r in b["results"] if r["project"] == project)
        groups.append(f"""<div class="group"><div class="line"><h3>{escape(project)}</h3>
        <span>项目交付 {p["delivered"]} / {p["planned"]}　测量异常 {p["unavailable"]}</span></div>{entries}</div>""")
    usage = ""
    for name, key in [("主流程", "usage"), ("任务定位", "locator_usage"), ("合计", "total_usage")]:
        usage += (
            f"<tr><td>{name}</td>" + "".join(f"<td>{b[key][m]:,}</td>" for m in METRICS) + "</tr>"
        )
    reasons = "".join(f"<span>{reason}　{num}</span>" for reason, num in b["outcomes"].items())
    options = "".join(f'<option value="{k}">{v}</option>' for k, v in STATUS.items())
    provenance = (
        f"其中 {b['verified']} 题属于 Verified" if size == 50 else "SWE-rebench · 真实 GitHub 问题"
    )
    return f"""<section id="{label}"><h2>{title}</h2><p>{note}</p>{coverage}
    <div class="hero"><div class="score">完整交付{"下限" if b["lower_bound"] else "率"}
    <div class="line"><strong>{b["delivery_rate"]:.1%}</strong><b>{b["delivered"]} / {n} 题</b></div>
    <div class="stack"><i style="width:{b["delivery_rate"]:.6%}"></i><i style="width:{b["failed"] / n:.6%}"></i></div>
    <div class="legend"><span>交付 {b["delivered"]}</span><span>未通过 {b["failed"]}</span><span>测量异常 {b["unavailable"]}</span></div></div>
    <div class="panel metrics"><div>容器行为测试通过<b>{b["behavior_passed"]} / {n}</b></div>
    <div>原版问题复现<b>{b["reproduced"]} / {n}</b></div>
    <div>定位首选命中<b>{b["locator_hits"]} / {n} · {b["locator_hits"] / n:.0%}</b></div>
    <div>词法首选命中<b>{b["retrieval_hits"]} / {n} · {b["retrieval_hits"] / n:.0%}</b></div></div></div>
    <div class="meta"><span>{len(b["projects"])} 个项目 · {provenance}</span>
    <span>选定测试：{b["fail_count"]} 项修复 · {b["keep_count"]} 项回归</span>
    <span>原题未明示完整目标路径时，定位命中 {b["hits_without_explicit_path"]} / {b["without_explicit_path"]}</span>
    <span>定位回退 {b["locator_fallbacks"]} 次 · 逐题累计 {b["elapsed_seconds"]:,.1f} 秒</span></div>
    <div class="chips">{reasons}</div>
    <div class="panel"><h3>请求与用量</h3><div class="scroll"><table>
    <thead><tr><th>环节</th><th>请求数</th><th>有用量回执</th><th>输入 Token</th><th>输出 Token</th></tr></thead><tbody>{usage}</tbody></table></div></div>
    <div class="search"><input type="search" aria-label="搜索题目" placeholder="搜索项目、题面、文件或 PR 编号">
    <select aria-label="筛选结果"><option value="">全部结果</option>{options}</select>
    <output aria-live="polite">显示 {n} 题</output></div>{"".join(groups)}</section>"""


# Pinned independently of the optional receipts directory. Never import the runner:
# it can start a container, while this command must work under python -I -S.
HOLDOUT_PLAN = Path(__file__).with_name("oss_cases") / "sol50_holdout.json"
HOLDOUT_LOCK = "ee33e87aae52bb1ed7019cb7532c7750086fd204e8b64124dca55788896be974"
EVALUATOR = Path(__file__).with_name("oss50_box.py")
NODE_STATES = ("error", "failed", "passed", "skipped")


def canonical_sha(value):
    return sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def audit_holdout(z, folder, batches, directories):
    """Rebuild each control round and each delivered case from its individual receipts."""
    first = batches[0]
    pin = first["manifest_sha256"]
    evaluator = sha256(EVALUATOR.read_bytes()).hexdigest()
    names = [p.resolve().name for p in directories]
    require(
        len(set(names)) == len(names)
        and all(re.fullmatch(r"[\w.-]+", name) and name not in (".", "..") for name in names),
        "invalid holdout runs",
    )

    def record(relative):
        path = folder / relative
        require(path.resolve().is_relative_to(folder.resolve()), "invalid holdout path")
        obj = read(path)
        add(z, "holdout/" + relative, encode(obj))
        return obj

    selection = record("selection.json")
    plan = selection["plan"]
    require(
        selection == read(HOLDOUT_PLAN)
        and canonical_sha(plan) == HOLDOUT_LOCK
        and plan["manifest_sha256"] == pin
        and set(plan["nodes"]) == {r["id"] for r in first["results"]},
        "holdout lock mismatch",
    )
    binding = dict(manifest_sha256=pin, selection_sha256=HOLDOUT_LOCK)
    summary = record("summary.json")
    control = record("baseline.json")
    require(
        summary.get("runs") == names
        and all(doc.get(k) == v for doc in (summary, control) for k, v in binding.items()),
        "holdout batch mismatch",
    )

    def observe(r, relative, nodes, phase, **extra):
        rec = record(f"{relative}/{r['id']}.json")
        require(
            set(rec) == {"context", "outcome", "receipt", "started", "finished"},
            "invalid holdout receipt",
        )
        ctx = rec["context"]
        if phase != "baseline":
            # The full checkout (including masked comments) is deliberately not in the archive.
            # Bind its recorded overlay digest, not a reapplication to the masked source.
            overlay = ctx.get("overlay_sha256")
            require(
                isinstance(overlay, str) and re.fullmatch("[a-f0-9]{64}", overlay),
                "holdout overlay",
            )
            extra["overlay_sha256"] = overlay
        expected = dict(
            **binding,
            id=r["id"],
            fixture_sha256=r["fixture_sha256"],
            evaluator_sha256=evaluator,
            nodes=nodes,
            phase=phase,
            **extra,
        )
        raw = rec["outcome"]
        require(
            ctx == expected and rec["receipt"] == canonical_sha([ctx, raw]),
            "holdout receipt mismatch",
        )
        if raw == {"code": 4, "items": {}} and type(raw["code"]) is int and phase == "baseline":
            return None
        items = raw.get("items")
        require(
            set(raw) == {"code", "items"}
            and type(raw["code"]) is int
            and isinstance(items, dict)
            and set(items) == set(nodes)
            and all(v in NODE_STATES for v in items.values())
            and raw["code"] == int(any(v in ("error", "failed") for v in items.values())),
            "incomplete holdout outcome",
        )
        return items

    controls = []
    results = []
    counts = Counter()
    latest = {
        row["id"]: (b, name, row)
        for b, name in zip(batches, names, strict=True)
        for row in b["results"]
    }
    for row in first["results"]:
        key = row["id"]
        chosen = plan["nodes"][key]
        active = chosen
        state = "no_nodes"
        for trial in range(len(chosen)):
            items = observe(row, f"baseline/{trial}", active, "baseline")
            if items is None:
                state, active = "unmeasurable", []
                break
            ok = [node for node in active if items[node] == "passed"]
            if ok == active:
                state = "healthy" if ok == chosen else "partial"
                break
            active = ok
            if not active:
                state = "unhealthy"
                break
        controls.append(dict(id=key, selected=chosen, healthy=active, status=state))
        batch, name, r = latest[key]
        phase = batch["label"]
        item = dict(id=key, eligible=len(active), phase=phase, status="not_delivered")
        if r["ok"]:
            item.update(status="no_healthy_nodes", patch_sha256=r["patch"])
            if active:
                items = observe(
                    r,
                    "candidates/" + name,
                    active,
                    phase,
                    patch_sha256=r["patch"],
                    run_sha256=batch["manifest_sha256"],
                )
                require(set(items.values()) <= {"passed", "failed"}, "incomplete holdout candidate")
                stats = {s: list(items.values()).count(s) for s in NODE_STATES}
                item.update(status="regression" if stats["failed"] else "passed", counts=stats)
                counts.update(stats)
        results.append(item)
    healthy = sum(bool(c["healthy"]) for c in controls)
    total = sum(len(c["healthy"]) for c in controls)
    expected = dict(**binding, cases=controls, healthy_cases=healthy, healthy_nodes=total)
    require(canonical_sha(control) == canonical_sha(expected), "holdout controls mismatch")
    statuses = dict(Counter(r["status"] for r in results))
    require(
        isinstance(summary.get("updated_at"), str)
        and canonical_sha(summary)
        == canonical_sha(
            dict(
                **binding,
                updated_at=summary["updated_at"],
                runs=names,
                statuses=statuses,
                counts=dict(counts),
                cases=results,
            )
        ),
        "incomplete or inconsistent holdout summary",
    )

    def ids(status):
        return [r["id"] for r in results if r["status"] == status]

    return dict(
        **summary,
        healthy_cases=healthy,
        healthy_nodes=total,
        covered=statuses.get("passed", 0) + statuses.get("regression", 0),
        passed=statuses.get("passed", 0),
        regressions=ids("regression"),
        uncovered=ids("no_healthy_nodes"),
        not_delivered=ids("not_delivered"),
    )


def holdout_panel(data):
    if not data:
        return ""

    def listing(key, label):
        ids = data[key]
        items = "、".join(escape(x) for x in ids) or "无"
        return f"<p>{label}（{len(ids)} 题）：<code>{items}</code></p>"

    return f"""<aside id="holdout"><h2>独立补测 · 不计入主成绩</h2>
    <p>同一测试文件中排除本项目主测用例后，按固定规则每题最多抽取 5 项。
    仅使用原版逐项通过、剔除异常后复跑仍通过的用例。{data["healthy_cases"]} 题有可用基线，共 {data["healthy_nodes"]} 项。</p>
    <div class="metrics"><div>已交付补丁中的补测覆盖<b>{data["covered"]} / {50 - len(data["not_delivered"])}</b></div>
    <div>覆盖题中全部通过<b>{data["passed"]} / {data["covered"]}</b></div>
    <div>通过用例<b>{data["counts"].get("passed", 0)}</b></div>
    <div>失败用例<b>{data["counts"].get("failed", 0)}</b></div></div>
    {listing("regressions", "发现回归")}{listing("uncovered", "已交付但无可用补测用例")}
    {listing("not_delivered", "未交付，未补测")}</aside>"""


def render(batches):
    profile = "首轮使用 JSON 模式与低推理强度；未交付题使用严格结构化输出、中等推理强度及改进的代码定位复测。"
    if all(x.get("profile") == "grounded-v2" for x in batches[0]["results"]):
        profile = "本轮从零运行，严格结构化输出，定位与规划用中等推理强度，编辑用高推理强度（截断修正降为低）。不读旧轮次失败信息，按相关符号保留多段源码。"
    retry = '<a href="#retry">复测 ↓</a>' if len(batches) > 1 else ""
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'">
<title>RepoMind · 50 题开源修复实测</title><style>{STYLE}</style></head>
<body><main><header><div class="brand"><span class="mark">R/</span>RepoMind</div>
<small>OSS BENCHMARK　/　50</small><nav><a href="#first">首轮 ↓</a>{retry}<a href="#method">口径 ↓</a></nav></header>
<h1>50 道开源问题，多少能交付？</h1>
<p>模型 <code>{MODEL}</code>　·　从 SWE-bench 选取的历史问题　·　固定 GitHub 提交</p>
{holdout_panel(batches[-1].get("holdout"))}
{"".join(section(b) for b in batches)}
<aside id="method"><h3>如何读这份报告</h3>
<p>先在原版复现问题：所有修复用例失败，所有回归用例通过。补丁需能应用，且通过选定的全部上游测试。候选检查与交付前复跑使用同一组选定节点，并非独立留出集，也不是整个项目的测试套件。</p>
<p>每个任务最多请求一次定位、一次规划、一次编辑、一次内部修正。{profile}不向模型发送参考补丁、评分目标文件或测试输出。</p>
<p>完整交付还要求最终候选与补丁一致、策略允许、独立身份自动审批、下载与离线验包、派生快照成功。自动审批不是人工验收。修正后交付指同一次任务内的修正，不是另起一轮。</p>
<p>定位首选指定位器推荐的第一个文件，词法首选指检索排序第一的文件；命中表示与上游修改的文件一致。定位器未选出有效文件时使用词法回退；缺少定位结果不计命中。用量按已保存的回执汇总，不推算费用。累计耗时并非并行运行的墙钟时间。</p>
<p>离线生成器复核保存的判分记录与交付包，不重新执行补丁或上游测试，也不证明外部服务身份。证据 ZIP 内按轮次和题号保存记录。此为选题实测，不是完整 SWE-bench 或 Verified 榜单成绩，不能推算通用修复率。</p></aside>
</main><script>{SCRIPT}</script></body></html>"""


def publish(first, out, retry=None, holdout=None):
    out.parent.mkdir(exist_ok=True, parents=True)
    seen = set()
    with tempfile.TemporaryDirectory(dir=out.parent) as scratch:
        base = Path(scratch) / "report"
        with zipfile.ZipFile(base.with_suffix(".zip"), "w") as z:
            initial = audit(z, first, "first", seen)
            batches = [initial]
            if retry is not None:
                pending = {
                    r["id"]: select(r, CASE + OPTIONAL) for r in initial["results"] if not r["ok"]
                }
                second = audit(z, retry, "retry", seen, pending, initial["manifest_sha256"])
                second.update(combined_coverage(initial, second))
                batches.append(second)
            if holdout is not None:
                folders = [first] if retry is None else [first, retry]
                batches[-1]["holdout"] = audit_holdout(z, holdout, batches, folders)
            for name, content in (
                ("index.html", render(batches).encode()),
                ("scores.json", encode(batches)),
            ):
                add(z, name, content)
                base.with_suffix(Path(name).suffix).write_bytes(content)
        for ext in (".html", ".json", ".zip"):
            os.replace(base.with_suffix(ext), Path(str(out) + ext))
    return batches


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first", type=Path)
    parser.add_argument("--retry", type=Path)
    parser.add_argument("--holdout", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    for b in publish(args.first, args.out, args.retry, args.holdout):
        print(
            b["label"],
            f"{b['delivered']}/{b['planned']}",
            "unavailable",
            b["unavailable"],
            "main",
            b["usage"]["calls"],
            "locator",
            b["locator_usage"]["calls"],
        )
        if b["label"] == "retry":
            print("combined", f"{b['cumulative_delivered']}/50", "new", b["new_deliveries"])


if __name__ == "__main__":
    main()
