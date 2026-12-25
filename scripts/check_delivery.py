"""Offline production asset gate for this project's Vite output, not a general JS parser."""

from __future__ import annotations

import argparse
import gzip
import json
import re
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS_LIMIT = 450_000
GZIP_LIMIT = 142_000
TOTAL_LIMIT = 550_000
ASSET = r"[A-Za-z0-9_-]+-[A-Za-z0-9_-]{8}"
STATIC = re.compile(r"""(?:\bfrom|\bimport)\s*["'`]\./(""" + ASSET + r"""\.js)["'`]""")
DEFERRED = re.compile(r"""\bimport\(\s*["'`]\./(""" + ASSET + r"""\.js)["'`]\s*\)""")
PANELS = ("InsightsView", "InboxView", "DecisionLab", "CompareView", "SearchBox", "ProposalReport")


class Shell(HTMLParser):
    def __init__(self):
        super().__init__()
        self.js = set()
        self.css = set()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "script":
            url = a.get("src")
        elif tag == "link" and a.get("rel") in ("modulepreload", "stylesheet", "preload"):
            url = a.get("href")
        else:
            return
        if not url or not re.fullmatch(r"/assets/" + ASSET + r"\.(js|css)", url):
            raise ValueError("Unexpected entry reference")
        (self.js if url.endswith(".js") else self.css).add(url.removeprefix("/assets/"))


def inspect_dist(dist: Path, exercises: dict) -> dict:
    shell = Shell()
    shell.feed((dist / "index.html").read_text("utf8"))
    shell.close()
    if not shell.js or not shell.css:
        raise ValueError("Missing application entry")
    files = {
        p.name: p.read_bytes() for p in (dist / "assets").iterdir() if p.suffix in (".js", ".css")
    }
    if any(not re.fullmatch(ASSET + r"\.(js|css)", p) or not raw for p, raw in files.items()):
        raise ValueError("Empty or unversioned asset")
    if shell.css - files.keys():
        raise ValueError("Missing entry stylesheet")

    def closure(include_lazy):
        pending = list(shell.js)
        seen = set()
        while pending:
            name = pending.pop()
            if name not in files:
                raise ValueError(f"Missing chunk: {name}")
            if name in seen:
                continue
            seen.add(name)
            code = files[name].decode("utf8")
            pending.extend(STATIC.findall(code))
            if include_lazy:
                pending.extend(DEFERRED.findall(code))
        return seen

    initial = closure(False)
    all_js = closure(True)
    if all_js != {name for name in files if name.endswith(".js")}:
        raise ValueError("Unreachable JS chunk")
    styles = set(shell.css)
    for name in all_js:
        styles.update(re.findall(r"assets/(" + ASSET + r"\.css)", files[name].decode("utf8")))
    if styles != {name for name in files if name.endswith(".css")}:
        raise ValueError("Missing or unreachable stylesheet")
    deferred = all_js - initial
    panels = {}
    for panel in PANELS:
        matches = [name for name in deferred if name.startswith(panel + "-")]
        if len(matches) != 1:
            raise ValueError(f"Expected one deferred chunk for {panel}")
        panels[panel] = matches[0]
    digests = {choice["patch_sha256"] for case in exercises["cases"] for choice in case["choices"]}
    if len(digests) != 10 or any(not re.fullmatch("[a-f0-9]{64}", d) for d in digests):
        raise ValueError("Invalid exercise checksums")
    for digest in digests:
        if digest.encode() not in files[panels["DecisionLab"]] or any(
            digest.encode() in files[p] for p in initial
        ):
            raise ValueError("Exercise data missing or loaded at startup")
    raw = sum(len(files[n]) for n in initial)
    gzip9 = sum(len(gzip.compress(files[n], compresslevel=9, mtime=0)) for n in initial)
    total = sum(len(files[n]) for n in all_js)
    if raw > JS_LIMIT or gzip9 > GZIP_LIMIT or total > TOTAL_LIMIT:
        raise ValueError(f"JS budget exceeded: initial={raw}, gzip9={gzip9}, total={total}")
    return dict(
        initial=sorted(initial),
        deferred=sorted(deferred),
        js=raw,
        gzip9=gzip9,
        total_js=total,
        css=sum(len(files[n]) for n in shell.css),
    )


def check():
    return inspect_dist(
        ROOT / "web/dist", json.loads((ROOT / "web/src/decision-lab.json").read_text("utf8"))
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    result = check()
    if parser.parse_args().json:
        print(json.dumps(result, indent=2))
    else:
        print(
            f"Startup JS {result['js']} B, gzip-9 {result['gzip9']} B, total JS {result['total_js']} B. {len(result['deferred'])} deferred chunks."
        )
