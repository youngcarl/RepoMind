"""Offline v10 calibration audit. Only reads public JSON; never executes probe text."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections import Counter
from hashlib import sha256
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "api")]
from repomind import test_judge  # noqa: E402
from repomind.probe_rank import RED, STATES  # noqa: E402
from repomind.test_judge import TRUST, decide  # noqa: E402

from scripts import oss100_compare_v10 as paired  # noqa: E402

require = paired.require
NAMES = paired.SLOTS
RUNS = {"a": "调参 A", "b": "调参 B", "post": "正式复测"}
BANDS = ("0", "1–59", "60–79", "80–100")
SYMBOLS = {"pass": "✓", "assertion": "断", "exception": "异", "invalid": "缺", "error": "错"}
LABELS = {
    "pass": "通过",
    "assertion": "断言失败",
    "exception": "运行异常",
    "invalid": "无效或缺失",
    "error": "执行错误",
}
PREF = {"reference": "偏向参考", "wrong": "偏向错误", "tie": "无偏好"}
# Canonical fingerprints of the published .63 control set, recovered .62
# patches and original case identities. These are never fed into ranking.
CONTROLS = "4b20a7ded544ad5ae401ac68a9552e835642246a8df55f29d5a7c73bb409be33"
PATCHES = "f366844e527366ba26b603b32917c14a50ff7367f08cdd25db10521f3b2f405f"
CASES = "54c34d47ee3d95deaa1213f212c4979adef557bab72ac0b1ca71c4d075026ed8"
# Scores in earlier sealed suites are versioned observations. Do not
# silently re-weight earlier trials with the final, tuned scoring function.
PINS = {
    "a": "a4086a883fca3b69a365df91876b7613bbe9c79707a51ac89b2a7525a2590a31",
    "b": "d26ef4fd3a1ed6d80e575391829a36d515deb32ad731bc555f61d15775bf7ebd",
}


def pin(value):
    return sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def states(values):
    return (
        type(values) is list
        and len(values) == 7
        and all(type(x) is str and x in STATES for x in values)
    )


def preference(row):
    results = [row["old"]["states"], row["reference"]]
    # Ties preserve the prior; require the same choice under both priors.
    choices = [decide(results, row["scores"], row["baseline"], i) for i in (0, 1)]
    return "reference" if choices == [1, 1] else "wrong" if choices == [0, 0] else "tie"


def signals(row):
    hits = []
    reverse = []
    for i, (ref, old) in enumerate(zip(row["reference"], row["old"]["states"], strict=True)):
        if ref == "pass" and old in RED:
            hits.append(i)
        if old == "pass" and ref in RED:
            reverse.append(i)
    return hits, reverse


def summarize(rows):
    """Independently rebuild all fields in the replay receipt."""
    counts = Counter()
    for row in rows:
        ref, weights = row["reference"], row["scores"]
        counts["references"] += 1
        for size in (3, 5, 7):
            counts[f"green_{size}"] += int(ref[:size] == ["pass"] * size)
        for w, s in zip(weights, ref, strict=True):
            counts["reference_" + s] += 1
            k = "trusted" if w >= TRUST else "other"
            counts[k] += 1
            counts[k + "_pass"] += int(s == "pass")
        if row["old"] is None:
            continue
        old = row["old"]["states"]
        hits, reverse = signals(row)
        choice = preference(row)
        counts.update(
            old_patches=1,
            both_pass=sum(x == y == "pass" for x, y in zip(ref, old, strict=True)),
            detected=int(bool(hits)),
            trusted_detected=int(any(weights[i] >= TRUST for i in hits)),
            assertion_detected=int(any(old[i] == "assertion" for i in hits)),
            first_five_detected=int(any(i < 5 for i in hits)),
            detection_pairs=len(hits),
            reverse_pairs=len(reverse),
            reverse_patches=int(bool(reverse)),
            net_clean=int(bool(hits) and not reverse),
            preferred_reference=int(choice == "reference"),
            preferred_wrong=int(choice == "wrong"),
        )
    return dict(counts)


def historical_weights(suite, phase):
    """Replay frozen A/B weight policies; do not call the final scoring policy."""
    scripts = [p["source"] for k in ("execution", "contract", "judge") for p in suite[k]["probes"]]
    baseline = sum((suite[k]["baseline"] for k in ("execution", "contract", "judge")), [])
    again = suite["judge"]["repeat"]
    require(states(again), "missing repeated controls")
    evidence = suite["judge"]["evidence"]
    seen = set()
    weights = []
    for i, (src, state, repeat) in enumerate(zip(scripts, baseline, again, strict=True)):
        weight = 0
        if (
            src
            and state == repeat
            and state in ("pass", *RED)
            and (i not in (2, 4, 6) or state == "pass")
        ):
            shape = test_judge.fingerprint(src)
            if shape and shape not in seen:
                seen.add(shape)
                quality = test_judge._quality(src, evidence)
                if quality:
                    weight = min(
                        100, quality + {"pass": 40, "assertion": 25, "exception": 0}[state]
                    )
                    if phase == "b" and state == "assertion":
                        weight = min(weight, 55 if i in (1, 5) else 65)
                    if phase == "b" and state == "pass" and i in (2, 4, 6):
                        weight = min(100, weight + 5)
        weights.append(weight)
    return weights


def check_suite(suite, row):
    require(suite["id"] == row["id"], "unpaired case")
    if not suite["execution"]:
        require(
            not suite["contract"]
            and not suite["judge"]
            and row["baseline"] == row["reference"] == ["invalid"] * 7
            and row["scores"] == [0] * 7
            and (row["old"] is None or row["old"]["states"] == ["invalid"] * 7),
            "unbound empty suite",
        )
        return
    baseline = []
    for k, n in (("execution", 3), ("contract", 2), ("judge", 2)):
        part = suite[k]
        require(len(part["baseline"]) == len(part["probes"]) == n, "bad suite width")
        baseline.extend(part["baseline"])
        for p in part["probes"]:
            src = p["source"]
            require(
                paired.prior.digest(p["sha256"])
                and (
                    src is None
                    or type(src) is str
                    and sha256(src.encode()).hexdigest() == p["sha256"]
                ),
                "probe digest mismatch",
            )
    require(
        row["baseline"] == baseline and pin(row["scores"]) == pin(suite["judge"]["scores"]),
        "unbound scores or baseline",
    )


def check_results(doc, is_post):
    keys = {"label", "proof", "model", "manifest", "summary", "results"}
    if not is_post:
        keys.add("sealed")
    require(
        type(doc) is dict
        and set(doc) == keys
        and doc["label"] == ("post_score_only" if is_post else "pre_registered")
        and doc["manifest"] == paired.report.PIN
        and doc["model"] == paired.base.MODEL
        and paired.prior.digest(doc["proof"]),
        "incorrect calibration source",
    )
    rows = doc["results"]
    require(type(rows) is list and len(rows) == (100 if is_post else 20), "incomplete replay")
    controls = []
    patches = []
    for r in rows:
        require(
            type(r) is dict
            and set(r) == {"id", "control_sha", "scores", "baseline", "reference", "old"}
            and type(r["id"]) is str
            and r["id"]
            and paired.prior.digest(r["control_sha"]),
            "bad reference",
        )
        controls.append((r["id"], r["control_sha"]))
        require(
            states(r["baseline"])
            and states(r["reference"])
            and type(r["scores"]) is list
            and len(r["scores"]) == 7
            and all(type(w) is int and 0 <= w <= 100 for w in r["scores"]),
            "invalid verdict or weight",
        )
        old = r["old"]
        if old is None:
            continue
        require(
            type(old) is dict
            and set(old) == {"rounds", "patch_sha256", "states"}
            and states(old["states"])
            and paired.prior.digest(old["patch_sha256"])
            and type(old["rounds"]) is list
            and old["rounds"]
            and all(type(i) is int and i in (1, 2) for i in old["rounds"]),
            "bad historical patch",
        )
        patches.append((r["id"], old["rounds"], old["patch_sha256"]))
    require(
        len(set(k for k, _ in controls)) == len(rows)
        and (not is_post or pin(controls) == CONTROLS),
        "wrong case or control",
    )
    require(len(patches) == 20 and pin(patches) == PATCHES, "historical patch set mismatch")
    require(pin(doc["summary"]) == pin(summarize(rows)), "summary mismatch")
    return controls


def validate(a, b, post, scores):
    require(type(scores) is list and len(scores) == 1, "expected one public first run")
    batch = scores[0]
    controls = check_results(post, True)
    require(post["proof"] == batch["report_sha256"], "post-score proof mismatch")
    # All seven weights and the actual selected candidate must agree with the
    # first-run evaluator. The archive itself is audited by the comparison CLI.
    paired.validate_new(batch, set(), set(), set())
    require(
        [(r["id"], r["control_sha"]) for r in batch["results"]] == controls,
        "different scored batch",
    )
    for s, r in zip(batch["results"], post["results"], strict=True):
        check_suite(s, r)
    matched = [(r["id"], r["control_sha"]) for r in post["results"] if r["old"] is not None]
    for k, doc in (("a", a), ("b", b)):
        require(check_results(doc, False) == matched, "unpaired historic corpus")
        sealed = doc["sealed"]
        require(
            type(sealed) is list and len(sealed) == 20 and pin(sealed) == doc["proof"],
            "invalid seal",
        )
        require(pin([(r["id"], r["sha256"]) for r in sealed]) == CASES, "wrong source")
        for s, r in zip(sealed, doc["results"], strict=True):
            check_suite(s, r)
        require(pin(doc) == PINS[k], "changed historical replay " + k)
        for s, r in zip(sealed, doc["results"], strict=True):
            require(historical_weights(s, k) == r["scores"], "historical scoring mismatch")
    require(len({a["proof"], b["proof"], post["proof"]}) == 3, "duplicate proof")


def buckets(rows):
    """Script-level denominators include abstentions and failed execution."""

    def empty():
        return Counter(
            total=0,
            passed=0,
            red=0,
            unknown=0,
            trusted=0,
            trusted_red=0,
            trusted_unknown=0,
            trusted_pass=0,
            hits=0,
            reverse=0,
        )

    bands = {k: empty() for k in BANDS}
    slots = {k: empty() for k in NAMES}
    for r in rows:
        hits, reverse = signals(r) if r["old"] else ((), ())
        for i, (w, s) in enumerate(zip(r["scores"], r["reference"], strict=True)):
            band = (w > 0) + (w >= TRUST) + (w >= 80)
            for bucket in (bands[BANDS[band]], slots[NAMES[i]]):
                bucket["total"] += 1
                bucket["hits"] += int(i in hits)
                bucket["reverse"] += int(i in reverse)
                bucket["passed"] += int(s == "pass")
                bucket["red"] += int(s in RED)
                bucket["unknown"] += int(s in ("error", "invalid"))
                if w >= TRUST:
                    bucket["trusted"] += 1
                    bucket["trusted_pass"] += int(s == "pass")
                    bucket["trusted_red"] += int(s in RED)
                    bucket["trusted_unknown"] += int(s in ("error", "invalid"))
    for b in (*bands.values(), *slots.values()):
        require(
            b["total"] == b["passed"] + b["red"] + b["unknown"]
            and b["trusted"] == b["trusted_pass"] + b["trusted_red"] + b["trusted_unknown"],
            "partition error",
        )
    return dict(bands=bands, channels=slots)


def outcome(r):
    hit, rev = signals(r) if r["old"] else ([], [])
    return dict(
        baseline=r["baseline"],
        reference=r["reference"],
        scores=r["scores"],
        historical=r["old"]["states"] if r["old"] else None,
        hits=[i + 1 for i in hit],
        reverse=[i + 1 for i in rev],
        high_errors=[
            i + 1
            for i, (w, s) in enumerate(zip(r["scores"], r["reference"], strict=True))
            if w >= TRUST and s in RED
        ],
        preference=preference(r) if r["old"] else None,
    )


def build(a, b, post, scores):
    validate(a, b, post, scores)
    history = {k: {r["id"]: r for r in doc["results"]} for k, doc in (("a", a), ("b", b))}
    trials = {}
    for k, doc in (("a", a), ("b", b), ("post", post)):
        cohort = [r for r in doc["results"] if r["old"]]
        trials[k] = dict(
            proof=doc["proof"],
            fingerprint=pin(doc),
            summary=doc["summary"],
            matched=summarize(cohort),
            **buckets(doc["results"]),
        )
    results = []
    for r in post["results"]:
        old = r["old"]
        pair = {k: outcome(rows[r["id"]]) for k, rows in history.items()} if old else {}
        results.append(
            dict(
                id=r["id"],
                control_sha=r["control_sha"],
                patch_sha256=old["patch_sha256"] if old else None,
                rounds=old["rounds"] if old else [],
                trials=dict(**pair, post=outcome(r)),
            )
        )
    return dict(
        version="1.1.64",
        model=post["model"],
        manifest=post["manifest"],
        threshold=TRUST,
        channel_order=list(NAMES),
        channel_index_base=1,
        trials=trials,
        results=results,
    )


def frac(n, d):
    return f"{n}/{d} · {n / d:.1%}" if d else "—"


def table(headers, body, cls=""):
    heads = "".join(f"<th scope='col'>{escape(x)}</th>" for x in headers)
    return f'<div class="scroll"><table class="{cls}"><thead><tr>{heads}</tr></thead><tbody>{body}</tbody></table></div>'


def stage_table(trials):
    lines = []
    for k, title in RUNS.items():
        m = trials[k]["matched"]
        values = (
            frac(m["detected"], m["old_patches"]),
            m["trusted_detected"],
            m["assertion_detected"],
            m["first_five_detected"],
            m["reverse_patches"],
            m["net_clean"],
            m["preferred_reference"],
            m["preferred_wrong"],
            m["old_patches"] - m["preferred_reference"] - m["preferred_wrong"],
        )
        cells = "".join(f"<td>{v}</td>" for v in values)
        lines.append(f"<tr><th>{title}</th>{cells}</tr>")
    return table(
        [
            "轮次",
            "检出 / 20",
            "高分检出",
            "断言检出",
            "前五项检出",
            "反向",
            "纯检出",
            "偏向参考",
            "偏向错误",
            "无偏好",
        ],
        "".join(lines),
        "stages",
    )


def breakdown(buckets, label):
    lines = []
    for name, b in buckets.items():
        width = round(100 * b["passed"] / max(1, b["total"]), 2)
        cells = (
            b["total"],
            frac(b["passed"], b["total"]),
            b["red"],
            b["unknown"],
            b["trusted"],
            frac(b["trusted_red"], b["trusted"]),
            b["trusted_unknown"],
            b["hits"],
            b["reverse"],
        )
        body = "".join(f"<td>{v}</td>" for v in cells)
        lines.append(
            f"""<tr><th>{escape(name)}<span class="bar"><i style="width:{width}%"></i></span></th>{body}</tr>"""
        )
    return table(
        [
            label,
            "检查数",
            "参考通过 / 全部",
            "红",
            "不可判",
            "高分数",
            "高分红 / 高分",
            "高分不可判",
            "命中对",
            "反向对",
        ],
        "".join(lines),
    )


def compact(r):
    marks = []
    if r["hits"]:
        marks.append(f'<b class="hit">命中 {len(r["hits"])}</b>')
    if r["reverse"]:
        marks.append(f'<b class="rev">反向 {len(r["reverse"])}</b>')
    if r["high_errors"]:
        marks.append(f'<b class="bad">高分红 {len(r["high_errors"])}</b>')
    return "".join(marks) or ("未检出" if r["historical"] else "无高分红")


def trial_line(name, r):
    cells = []
    for i, (s, w) in enumerate(zip(r["reference"], r["scores"], strict=True), 1):
        old = r["historical"][i - 1] if r["historical"] else None
        mark = "hit" if i in r["hits"] else "rev" if i in r["reverse"] else ""
        badge = "bad" if i in r["high_errors"] else ""
        hint = f"{NAMES[i - 1]}｜原版 {LABELS[r['baseline'][i - 1]]}｜参考 {LABELS[s]}｜历史 {LABELS.get(old, '无样本')}｜权重 {w}"
        cells.append(f"""<td class="{mark}" title="{hint}"><span class="{s}">{SYMBOLS[s]}</span> /
            <span class="{old or "empty"}">{SYMBOLS.get(old, "–")}</span><small class="{badge}">{w} 分</small></td>""")
    return f"""<tr><th>{RUNS[name]}<small>{PREF.get(r["preference"], "无旧补丁")}</small></th>{"".join(cells)}</tr>"""


def card(row):
    trials = row["trials"]
    legacy = bool(row["patch_sha256"])
    flags = []
    badges = []
    for k, r in trials.items():
        if r["hits"]:
            flags.append(k + "-hit")
        if r["reverse"]:
            flags.append(k + "-rev")
        if r["high_errors"]:
            flags.append(k + "-bad")
        if r["preference"] == "wrong":
            flags.append(k + "-wrong")
        badges.append(f"<span>{RUNS[k]} · {compact(r)}</span>")
    lines = "".join(trial_line(k, r) for k, r in trials.items())
    evidence = f"<p>参考摘要 <code>{row['control_sha']}</code></p>"
    if legacy:
        rounds = "、".join(map(str, row["rounds"]))
        evidence += f"<p>历史补丁 · 任务内第 {rounds} 轮 <code>{row['patch_sha256']}</code></p>"
    return f"""<details class="case" data-old="{int(legacy)}" data-flags="{" ".join(flags)}">
    <summary><strong>{escape(row["id"])}</strong><div class="marks">{"".join(badges)}</div></summary>
    {table(["参考 / 旧", *NAMES], lines, "matrix")}{evidence}</details>"""


STYLE = """
:root{--ink:#102b35;--paper:#f3f6f5;--grey:#526973;--line:#d5e1e0;--green:#006a56;--red:#9f3921;--amber:#874f07}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:15px/1.7 system-ui,"Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1230px;margin:auto;padding:25px}header,nav,.toolbar,.marks,.kickers{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
header{justify-content:space-between;margin:0 0 22px}a{text-decoration:none;color:var(--green);font-weight:650}
h1,h2,h3,p{margin:0 0 .7em}h1{font-size:clamp(27px,4vw,42px);letter-spacing:-1px;line-height:1.23}h2{font-size:23px}h3{font-size:18px}p{color:var(--grey)}
section,.hero{padding:clamp(14px,2.2vw,27px);background:white;border:1px solid var(--line);border-radius:18px;margin:16px 0}
.hero{background:#102f39;color:white;border:none}.hero p{color:#cfe4e4;max-width:85ch}.kickers,.brand{letter-spacing:1.2px;font-size:12px;font-weight:750}.kickers{color:#a9d9ce;margin-bottom:14px}
.cards{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin:18px 0 0}
.metric{border-radius:13px;border:1px solid #54727a;background:#193e48;padding:17px}.metric b{font-size:clamp(22px,3.1vw,32px);display:block;color:#91ebcd}.metric small{color:#d1e3e6}
.scroll{overflow:auto;margin:13px 0 19px;border-radius:10px;border:1px solid var(--line)}
table{width:100%;border-collapse:collapse;white-space:nowrap;font-size:14px}
td,th{text-align:right;padding:10px 11px;border-bottom:1px solid var(--line)}
thead th{background:#edf3f4;color:#415b65;font-size:13px}tbody tr:last-child>*{border-bottom:none}
tr>:first-child{text-align:left;position:sticky;left:0;background:white;z-index:1}
thead tr>:first-child{background:#edf3f4}tbody tr:hover>*{background:#f0f8f5}
.bar{display:block;width:72px;height:4px;background:var(--line);border-radius:8px}.bar i{background:var(--green);height:4px;display:block}
.toolbar{padding:9px 0;margin-bottom:12px}.toolbar>*{border:1px solid #b9cbce;border-radius:8px;padding:9px 11px;min-width:0;font:inherit;color:inherit;background:white}
.toolbar input{flex:auto}.toolbar button{background:#113b40;color:white;cursor:pointer}.toolbar output{border:none}
.case{border-top:1px solid var(--line);padding:13px 0}.case summary{cursor:pointer;overflow-wrap:anywhere}.marks{font-size:13px;color:var(--grey);margin-top:5px}
.marks b,.matrix small{margin:2px 3px;padding:2px 6px;border-radius:6px}.matrix small{display:block;color:var(--grey)}
.matrix th,.matrix td{text-align:center}.matrix td{min-width:80px}
.hit,.matrix tr:hover>.hit{background:#ddf6eb;color:var(--green)}.rev,.matrix tr:hover>.rev{background:#ffdfd4;color:var(--red)}
.bad,.matrix .bad{background:#ffebc2;color:var(--amber)}.pass{color:var(--green);font-weight:700}.assertion,.exception{color:var(--red);font-weight:700}
.invalid,.error,.empty{color:var(--grey)}code{font-size:12px;overflow-wrap:anywhere}#empty{color:var(--red)}
[hidden]{display:none!important}summary:focus-visible,input:focus-visible,select:focus-visible,button:focus-visible{outline:3px solid #208577}
@media(max-width:740px){main{padding:11px}.cards{grid-template-columns:1fr}.metric{padding:12px}.toolbar>*{max-width:100%}nav{font-size:13px}h2{font-size:20px}td,th{padding:8px}header{margin:8px 3px}.marks{gap:6px}}
@media print{.toolbar,nav{display:none}.scroll{overflow:visible}td,th{font-size:10px;padding:4px}}
"""
SCRIPT = """
const $=id=>document.getElementById(id), all=Array.from(document.querySelectorAll('.case'));
function filter(){
  const q=$('query').value.trim().toLowerCase(), group=$('scope').value, kind=$('flag').value;
  const marker=$('phase').value+'-'+kind;
  let n=0;
  for(const el of all){
    el.hidden=Boolean((group&&el.dataset.old!==group)||(kind&&!el.dataset.flags.split(' ').includes(marker))
       || !el.querySelector('strong').textContent.toLowerCase().includes(q));
    if(!el.hidden)n++;
  }
  $('count').textContent='显示 '+n+' / 100 题'; $('empty').hidden=n!==0;
}
for(const id of ['scope','phase','flag','query'])$(id).addEventListener('input',filter);
$('reset').addEventListener('click',()=>{
  for(const id of ['scope','flag','query'])$(id).value='';
  $('phase').value='post'; filter();
});
filter()
"""


def render(data):
    trials = data["trials"]
    post = trials["post"]
    m = post["summary"]
    matched = post["matched"]
    red = sum(b["trusted_red"] for b in post["channels"].values())
    cards = (
        (
            "正式 · 历史错误补丁检出",
            frac(m["detected"], m["old_patches"]),
            f"纯检出 {m['net_clean']} 份，反向 {m['reverse_patches']} 份",
        ),
        (
            "正式 · 高分检查在参考修复上通过",
            frac(m["trusted_pass"], m["trusted"]),
            f"高分红 {red} 条，另有 {m['trusted'] - m['trusted_pass'] - red} 条不可判",
        ),
        (
            "正式 · 参考修复七项全绿",
            frac(m["green_7"], m["references"]),
            f"前三项全绿 {m['green_3']} 题，前五项全绿 {m['green_5']} 题",
        ),
    )
    metrics = "".join(
        f'<div class="metric">{name}<b>{value}</b><small>{hint}</small></div>'
        for name, value, hint in cards
    )
    stages = stage_table(trials)
    bands = breakdown(post["bands"], "权重")
    channels = breakdown(post["channels"], "检查通道")
    articles = "".join(
        card(row) for row in sorted(data["results"], key=lambda r: r["patch_sha256"] is None)
    )
    proofs = "".join(f"<p>{RUNS[k]}　<code>{t['proof']}</code></p>" for k, t in trials.items())
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>RepoMind · 独立测试校准 · 1.1.64</title><style>{STYLE}</style></head><body><main>
<header><div class="brand">R/　REPOMIND　1.1.64</div><nav><a href="#pair">配对复测</a><a href="#trust">可信度</a><a href="#channels">通道</a><a href="#cases">逐题</a><a href="#limits">口径</a></nav></header>
<div class="hero"><div class="kickers">TEST CALIBRATION　/　{escape(data["model"])}</div>
<h1>自生成测试能识别错误补丁吗？</h1>
<p>将同一套检查分别用在参考修复和已知错误实现上。只有参考通过、错误实现触发断言或异常，才算识别出差异。以下是正式评分结束后的独立复测，不是解题成功率。</p>
<div class="cards">{metrics}</div></div>
<section id="pair"><h2>20 份历史错误补丁 · 三次配对回放</h2>
<p>调参 A、B 和正式复测使用相同的 20 份补丁。每轮单独计数，不合并为 60 份。A、B 用于调参，正式版仍是同题重测，不是盲测。</p>
{stages}
<p>命中至少一个通道即检出。反向指参考红、旧补丁通过；两者可能同时出现。纯检出会排除出现反向的补丁。断言检出不含仅触发异常的情况。高分检出要求命中通道权重至少 {TRUST}。</p>
<p>裁判先保护可信的既有行为，再比较修复。分别用两种初始排序重放，两次都选同一实现才记偏好。正式复测在这 20 题中共有 {matched["detection_pairs"]} 个命中对，{matched["reverse_pairs"]} 个反向对；通道对数与补丁数不能混用。</p></section>
<section id="trust"><h2>正式 100 题 · 700 项检查的可信度</h2>
<p>权重是排序依据，不是正确概率。分母包含无效及执行错误。高分红指权重至少 {TRUST}，但在参考修复上触发断言或异常；这是待复核的冲突，并非断定参考修复错误。</p>
{bands}
<p>绿色条表示参考通过率。不可判单列，既不算通过，也不记作红。只有 20 题有历史错误补丁，最后两列限于这 20 题。</p></section>
<section id="channels"><h2>按检查通道复核</h2>
<p>每个通道有 100 个参考结果。比较参考通过、高分红和反向数，避免只按捕获错误的数量判断测试质量。</p>{channels}</section>
<section id="cases"><h2>逐题证据 · 先列 20 道配对题</h2>
<p>展开后每格按「参考 / 旧补丁」排列，下方为权重。✓ 通过，断 断言失败，异 异常，缺 无效，错 执行错误，– 无历史补丁。<b class="hit">绿底命中</b>　<b class="rev">红底反向</b>　<b class="bad">黄底高分红</b></p>
<div class="toolbar"><input id="query" type="search" aria-label="按题号筛选" placeholder="搜索仓库或题号">
<select id="scope" aria-label="样本范围"><option value="">全部 100 题</option><option value="1">配对 20 题</option><option value="0">仅参考 80 题</option></select>
<select id="phase" aria-label="信号轮次"><option value="post">正式复测</option><option value="a">调参 A</option><option value="b">调参 B</option></select>
<select id="flag" aria-label="按轮次筛选信号"><option value="">不限信号</option><option value="hit">有命中</option><option value="rev">有反向</option><option value="bad">有高分红</option><option value="wrong">偏向错误</option></select>
<button id="reset">重置</button><output id="count" aria-live="polite"></output></div>
<p hidden id="empty">没有匹配的题目。</p>{articles}</section>
<section id="limits"><h2>核验范围与限制</h2>
<p>只核对离线回执、封存检查、补丁身份和评分关系，不执行脚本。A 与 B 使用各自封存的历史权重，不套用后来调整的权重。正式检查与同版首轮公开报告绑定。回放结果独立，不能回填补丁得分或修改交付率。</p>
<p>参考修复通过检查并不证明检查有效，旧补丁未被识别也不说明它正确。同一仓库、问题和通道的结果可能相关，不能当作独立样本推断泛化率。</p>
<details><summary>查看来源摘要</summary><p>清单　<code>{data["manifest"]}</code></p>{proofs}</details></section></main>
<script>{SCRIPT}</script></body></html>"""


def publish(a, b, post, out):
    scores = post.with_name("RepoMind-v1.1.64-Sol100.json")
    sources = {p.resolve() for p in (a, b, post, scores)}
    targets = {ext: Path(str(out) + ext) for ext in (".json", ".html")}
    require(
        len(sources) == 4
        and all(
            p.resolve() not in sources and not p.is_symlink() and not p.is_dir()
            for p in targets.values()
        ),
        "unsafe calibration output",
    )
    try:
        data = build(*(paired.prior.read(path) for path in (a, b, post, scores)))
        content = {".json": paired.base.encode(data), ".html": render(data).encode("utf8")}
    except (KeyError, IndexError, TypeError, AttributeError, OverflowError) as exc:
        raise ValueError("invalid calibration input") from exc
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as folder:
        staged = Path(folder) / "report"
        for ext, payload in content.items():
            staged.with_suffix(ext).write_bytes(payload)
        for ext, target in targets.items():
            os.replace(staged.with_suffix(ext), target)
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("a", type=Path, help="PreCalibration JSON")
    parser.add_argument("b", type=Path, help="CalibrationB JSON")
    parser.add_argument(
        "post", type=Path, help="Calibration JSON next to the official .64 Sol100 JSON"
    )
    parser.add_argument("--out", type=Path, required=True, help="output prefix")
    try:
        report = publish(**vars(parser.parse_args()))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    for key, trial in report["trials"].items():
        print(key, trial["summary"])
