"""Offline executable checks for pinned public checkouts only. No server configuration switch."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import subprocess
import tempfile
import zipfile
from pathlib import Path

from repomind import large_repo, materialize, sandbox

ROOT = Path(__file__).resolve().parents[1]
SUITE = ROOT / "scripts/oss_cases"
CACHE = ROOT / ".local/oss-bench"
CASES = json.loads((SUITE / "cases.json").read_text("utf8"))
AREAS = {"django/django": "django", "python/cpython": "cpython", "pytest-dev/pytest": "third"}
NATIVE = dict(slug=1, duration=12, wrap=62, month=36, decimal=20, mapping=20)
ERRORS = dict(
    slug="AssertionError",
    duration="AssertionError",
    wrap="AssertionError",
    month="IndexError",
    decimal="FloatOperation",
    mapping="AssertionError",
)


def check(test, code):
    if not test:
        raise RuntimeError(code)


def sha(b):
    return hashlib.sha256(b).hexdigest()


def source(case):
    check(case in CASES, "unpinned_case")
    area = CACHE / AREAS[case["project"]]
    z = area / "base.zip"
    check(sha(z.read_bytes()) == case["sha256"], "baseline_digest")
    return area, z


def child_env():
    permitted = {
        "PATH",
        "HOME",
        "USERPROFILE",
        "SYSTEMROOT",
        "TEMP",
        "TMP",
        "LOCALAPPDATA",
        "APPDATA",
        "PROGRAMFILES",
        "PROGRAMDATA",
        "COMSPEC",
        "DOCKER_CONFIG",
    }
    return {k: v for k, v in os.environ.items() if k.upper() in permitted}


def apply(files, patch, paths):
    """Double check against Git, outside any enclosing repository. Only known paths may change."""
    # Standalone Sol50 fixture bundles do not include the previous six-case cache.
    CACHE.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
        root = Path(tmp)
        for name in paths:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(files[name].encode())
        env = {
            **child_env(),
            "GIT_CEILING_DIRECTORIES": str(root.parent),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
        }
        for option in (["--check"], []):
            p = subprocess.run(
                ["git", "-c", "core.autocrlf=false", "apply", "--whitespace=nowarn", *option, "-"],
                cwd=root,
                env=env,
                input=patch.encode(),
                capture_output=True,
                timeout=20,
            )
            check(p.returncode == 0, "git_apply")
        check(
            {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()} == set(paths),
            "git_scope",
        )
        return {name: (root / name).read_bytes().decode() for name in paths}


def canonical_reference(case, files):
    source(case)
    controls = SUITE / "controls"
    expected = json.loads((controls / "digests.json").read_text("utf8"))[case["id"]]
    raw = (controls / (case["id"] + ".patch")).read_text("utf8")
    check(sha(raw.encode()) == expected, "control_digest")
    head = apply(files, raw, [case["target"]])
    return sandbox._patch(files, {**files, **head})[1]


def matches_checkout(original, visible, candidate, applied):
    """Compare to the original Git patch result using each pre-edit marker position.

    Masked comments must remain unmodified. Insertions before them change physical
    line numbers, not the identity of the marker authorized by the preview.
    """
    if original == visible:
        return applied == candidate
    old = original.split("\n")
    clean = visible.split("\n")
    if len(old) != len(clean) or large_repo.mask_comments(original) != visible:
        return False
    markers = [b for a, b in zip(old, clean) if a != b]
    if not markers or len(set(markers)) != len(markers):
        return False
    restore = {b: a for a, b in zip(old, clean) if a != b}
    after = candidate.split("\n")
    if [s for s in after if s in restore] != markers:
        return False
    return "\n".join(restore.get(s, s) for s in after) == applied


def full_overlay(case, files, patch):
    head = materialize.apply_patch(files, patch)
    changed = sandbox.changed_paths(patch)
    check(changed == [case["target"]], "scope")
    check(all(x["status"] == "passed" for x in sandbox.verify(files, head)[:3]), "static")
    _, src = source(case)
    with zipfile.ZipFile(src) as z:
        root = z.namelist()[0].partition("/")[0]
        originals = {name: z.read(root + "/" + name).decode("utf8") for name in changed}
    check(
        all(large_repo.mask_comments(v) == files[k] for k, v in originals.items()),
        "checkout_mismatch",
    )
    # Apply to original files, never replace unrelated lines with the redacted preview.
    overlay = apply(originals, patch, changed)
    check(
        all(matches_checkout(originals[k], files[k], head[k], v) for k, v in overlay.items()),
        "git_result_mismatch",
    )
    return overlay


# The supervisor is sent to Python -I in a disposable container. It never runs
# repository logic on the host and never includes a reference fix or API key.
BOOT = r"""
import sys,subprocess,json,os,zipfile,pathlib,tempfile,shutil
P=pathlib.Path
data=json.load(sys.stdin)
base=P('/tmp/repo')
with zipfile.ZipFile('/source.zip') as z:
    prefix=z.namelist()[0].split('/')[0]+'/'
    for item in z.infolist():
        if item.is_dir() or not item.filename.startswith(prefix):continue
        rel=item.filename[len(prefix):]
        if not rel or rel.startswith('/') or '..' in rel.split('/'):raise ValueError('path')
        target=base/rel
        target.parent.mkdir(exist_ok=True,parents=True)
        target.write_bytes(z.read(item))
