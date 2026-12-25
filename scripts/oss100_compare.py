"""Compare audited v1.1.58 and v1.1.59 Sol100 JSON exports, entirely offline."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from collections import Counter, defaultdict
from hashlib import sha256
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import oss100_report as report  # noqa: E402

base = report.base
require = base.require
# Canonical JSON of the released four batches, independent of whitespace and object key order.
LEGACY_SHA256 = "8da43d5e7787bf8b0148edf17f61d841b964dfb615b05028a1e9be131410f81d"
# This is the serialization order of the frozen manifest, not the order of JSON input keys.
FIELDS = (
    "id",
    "project",
    "revision",
    "issue",
    "question",
    "target",
    "sha256",
    "fail",
    "keep",
    "group",
    "control_sha",
    "test_patch_sha",
    "verified",
    "fixture_sha256",
)
LABELS = {
    "gained": "新增交付",
    "regressed": "交付回退",
    "both_passed": "两版交付",
    "both_failed": "两版未过",
    "unavailable": "测量异常",
}
LIMITS = (
    "同一批公开历史题，已参考旧版的失败情况调整流程，不是未见题盲测。",
    "每版只计首轮完整任务，允许任务内修正；复测不回填。交付不等于上游已合并。",
    "测量异常保留在分母，交付率按已确认的交付计算。两次运行的差值不能归因于某一改动。",
    "仅核对两份导出报告的一致性，未重新执行测试或验证补丁。",
)


def canonical(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def digest(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)


def validate_row(row, tasks, archives):
    base.check_case(row)
    ok, status = row["ok"], row["status"]
    require(
        status in base.STATUS
        and ok is (status == "delivered")
        and row["stage"] != "not_attempted"
        and all(
            type(row[k]) is bool for k in ("behavior_passed", "baseline_reproduced", "repaired")
        ),
        "inconsistent result",
    )
    task = row.get("task")
    if task is None:
        # An interrupted submission can occur after a real baseline, but cannot
        # establish a delivered or a failed task. Do not discard those receipts.
        anchors = {k for k in base.ANCHORS if k in row}
        interrupted_read = (
            row.get("profile") in ("policy-v11", "critic-v12")
            and row["stage"] == "retrieval"
            and row.get("failure") in ("ReadError", "ReadTimeout")
            and anchors == {"base"}
            and digest(row["base"])
            and row["baseline_reproduced"]
            and not row["repaired"]
            and not row.get("http")
            and [(e.get("stage"), e.get("status")) for e in row.get("budget", ())]
            == [("locate", "complete")]
            and row["locator_usage"]["calls"] == row["locator_usage"]["reported_calls"] == 1
            and row["usage"]["calls"] == 0
        )
        require(
            status == "unavailable"
            and not row["behavior_passed"]
            and (interrupted_read or (not row["baseline_reproduced"] and not anchors)),
            "missing task",
        )
    else:
        require(
            isinstance(task, str) and re.fullmatch("[0-9a-f]{32}", task) and task not in tasks,
            "invalid or reused task",
        )
        tasks.add(task)
        require(digest(row.get("base")) and digest(row.get("context")), "missing source slice")
    if ok:
        require(
            row["stage"] == "verified"
            and row["behavior_passed"]
            and row["baseline_reproduced"]
            and all(digest(row.get(k)) for k in ("archive", "patch", "result"))
            and row["archive"] not in archives
            and row["outcome"] == ("修正后交付" if row["repaired"] else "已交付")
            and row["repaired"] == (len(row["budget"]) == 4)
            and all(e["output"] is not None for e in row["budget"]),
            "invalid delivery or reused archive",
        )
        archives.add(row["archive"])
    else:
        require(
            row["outcome"] not in ("修正后交付", "已交付")
            and row["stage"] != "verified"
            and (row.get("failure") or row.get("diagnosis")),
            "inconsistent non-delivery",
        )
    for key in ("usage", "locator_usage"):
        require(row[key] is not None, "missing usage")
        base.usage(row[key])
    if row.get("profile") == "critic-v12":
        report.verify_trace(
            row["budget"], row, critic=row.get("critic"), critic_budget=row.get("critic_budget")
        )
    else:
        report.verify_trace(row["budget"], row)


def validate_batch(batch, tasks, archives, reports, *, fresh=False):
    rows, label = batch["results"], batch["label"]
    fingerprint = batch["report_sha256"]
    require(digest(fingerprint) and fingerprint not in reports, "invalid or reused batch")
    reports.add(fingerprint)
    require(isinstance(rows, list) and 0 < len(rows) <= 100, "invalid batch size")
    require(batch["model"] == base.MODEL, "different model")
    profile = "semantic-v5" if fresh else "budget-v3" if label == "first" else "refine-v4"
    policy = "bounded_tables_v2" if fresh or label == "guard" else "classic_v1"
    require(
        batch["index_policy"] == policy
        and (not fresh or batch.get("profile") == profile)
        and all(r["profile"] == profile for r in rows),
        "wrong trial protocol",
    )
    cases = [{k: r[k] for k in FIELDS} for r in rows]
    manifest = dict(label=label, model=base.MODEL, cases=cases)
    if label == "first":
        require(
            len(rows) == 100
            and batch["manifest_sha256"] == report.PIN
            and "parent_report_sha256" not in batch,
            "expected pinned first run",
        )
    else:
        manifest["parent_sha256"] = report.PIN
    # Reconstruct the actual pin: comparing two copies of a claimed digest is insufficient.
    raw = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode()
    require(sha256(raw).hexdigest() == batch["manifest_sha256"], "case manifest mismatch")
    require(len({r["id"].casefold() for r in rows}) == len(rows), "duplicate case")
    for row in rows:
        validate_row(row, tasks, archives)
    totals = base.totals(rows)
    events = Counter(e["status"] for r in rows for e in r["budget"])
    totals.update(
        first_edit_deliveries=sum(r["ok"] and not r["repaired"] for r in rows),
        trace_counts=dict(events),
        truncated_calls=events["truncated"],
        truncated_tasks=sum(any(e["status"] == "truncated" for e in r["budget"]) for r in rows),
    )
    require(canonical({k: batch[k] for k in totals}) == canonical(totals), "batch totals mismatch")
    return dict(**totals, profile=profile, index_policy=policy, report_sha256=fingerprint)


def transition(old, new):
    if "unavailable" in (old["status"], new["status"]):
        return "unavailable"
    if old["ok"]:
        return "both_passed" if new["ok"] else "regressed"
    return "gained" if new["ok"] else "both_failed"


def paired(rows):
    counts = Counter(r["transition"] for r in rows)
    old, new = (sum(r[key]["ok"] for r in rows) for key in ("old", "new"))
    return dict(
        planned=len(rows),
        old_delivered=old,
        new_delivered=new,
        delta=new - old,
        delta_pp=round(100 * (new - old) / len(rows), 2),
        transitions={k: counts[k] for k in LABELS},
        unavailable_delta=new - old - counts["gained"] + counts["regressed"],
        slice_changed=sum(r["slice_changed"] is True for r in rows),
        slice_missing=sum(r["slice_changed"] is None for r in rows),
    )


def validate_diagnostics(sheet, old, expected):
    """Static observations are post-scoring annotations, never inputs to the totals."""
    cases = sheet["cases"]
    require(
        sheet["version"] == "1.1.58"
        and isinstance(cases, list)
        and sheet["count"] == len(cases) == len(expected)
        and {r["id"] for r in cases} == expected,
        "diagnostics must cover exactly the 28 unresolved IDs",
    )
    last = {r["id"]: r["outcome"] for batch in old for r in batch["results"]}
    require(
        sheet["last_outcomes"] == dict(Counter(last[key] for key in expected))
        and all(item["last_outcome"] == last[item["id"]] for item in cases),
        "diagnostics do not match legacy outcomes",
    )
    fields = ("last_outcome", "symptom", "evidence", "hypothesis")
    require(
        all(isinstance(item[k], str) and item[k].strip() for item in cases for k in fields),
        "invalid diagnostic text",
    )
    return {item["id"]: base.select(item, fields) for item in cases}


def compare(old, new, *, diagnostics=None):
    require(
        isinstance(old, list)
        and [b["label"] for b in old] == ["first", "retry", "recovery", "guard"]
        and isinstance(new, list)
        and len(new) == 1
        and new[0]["label"] == "first",
        "expected all four legacy batches and one new first run",
    )
    require(sha256(canonical(old).encode()).hexdigest() == LEGACY_SHA256, "legacy release mismatch")
    tasks, archives, reports = set(), set(), set()
    previous = {}
    legacy = []
    for batch in old:
        legacy.append(validate_batch(batch, tasks, archives, reports))
        for r in batch["results"]:
            if r["ok"]:
                previous.setdefault(r["id"], batch["label"])
        if batch["label"] != "first":
            require(
                sorted(previous) == sorted(batch["cumulative_ids"])
                and batch["cumulative_delivered"] == len(previous)
                and batch["cumulative_rate"] == len(previous) / 100,
                "legacy union mismatch",
            )
    require(len(previous) == 72, "expected 28 previously unresolved cases")
    fresh = validate_batch(new[0], tasks, archives, reports, fresh=True)
    projects, rows = defaultdict(list), []
    for a, b in zip(old[0]["results"], new[0]["results"], strict=True):
        require(all(a[k] == b[k] for k in FIELDS), "different case metadata")
        row = base.select(a, ("id", "issue", "question", "project", "target", "revision"))
        row.update(
            transition=transition(a, b),
            legacy_unresolved=a["id"] not in previous,
            legacy_first_delivery=previous.get(a["id"]),
            slice_changed=a["base"] != b["base"] if "base" in a and "base" in b else None,
        )
        for label, result in (("old", a), ("new", b)):
            row[label] = base.select(
                result, ("task", "base", "status", "outcome", "ok", "repaired")
            )
        projects[row["project"]].append(row)
        rows.append(row)
    unresolved = [r for r in rows if r["legacy_unresolved"]]
    if diagnostics is not None:
        notes = validate_diagnostics(diagnostics, old, {r["id"] for r in unresolved})
        for row in unresolved:
            row["diagnostic"] = notes[row["id"]]
    return dict(
        model=base.MODEL,
        manifest_sha256=report.PIN,
        versions=["1.1.58", "1.1.59"],
        limitations=list(LIMITS),
        old_first=legacy[0],
        new_first=fresh,
        paired=paired(rows),
        old_combined=dict(
            cumulative_delivered=len(previous),
            batch_sha256={b["label"]: b["report_sha256"] for b in old},
        ),
        legacy_unresolved=dict(
            planned=len(unresolved),
            ids=[r["id"] for r in unresolved],
            delivered_ids=[r["id"] for r in unresolved if r["new"]["ok"]],
            **{k: sum(r["new"]["status"] == k for r in unresolved) for k in base.STATUS},
        ),
        projects={project: paired(group) for project, group in sorted(projects.items())},
        results=rows,
    )


def delta(value):
    return f"{value:+g}" if value else "0"


def project_table(data):
    groups = sorted(data["projects"].items(), key=lambda pair: -pair[1]["planned"])
    body = []
    for project, stats in groups:
        values = "".join(f"<td>{v}</td>" for v in stats["transitions"].values())
        name = escape(project)
        body.append(f"""<tr><td><button data-project="{name}">{name} ↘</button></td>
            <td>{stats["planned"]}</td><td>{stats["old_delivered"]} → {stats["new_delivered"]}</td>
            <td><b>{delta(stats["delta"])}</b></td>{values}</tr>""")
    headers = "".join(
        f"<th>{k}</th>" for k in ("仓库", "题数", "旧 → 新", "净变化", *LABELS.values())
    )
    return f'<div class="scroll"><table><thead><tr>{headers}</tr></thead><tbody>{"".join(body)}</tbody></table></div>'


def article(row):
    state, project = row["transition"], escape(row["project"])
    legacy = row["legacy_unresolved"]
    title = escape(row["question"].strip().splitlines()[0])
    slices = {True: "不同", False: "一致", None: "缺少记录"}[row["slice_changed"]]
    revision = row["revision"]
    old, new = row["old"], row["new"]
    source = {
        None: "旧版四批均未交付",
        "first": "旧版首轮交付",
        "retry": "旧版复测交付",
        "recovery": "旧版中断补测交付",
        "guard": "旧版宽表复测交付",
    }[row["legacy_first_delivery"]]
    note = ""
    if "diagnostic" in row:
        d = row["diagnostic"]
        note = f"""<div class="observation"><h3>原有补丁观察 · {escape(d["symptom"])}</h3>
        <p>旧版末次结果：{escape(d["last_outcome"])}。{escape(d["evidence"])}</p>
        <h3>待验证假设</h3><p>{escape(d["hypothesis"])}</p></div>"""
    return f"""<article data-project="{project}" data-state="{state}" data-legacy="{int(legacy)}">
    <a href="{escape(row["issue"])}" target="_blank" rel="noopener noreferrer">{project} #{row["issue"].rsplit("/", 1)[1]} ↗</a>
    {'<small class="cohort">旧版遗留</small>' if legacy else ""}
    <div class="row"><div class="title">{title}<code>{escape(row["target"])}</code></div>
    <span class="tag {old["status"]}">旧 · {escape(old["outcome"])}</span>
    <span class="tag {new["status"]}">新 · {escape(new["outcome"])}</span>
    <span class="tag {state}">{LABELS[state]}</span></div>
    <details><summary>展开题面及基线{"、旧版诊断" if note else ""}</summary><pre>{escape(row["question"])}</pre>
    <div class="meta"><code>{escape(row["id"])}</code><span>{source} · 源码切片摘要{slices}</span>
    <a href="https://github.com/{project}/commit/{revision}" target="_blank" rel="noopener noreferrer">冻结基线 {revision[:10]} ↗</a>
    </div>{note}</details></article>"""


STYLE = """
button{font:inherit;cursor:pointer;border:0;background:none;color:#125989;padding:0;font-weight:600}
button:hover{text-decoration:underline}button:focus-visible,a:focus-visible{outline:3px solid #db9b3a}
.score{background:linear-gradient(125deg,#123e36,#165a4d);display:grid;align-content:center;gap:8px}
.score strong{font-size:clamp(36px,6vw,62px);white-space:nowrap}.score p{color:#d2ede3;margin:0}
.score small{letter-spacing:.05em}.panel h3{margin-bottom:14px}
.flow{display:grid;gap:8px;grid-template-columns:repeat(5,minmax(0,1fr));margin:14px 0}
.flow button{border-radius:10px;padding:12px 16px;text-align:left;font-size:14px}
.flow b{display:block;font-size:30px;line-height:1.25}
.gained{color:#075d46;background:#c5eedc}.regressed{color:#943726;background:#ffe0d7}
.both_passed{color:#305b51;background:#e3ede7}.both_failed{color:#6c4d22;background:#f2e9d9}
#legacy{margin:18px 0;background:#fff;border-left:5px solid #17816b}
#legacy h3{margin-bottom:0}#legacy p{margin:8px 0 0}
.row{grid-template-columns:minmax(0,1fr) 144px 144px 95px;align-items:center;margin-top:5px}
.row .tag{overflow-wrap:anywhere}article>a{font:600 14px ui-monospace,Consolas,monospace;overflow-wrap:anywhere}
.cohort{border-radius:5px;background:#f9ebcf;color:#664622;padding:2px 7px;margin-left:6px}
.search{margin:12px 0}#cases,#repos{scroll-margin-top:18px}
input[type=checkbox]{min-width:0;width:16px;height:16px;vertical-align:middle;accent-color:#136657}
#empty{padding:20px;margin:0}output{margin-left:auto}
#repos{padding-top:4px}#repos h2{margin:18px 0 6px}
.observation{padding:14px 16px;border-left:4px solid #c49754;background:#fbf7ef;border-radius:6px;margin-top:12px;overflow-wrap:anywhere}
.observation h3{font-size:15px}.observation p:last-child{margin-bottom:0}
tbody tr:hover{background:#f2faf6}summary{font-size:14px}
@media(max-width:850px){.flow{grid-template-columns:repeat(3,minmax(0,1fr));gap:5px}
.flow button{padding:10px;font-size:13px}.flow b{font-size:24px}
.row{grid-template-columns:repeat(3,minmax(0,1fr));gap:6px}
.row>.title{grid-column:1/-1;grid-row:1}.tag{font-size:12px;padding:4px}
.search{display:grid;grid-template-columns:minmax(0,1fr) auto}.search input{grid-column:1/-1}
.search label,.search button,.search output{font-size:13px}.search output{margin-left:0}
select{min-width:0}#repos{padding:4px 10px 10px}}
"""


SCRIPT = """
const byId=id=>document.getElementById(id);
const field=byId("find"), project=byId("project"), state=byId("state"), legacy=byId("only");
const cards=Array.from(document.querySelectorAll("article"), el=>[el,el.textContent.toLowerCase()]);
function refresh(){
  const needle=field.value.trim().toLowerCase();
  let count=0;
  for(const [card,text] of cards){
    const r=card.dataset;
    card.hidden=!!((state.value && state.value!==r.state) ||
       (project.value && project.value!==r.project) ||
       (legacy.checked && r.legacy!=="1") || !text.includes(needle));
    if(!card.hidden)count++;
  }
  byId("count").textContent="显示 "+count+" / "+cards.length+" 题";
  byId("empty").hidden=count!==0;
}
for(const input of [field,project,state,legacy])input.addEventListener("input",refresh);
for(const button of document.querySelectorAll("button"))button.addEventListener("click",()=>{
  field.value="";
  project.value=button.dataset.project||"";
  state.value=button.dataset.state||"";
  legacy.checked=button.id==="prior";
  refresh();
  byId("cases").scrollIntoView();
  field.focus({preventScroll:true});
});
refresh();
"""


def render(data):
    old, new, pair = data["old_first"], data["new_first"], data["paired"]
    prior = data["legacy_unresolved"]
    stats = "".join(
        f"<div>{title}<b>{old[k]} → {new[k]}</b></div>"
        for k, title in (
            ("first_edit_deliveries", "无需内部修正即交付"),
            ("repairs", "触发内部修正"),
            ("locator_hits", "定位首选命中"),
            ("unavailable", "测量异常"),
        )
    )
    flow = "".join(
        f'<button class="{k}" data-state="{k}">{LABELS[k]} ↘<b>{n}</b></button>'
        for k, n in pair["transitions"].items()
    )
    diff = pair["transitions"]
    options = "".join(f'<option value="{k}">{v}</option>' for k, v in LABELS.items())
    projects = "".join(f"<option>{escape(k)}</option>" for k in data["projects"])
    notes = "".join(f"<p>{escape(note)}</p>" for note in data["limitations"])
    observations = ""
    if any("diagnostic" in r for r in data["results"]):
        observations = "<p>展开遗留题的详情可查看原有补丁观察和待验证假设。人工静态分析不代表经测试确认的失败原因。</p>"
    cases = "".join(article(row) for row in data["results"])
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>RepoMind · Sol100 首轮对比 · v1.1.58 → v1.1.59</title>
<style>{base.STYLE}{STYLE}</style></head><body><main>
<header><div class="brand"><span class="mark">R/</span>RepoMind</div><small>SOL 100　/　FIRST VS FIRST</small>
<nav><a href="#legacy">旧版遗留</a><a href="#repos">分仓库</a><a href="#cases">逐题对比</a><a href="#method">口径</a></nav></header>
<h1>同一批 100 题，首轮交付有何变化？</h1>
<p>v1.1.58 → v1.1.59　·　{len(data["projects"])} 个仓库　·　<code>{base.MODEL}</code>　·　按旧题调整后复跑，非独立盲测。</p>
<div class="hero"><div class="score"><small>首轮交付率　/　旧版 → 新版</small>
<strong>{old["delivery_rate"]:.0%} → {new["delivery_rate"]:.0%}</strong>
<b>净变化 {delta(pair["delta_pp"])} 个百分点</b>
<p>{pair["old_delivered"]} / 100 → {pair["new_delivered"]} / 100　·　复测不回填</p></div>
<div class="panel"><h3>首轮记录 · 旧版 → 新版</h3><div class="metrics">{stats}</div></div></div>
<div class="flow">{flow}</div>
<p>两次都可测的题目中，新增交付 {diff["gained"]} 题，回退 {diff["regressed"]} 题。
任一首轮测量异常的题目单列，不算新增或回退，在已确认交付数中净变化 {delta(pair["unavailable_delta"])} 题。</p>
<section id="legacy" class="panel"><div class="line">
<h3>旧版遗留 {prior["planned"]} 题，新版首轮交付 {prior["delivered"]} 题</h3>
<button id="prior">查看这 {prior["planned"]} 题 ↘</button></div>
<p>旧版首轮、复测、中断补测及宽表复测合计去重交付 {data["old_combined"]["cumulative_delivered"]} 题。
其余题目只按新版首轮统计：未通过 {prior["failed"]} 题，测量异常 {prior["unavailable"]} 题。此分组不改变首轮成绩。</p>{observations}</section>
<section class="panel" id="repos"><h2>各仓库首轮交付</h2><p>点击仓库名查看对应题目。表内数字均为题数。</p>
{project_table(data)}</section>
<section id="cases"><h2>逐题对比</h2><div class="search">
<input id="find" type="search" aria-label="搜索题目" placeholder="搜索题号、题面或文件路径">
<select id="project" aria-label="仓库"><option value="">全部仓库</option>{projects}</select>
<select id="state" aria-label="变化"><option value="">全部变化</option>{options}</select>
<label><input type="checkbox" id="only"> 只看旧版遗留</label>
<button id="reset">重置</button><output id="count" aria-live="polite"></output></div>
<div class="group"><p id="empty" hidden>没有匹配的题目，请更改筛选条件。</p>{cases}</div></section>
<aside id="method"><h3>比较口径与限制</h3>{notes}
<p>固定版本、题面、源码包及测试用例。两版定位后选取的源码切片摘要不同 {pair["slice_changed"]} 题，
缺少可比切片 {pair["slice_missing"]} 题。切片变化不等于基线变化。</p>
<p>流程：<code>{old["profile"]} / {old["index_policy"]}</code> → <code>{new["profile"]} / {new["index_policy"]}</code></p>
<p>冻结清单 SHA-256　<code>{report.PIN}</code></p></aside></main><script>{SCRIPT}</script></body></html>"""


def read(path):
    return json.loads(base.blob(path, 16 << 20).decode("utf-8"), object_pairs_hook=base.unique)


def publish(old, new, out, *, diagnostics=None):
    targets = {ext: Path(str(out) + ext) for ext in (".json", ".html")}
    inputs = {path.resolve() for path in (old, new, diagnostics) if path is not None}
    require(
        all(path.resolve() not in inputs for path in targets.values()),
        "output would replace input",
    )
    try:
        notes = read(diagnostics) if diagnostics is not None else None
        require(diagnostics is None or isinstance(notes, dict), "invalid diagnostics")
        data = compare(read(old), read(new), diagnostics=notes)
    except (KeyError, TypeError, AttributeError, IndexError) as exc:
        raise ValueError("invalid Sol100 export") from exc
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        stem = Path(tmp) / "comparison"
        stem.with_suffix(".json").write_bytes(base.encode(data))
        stem.with_suffix(".html").write_bytes(render(data).encode())
        for ext, target in targets.items():
            os.replace(stem.with_suffix(ext), target)
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old", type=Path)
    parser.add_argument("new", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--diagnostics", type=Path, help="optional v1.1.58 unresolved-case notes")
    args = parser.parse_args()
    try:
        result = publish(args.old, args.new, args.out, diagnostics=args.diagnostics)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print("first", result["paired"])
    prior = result["legacy_unresolved"]
    print("legacy unresolved, now delivered", prior["delivered"], "/", prior["planned"])
