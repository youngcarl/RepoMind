"""Pinned public Python issues. No repository code ever executes on the host."""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "api"), str(ROOT / "scripts")]
import oss_sandbox as original  # noqa:E402
from repomind import indexer, large_repo  # noqa:E402

B = ROOT / ".local/oss50"
sha = original.sha
check = original.check
MODEL = "gpt-6.2-sol"
IMAGE = "docker.m.daocloud.io/library/python:3.12-slim-bookworm"


def atomic(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(
            value
            if isinstance(value, bytes)
            else (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()
        )
    os.replace(tmp.name, path)


def safe(path):
    p = PurePosixPath(path)
    check(
        bool(path)
        and not p.is_absolute()
        and str(p) == path
        and ".." not in p.parts
        and not any(x.lower() in {".git", ".hg", ".svn"} for x in p.parts)
        and re.fullmatch(r"[a-zA-Z0-9_./ +@-]+", path) is not None,
        "invalid_path",
    )
    return path


def source(case):
    check(re.fullmatch(r"[\w-]+", case["id"]), "id")
    area = B / "cases" / case["id"]
    z = area / "base.zip"
    check(sha(z.read_bytes()) == case["sha256"], "bad_baseline")
    return area, z


def patched(src, diff):
    entries = re.findall(r"^diff --git a/(.*?) b/(.*?)\r?$", diff, re.M)
    check(0 < len(entries) <= 18 and all(a == b for a, b in entries), "unsupported_paths")
    names = {safe(a) for a, b in entries}
    with zipfile.ZipFile(src) as z, tempfile.TemporaryDirectory(dir=B) as tmp:
        base = Path(tmp)
        root = z.namelist()[0].partition("/")[0] + "/"
        paths = set(z.namelist())
        for n in names:
            if root + n in paths:
                p = base / n
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(z.read(root + n))
        env = {
            **original.child_env(),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CEILING_DIRECTORIES": str(B),
        }
        r = subprocess.run(
            ["git", "-c", "core.autocrlf=false", "apply", "--whitespace=nowarn", "--recount", "-"],
            input=diff.encode(),
            capture_output=True,
            cwd=tmp,
            env=env,
            timeout=20,
        )
        check(r.returncode == 0, "fixture_apply:" + r.stderr.decode("utf8", "replace")[:180])
        check(
            {p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_file()} == names,
            "patch_scope",
        )
        return {n: (base / n).read_bytes().decode() for n in sorted(names)}


BOOT = r"""
import os,sys,json,zipfile,pathlib,subprocess,tempfile
p=pathlib.Path
d=json.load(sys.stdin)
base=p('/tmp/repo')
base.mkdir()
with zipfile.ZipFile('/src.zip') as z:
    prefix=z.namelist()[0].split('/')[0]+'/'
    for i in z.infolist():
        if not i.filename.startswith(prefix) or i.is_dir():continue
        rel=i.filename[len(prefix):]
        if rel.startswith('/') or '..' in p(rel).parts:raise ValueError('path')
        dst=base/rel
        dst.parent.mkdir(parents=True,exist_ok=True)
        dst.write_bytes(z.read(i))
for name,body in d['files'].items():
    if name.startswith('/') or '..' in p(name).parts:raise ValueError('path')
    dst=base/name
    dst.parent.mkdir(parents=True,exist_ok=True)
    dst.write_text(body,'utf8')
for whl in sorted(p('/wheels').glob('*.whl')):
    with zipfile.ZipFile(whl) as z:z.extractall('/tmp/deps')
os.environ.update(PYTEST_DISABLE_PLUGIN_AUTOLOAD='1',HOME='/tmp',LANG='C.UTF-8',TZ='UTC')
with tempfile.TemporaryFile() as out:
    proc=subprocess.run([sys.executable,'-I','-B','-c',d['command']],cwd=base,
        stdout=out,stderr=out,timeout=65)
    out.seek(max(out.tell()-3400,0))
    tail=out.read().decode('utf8','replace')
    rec=p('/tmp/outcome.json')
    print(json.dumps(dict(code=proc.returncode,tail=tail,items=json.loads(rec.read_text()) if rec.is_file() else {})))
"""
START = r"""
import sys,os,json,pathlib
sys.path[:0]=[os.getcwd()+'/src',os.getcwd(),'/tmp/deps']
"""
PYTEST = r"""
import pytest
class Capture:
    def __init__(self):self.rows={}
    def pytest_runtest_logreport(self,report):
        if report.when=='call' or not report.passed:
            self.rows[report.nodeid] = report.outcome if report.when=='call' else 'error'
capture=Capture()
code=pytest.main(['-q','-o','addopts=','-p','no:cacheprovider','--disable-warnings','--tb=short',*nodes],plugins=[capture])
pathlib.Path('/tmp/outcome.json').write_text(json.dumps(capture.rows))
raise SystemExit(int(code))
"""


def dependencies(group):
    check(re.fullmatch(r"[\w.-]+", group) and not group.startswith("."), "wheels")
    folder = B / "wheels" / group
    wheels = {f.name: sha(f.read_bytes()) for f in sorted(folder.glob("*.whl"))}
    check(wheels, "no_wheels")
    return folder, wheels


def execute(c, overlay):
    _, src = source(c)
    folder, whls = dependencies(c["group"])
    check(whls == c["wheels"], "changed_wheels")
    nodes = c["fail"] + c["keep"]
    check(set(c["test_files"]).isdisjoint(overlay), "test_modified")
    files = {safe(k): v for k, v in {**c["test_files"], **overlay}.items()}
    command = START + "\n" + c["bootstrap"] + "\nnodes=" + repr(nodes) + "\n" + PYTEST
    image = os.getenv("REPOMIND_TEST_IMAGE", IMAGE)
    check(bool(re.fullmatch(r"[\w./:@-]+", image)), "image")
    name = "rm-oss50-" + secrets.token_hex(6)
    args = [
        "docker",
        "run",
        "--name",
        name,
        "--rm",
        "-i",
        "--pull=never",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=64",
        "--cpus=1",
        "--memory=896m",
        "--user=65534:65534",
        "--tmpfs=/tmp:rw,noexec,nosuid,size=512m,mode=1777",
        "-v",
        str(src) + ":/src.zip:ro",
        "-v",
        str(folder) + ":/wheels:ro",
        image,
        "python",
        "-I",
        "-B",
        "-c",
        BOOT,
    ]
    try:
        r = subprocess.run(
            args,
            env=original.child_env(),
            input=json.dumps(dict(command=command, files=files)).encode(),
            capture_output=True,
            timeout=95,
        )
    except subprocess.TimeoutExpired:
        subprocess.run(
            ["docker", "rm", "-f", name], env=original.child_env(), capture_output=True, timeout=15
        )
        raise RuntimeError("timeout") from None
    if r.returncode:
        raise RuntimeError("container:" + r.stderr.decode("utf8", "replace")[-400:])
    return json.loads(r.stdout)


def verdict(c, outcome, *, baseline=False):
    rows = outcome["items"]
    want = {k: ("failed" if baseline else "passed") for k in c["fail"]}
    want.update({k: "passed" for k in c["keep"]})
    # An interrupted pytest, missing node, setup error or skip is not a behavioral verdict.
    if (
        type(outcome["code"]) is not int
        or outcome["code"] not in (0, 1)
        or rows.keys() != want.keys()
        or any(v not in ("passed", "failed") for v in rows.values())
        or outcome["code"] != int("failed" in rows.values())
    ):
        raise RuntimeError("unavailable")
    if outcome["code"] != int(baseline) or rows != want:
        raise RuntimeError(
            "upstream" if any(rows.get(n) != "passed" for n in c["keep"]) else "independent"
        )
    return dict(independent=True, native=len(rows), outcomes=rows)


def test(case, overlay):
    result = verdict(case, execute(case, overlay), baseline=not overlay)
    return dict(rejected=True, outcomes=result["outcomes"]) if not overlay else result


def prepare(row, group, fail, keep, bootstrap="", extras=None, question=None):
    key = row["instance_id"]
    check(bool(re.fullmatch(r"[\w-]+", key)), "id")
    scope = B / "cases" / key
    src = scope / "base.zip"
    check(fail and keep and len(set(fail + keep)) == len(fail + keep), "expected_nodes")
    check(all(not q.startswith("-") and "::" in q for q in fail + keep), "test_node")
    with zipfile.ZipFile(src) as z:
        check(z.namelist()[0].split("/")[0].endswith(row["base_commit"]), "commit")
        check(
            len(z.namelist()) <= 50000 and sum(i.file_size for i in z.infolist()) < 384 * 1024**2,
            "zip_limits",
        )
    expected = patched(src, row["patch"])
    check(len(expected) == 1, "single_file")
    path = next(iter(expected))
    tests = {**patched(src, row["test_patch"]), **(extras or {})}
    check(
        path not in tests and path.endswith(".py") and indexer.is_safe_path(path), "implementation"
    )
    prompt = (question or row["problem_statement"]).strip()
    check(5 <= len(prompt) <= 1300, "prompt_length")
    check(not indexer.is_sensitive(prompt), "sensitive_prompt")
    with zipfile.ZipFile(src) as z:
        raw = z.read(z.namelist()[0].split("/")[0] + "/" + path)
        check(
            len(raw) <= indexer.MAX_FILE_BYTES
            and large_repo.mask_comments(raw.decode("utf-8-sig")) is not None,
            "file_limit",
        )
    c = dict(
        id=key,
        project=row["repo"],
        revision=row["base_commit"],
        issue="https://github.com/" + row["repo"] + "/pull/" + key.split("-")[-1],
        question=prompt,
        target=path,
        sha256=sha(src.read_bytes()),
        group=group,
        wheels=dependencies(group)[1],
        test_files=tests,
        bootstrap=bootstrap,
        fail=fail,
        keep=keep,
        test_patch_sha=sha(row["test_patch"].encode()),
        control_sha=sha(row["patch"].encode()),
    )
    for label, overlay in [("baseline", {}), ("reference", expected)]:
        out = execute(c, overlay)
        try:
            c[label] = verdict(c, out, baseline=not overlay)
        except RuntimeError:
            raise RuntimeError(
                label + ":" + str(out["items"])[:500] + ":" + out["tail"][-1450:]
            ) from None
    atomic(scope / "case.json", c)
    return c


def full_overlay(case, files, patch):
    from repomind import materialize, sandbox

    changed = sandbox.changed_paths(patch)
    check(
        len(changed) == 1
        and changed[0].endswith(".py")
        and not re.search(r"(^|/)(tests?|testing|docs?|conftest|test_)(?:[/_.]|$)", changed[0])
        and changed[0] not in case["test_files"],
        "scope",
    )
    path = safe(changed[0])
    head = materialize.apply_patch(files, patch)
    check(all(row["status"] == "passed" for row in sandbox.verify(files, head)[:3]), "scope")
    with zipfile.ZipFile(source(case)[1]) as z:
        raw = z.read(z.namelist()[0].split("/")[0] + "/" + path).decode("utf-8-sig")
    check(large_repo.mask_comments(raw) == files[path], "checkout_mismatch")
    try:
        overlay = original.apply({path: raw}, patch, changed)
    except RuntimeError as e:
        if str(e) == "git_apply":
            raise RuntimeError("scope") from None
        raise
    check(original.matches_checkout(raw, files[path], head[path], overlay[path]), "scope")
    return overlay