for name,body in data['overlay'].items():
    p=base/name
    if not p.is_file():raise ValueError('target')
    p.write_text(body,'utf8')
if P('/wheels').exists():
    for wheel in P('/wheels').glob('*.whl'):
        with zipfile.ZipFile(wheel) as w:w.extractall('/tmp/deps')
def run(code,args):
    with tempfile.TemporaryFile() as f:
        try:
            p=subprocess.run([sys.executable,'-I','-B','-c',code,*args],cwd=base,stdout=f,stderr=f,timeout=35)
        except subprocess.TimeoutExpired:
            return [124,'timeout']
        f.seek(max(f.tell()-1600,0))
        return [p.returncode,f.read().decode('utf8','replace')]
result=[run(data['test'],[])]
if result[0][0]==0 and data['suite']:
    result.append(run(data['suite'],data['args']))
print(json.dumps(result))
"""


def validate_result(name, results, negative):
    status, output = results[0]
    last = output.strip().splitlines()[-1] if output.strip() else ""
    if negative:
        check(
            status == 1 and re.match(r"^(?:decimal\.)?" + ERRORS[name] + r"(?::|$)", last),
            "negative_control",
        )
        return
    markers = {
        "slug": "PASS django-28694 13 independent + 1 upstream",
        "duration": "PASS django-32269 14 independent + 12 upstream",
        "wrap": "PASS",
        "month": "PASS",
        "decimal": "PASS pytest/13530",
        "mapping": "PASS pytest/13815",
    }
    check(status == 0 and last == markers[name], "independent")
    if name not in ("slug", "duration"):
        check(len(results) == 2 and results[1][0] == 0 and results[1][1].strip(), "upstream")
        last = results[1][1].strip().splitlines()[-1]
        if name in ("month", "wrap"):
            check(last == f"PASS: {NATIVE[name]}", "upstream")
        else:
            check(re.fullmatch(r"20 passed in [0-9]+(?:\.[0-9]+)?s", last), "upstream")


def test(case, overlay):
    check(not overlay or set(overlay) == {case["target"]}, "invalid_overlay")
    return _test_checkout(case, overlay)


def test_combined(case, overlay):
    """Separate post-approval gate; the single-candidate grader never uses it."""
    peers = [c for c in CASES if c["project"] == case["project"]]
    check(case in peers and set(overlay) == {c["target"] for c in peers}, "project_scope")
    return _test_checkout(case, overlay)


def _test_checkout(case, overlay):
    area, src = source(case)
    name = case["id"]
    suite = None
    if area.name != "django":
        suite = (SUITE / (area.name + "_upstream.py")).read_text("utf8")
    payload = dict(
        overlay=overlay,
        test=(SUITE / (name + ".py")).read_text("utf8"),
        suite=suite,
        args=([str(CASES.index(case) % 2 + 1)] if area.name == "cpython" else []),
    )
    container = "repomind-oss-" + secrets.token_hex(5)
    args = [
        "docker",
        "run",
        "--name",
        container,
        "--rm",
        "-i",
        "--pull=never",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=64",
        "--cpus=1",
        "--memory=768m",
        "--user=65534:65534",
        "--tmpfs=/tmp:rw,noexec,nosuid,size=448m,mode=1777",
        "-v",
        str(src) + ":/source.zip:ro",
    ]
    wheelset = json.loads((SUITE / "dependencies.json").read_text("utf8")).get(area.name, {})
    if wheelset:
        wheel_dir = area / "wheels"
        check({x.name for x in wheel_dir.glob("*.whl")} == set(wheelset), "wheel_inventory")
        for wheel, spec in wheelset.items():
            check(sha((wheel_dir / wheel).read_bytes()) == spec["sha256"], "wheel_digest")
        args.extend(["-v", str(wheel_dir) + ":/wheels:ro"])
    image = os.getenv("REPOMIND_TEST_IMAGE", "python:3.12-slim-bookworm")
    check(bool(re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9.:_/@-]{1,180}", image)), "image")
    try:
        proc = subprocess.run(
            [*args, image, "python", "-I", "-B", "-c", BOOT],
            env=child_env(),
            input=json.dumps(payload).encode(),
            capture_output=True,
            timeout=95,
        )
    except subprocess.TimeoutExpired:
        subprocess.run(
            ["docker", "rm", "-f", container], capture_output=True, timeout=15, env=child_env()
        )
        raise RuntimeError("timeout") from None
    check(proc.returncode == 0, "container_start")
    results = json.loads(proc.stdout)
    validate_result(name, results, not overlay)
    if not overlay:
        return dict(rejected=True, error=ERRORS[name])
    return dict(
        independent=True,
        native=NATIVE[name],
        overlay_sha256={k: sha(v.encode()) for k, v in overlay.items()},
    )
