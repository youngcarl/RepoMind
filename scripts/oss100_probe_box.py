"""Disposable behavioral probes. No benchmark runner, tests or reference patch in the box."""

from __future__ import annotations

import io
import json
import re
import secrets
import subprocess
import threading
import zipfile
from pathlib import PurePosixPath

if __package__:
    from . import oss50_box as box
else:
    import oss50_box as box

B = box.ROOT / ".local/oss100"
_LIMIT = threading.BoundedSemaphore(5)
_RESULTS = ("pass", "assertion", "exception", "invalid", "error")
# Only known dependency shims. Never execute bootstrap text or load a pytest plugin.
_SHIMS = {
    box.sha(b""): "",
    "8dfa387102b1e55a3bff51c904c059d8d11db512801ebc101ad159bf87de005d": "",  # faker
    "07ed3d69b6ab84ef5fd07f33daa8b4c4b81b502a1d61a8f73606b9083335d823": "legacy",
    "79e80fd3d51578e4dd5f3a41847602005f6aca2b372da1934ccce9590abf4411": "legacy+runner",
    "43c0a04dbb659d3253582783902af15443141225af23fdd6b20cffda49ffa9c2": "metadata",
}
_EXCLUDED = re.compile(
    r"(^|/)(?:tests?|testing|testdata|fixtures?|conftest|docs?|examples?|benchmarks?|"
    r"specs?|setup|tox|noxfile|[._]?pytest)(?:[./]|$)|(^|/)(?:test_|tests_)|_tests?\.py$",
    re.I,
)


def _payload(src, digest, wheels, manifest, shim, overlay, tests):
    """Only copy vetted entries into stdin. No host directory or raw archive is mounted."""
    raw = src.read_bytes()
    box.check(box.sha(raw) == digest, "baseline")
    box.check(manifest and {x.name for x in wheels.glob("*.whl")} == manifest.keys(), "wheels")
    data = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as z, zipfile.ZipFile(data, "w") as out:
        prefix = z.namelist()[0].split("/")[0] + "/"
        names = set()
        total = 0
        for entry in z.infolist():
            if entry.is_dir() or not entry.filename.startswith(prefix):
                continue
            path = entry.filename[len(prefix) :]
            # The indexer's secret-name heuristic also hides library modules
            # named tokens.py and local.py. Keep such imports in the box only.
            if _EXCLUDED.search(path):
                continue
            if path.endswith(".py"):
                parts = PurePosixPath(path).parts
                if not parts or not all(
                    part.isidentifier() for part in (*parts[:-1], PurePosixPath(path).stem)
                ):
                    continue
                if str(PurePosixPath(path)) != path:
                    continue
            elif not box.indexer.is_safe_path(path):
                continue
            if not path.endswith((".py", ".toml", ".json", ".cfg", ".txt", ".ini", ".csv")):
                continue
            total += entry.file_size
            box.check(total < 384 * 1024**2 and path not in names, "archive")
            names.add(path)
            if path in overlay:
                box.check(entry.file_size <= box.indexer.MAX_FILE_BYTES, "file")
                content = overlay[path].encode()
            else:
                content = z.read(entry)
            out.writestr("repo/" + path, content)
        box.check(names.issuperset(overlay), "scope")
        for name, expected in manifest.items():
            blob = (wheels / name).read_bytes()
            box.check(box.sha(blob) == expected, "wheel_changed")
            out.writestr("wheels/" + name, blob)
        out.writestr("input", json.dumps([shim, tests]))
    return data.getvalue()


# Runs only in the container. Each process sees just its own probe, never other
# probes' input, and its output is disconnected from the protocol stream.
_CHILD = r"""
import ast, os, sys, json, types
from pathlib import Path
shim, source, observe = json.load(sys.stdin)
if observe:
    import hashlib
if shim.startswith("legacy"):
    import collections, collections.abc, fractions, math, unittest.runner
    for n in "Callable Mapping MutableMapping Iterable MutableSequence Sequence Set MutableSet Iterator".split():
        if not hasattr(collections, n):
            setattr(collections, n, getattr(collections.abc, n))
    fractions.gcd = math.gcd
    if shim.endswith("+runner"):
        unittest.runner._TextTestResult = unittest.runner.TextTestResult
if Path("networkx").is_dir():
    # Old package initializers export an optional suite launcher. Leave it
    # unavailable without shipping upstream test modules into the sandbox.
    def unavailable(*a, **kw):
        raise ImportError("test launcher unavailable")
    for name in ("networkx.tests.test", "networkx.testing.test"):
        module = types.ModuleType(name)
        module.run = unavailable
        sys.modules[name] = module

roots = [Path.cwd()/"src", Path.cwd()]
allowed = set(("abc ast array base64 binascii bisect calendar collections contextlib copy "
               "csv dataclasses datetime decimal difflib enum fractions functools heapq html "
               "io itertools json keyword math operator pathlib pprint random re statistics "
               "string struct textwrap time tokenize types typing unicodedata urllib uuid zoneinfo").split())
for root in roots:
    if root.is_dir():
        allowed.update(p.stem for p in root.iterdir() if p.is_dir() or p.suffix == ".py")
blocked = set(("os sys builtins importlib subprocess socket ctypes inspect marshal pickle "
               "multiprocessing threading signal resource test tests testing conftest pytest "
               "unittest breakpoint open input eval exec compile globals locals vars dir getattr "
               "setattr delattr help exit quit read_text read_bytes write_text write_bytes "
               "read_file write_file read_csv load_module request urlopen system popen").split())

def reject(name):
    if any((n.startswith("__") and n != "__name__") or n in blocked for n in name.split(".")):
        raise ValueError()

def prepare():
    tree = ast.parse(source)
    assertions = []
    for n in ast.walk(tree):
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            if isinstance(n, ast.ImportFrom) and (n.level or not n.module):
                raise ValueError()
            for a in n.names:
                mod = a.name if isinstance(n, ast.Import) else n.module
                if mod.split(".")[0] not in allowed or a.name == "*":
                    raise ValueError()
                reject(mod)
                reject(a.name)
                reject(a.asname or "")
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            reject(n.name)
        elif isinstance(n, ast.Name):
            reject(n.id)
        elif isinstance(n, ast.Attribute):
            reject(n.attr)
        elif isinstance(n, ast.Assert):
            assertions.append(n)
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            raise ValueError()
    if not assertions:
        raise ValueError()
    # Count only evaluated nonconstant assertions, never a dormant function,
    # a no-op "assert True" or a successful process exit.
    for n in assertions:
        if any(isinstance(x, (ast.Name, ast.Call)) for x in ast.walk(n.test)):
            n.test = ast.Call(ast.Name("__probe_check", ast.Load()), [n.test], [])
    return compile(ast.fix_missing_locations(tree), "<probe>", "exec")

def guard(event, args):
    if event.startswith(("socket.", "subprocess.", "ctypes.", "shutil.", "signal.")) or event in {
        "os.fork", "os.kill", "os.killpg", "os.exec", "os.system", "os.posix_spawn", "os.spawn",
        "os.remove", "os.rename", "os.chdir", "os.chmod", "os.link", "os.symlink", "os.truncate",
        "sys.settrace", "sys.setprofile"
    }:
        raise PermissionError()
    if event == "open":
        path, _, flags = args
        if not isinstance(path, (str, bytes)) or flags & (os.O_CREAT | os.O_TRUNC | os.O_WRONLY | os.O_RDWR):
            raise PermissionError()
        path = os.path.realpath(os.fsdecode(path))
        if not path.startswith(("/tmp/repo/", "/tmp/deps/", "/usr/local/lib/", "/usr/share/", "/etc/")):
            raise PermissionError()

checks = 0
def check(value):
    global checks
    if value:
        checks += 1
        return True
    return False

def observation(value):
    # No custom encoders, reprs, iterators or implicit type coercion. Charge
    # repeated references on every visit, before serializing an alias tree.
    nodes = chars = 0

    def validate(item, depth):
        nonlocal nodes, chars
        nodes += 1
        if depth > 8 or nodes > 256:
            raise ValueError()
        kind = type(item)
        if kind is str:
            chars += len(item)
            if chars > 4096:
                raise ValueError()
        elif kind is int:
            if item.bit_length() > 256:
                raise ValueError()
        elif kind is list:
            for child in item:
                validate(child, depth + 1)
        elif kind is dict:
            for key, child in item.items():
                if type(key) is not str:
                    raise ValueError()
                validate(key, depth + 1)
                validate(child, depth + 1)
        elif item is not None and kind is not bool and kind is not float:
            raise ValueError()

    try:
        validate(value, 0)
        data = json.dumps(value, ensure_ascii=True, allow_nan=False, sort_keys=True,
                          separators=(",", ":")).encode("ascii")
        if len(data) <= 4096:
            return hashlib.sha256(data).hexdigest().encode("ascii")
    except BaseException:
        pass
    return b""

def finish(code, digest=b""):
    os.write(int(sys.argv[1]), bytes([code]) + digest)
    raise SystemExit(0)

try:
    code = prepare()
except BaseException:
    finish(43)
sys.path[:0] = [str(p) for p in roots] + ["/tmp/deps"]
sys.addaudithook(guard)
namespace = {"__name__":"__main__", "__probe_check":check}
try:
    exec(code, namespace)
except AssertionError:
    finish(41)
except (ImportError, SyntaxError, PermissionError, SystemExit, KeyboardInterrupt):
    finish(43)
except (MemoryError, RecursionError):
    finish(44)
except Exception:
    finish(42)
except BaseException:
    finish(43)
if not checks:
    finish(43)
if observe and "observed" in namespace:
    finish(40, observation(namespace["observed"]))
finish(40)
"""

_BOOT = r"""
import io, json, os, re, subprocess, sys, tempfile, tomllib, zipfile
from pathlib import Path
os.environ.update(HOME="/tmp", LANG="C.UTF-8", TZ="UTC", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
base = Path("/tmp/repo")
deps = Path("/tmp/deps")
with zipfile.ZipFile(io.BytesIO(sys.stdin.buffer.read())) as payload:
    shim, tests = json.loads(payload.read("input"))
    for name in payload.namelist():
        if name.startswith("repo/"):
            payload.extract(name, "/tmp")
        elif name.startswith("wheels/"):
            with zipfile.ZipFile(io.BytesIO(payload.read(name))) as wheel:
                wheel.extractall(deps)
if shim == "metadata":
    pkg = tomllib.loads((base/"pyproject.toml").read_text())["tool"]["poetry"]
    name, version = pkg["name"], pkg["version"]
    if name != "isort" or version not in ("5.12.0", "5.13.2"):
        raise ValueError()
    meta = deps / f"{name}-{version}.dist-info"
    meta.mkdir()
    (meta/"METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")

def run(test, observe):
    try:
        with tempfile.TemporaryFile() as verdict:
            fd = verdict.fileno()
            proc = subprocess.run([sys.executable, "-I", "-B", "-c", CHILD, str(fd)],
                input=json.dumps([shim, test, observe]).encode(), cwd=base, timeout=6, pass_fds=(fd,),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if proc.returncode:
                return ("error" if proc.returncode == -9 else "invalid"), None
            verdict.seek(0)
            value = verdict.read(66)
            if len(value) == 1 and 40 <= value[0] <= 44:
                return RESULTS[value[0] - 40], None
            if observe and value[:1] == bytes([40]) and re.fullmatch(rb"[0-9a-f]{64}", value[1:]):
                return "pass", value[1:].decode("ascii")
            return "invalid", None
    except (OSError, subprocess.TimeoutExpired):
        return "error", None

rows = []
digest = None
for i, test in enumerate(tests):
    status, value = run(test, OBSERVE and i in (2, 6))
    if i == 2:
        digest = value
    elif i == 6:
        digest = [digest, value]
    rows.append(status)
print(json.dumps([rows, digest] if OBSERVE else rows))
"""


def _execute(payload, count, *, observe=False):
    name = "rm-probe-" + secrets.token_hex(8)
    env = box.original.child_env()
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
        box.IMAGE,
        "python",
        "-I",
        "-B",
        "-c",
        f"CHILD={_CHILD!r}\nRESULTS={_RESULTS!r}\nOBSERVE={bool(observe)!r}\n" + _BOOT,
    ]
    try:
        r = subprocess.run(
            args,
            env=env,
            input=payload,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=45,
        )
        box.check(not r.returncode, "container")
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        subprocess.run(["docker", "rm", "-f", name], env=env, capture_output=True, timeout=10)
        raise
    box.check(len(r.stdout) <= (320 if count == 10 else 256), "protocol")
    rows = json.loads(r.stdout)
    digest = None
    if observe:
        box.check(type(rows) is list and len(rows) == 2, "protocol")
        rows, digest = rows
    box.check(
        type(rows) is list and len(rows) == count and all(v in _RESULTS for v in rows), "protocol"
    )
    if observe and count in (7, 10):
        box.check(type(digest) is list and len(digest) == 2, "protocol")
        for i, value in zip((2, 6), digest, strict=True):
            box.check(
                value is None
                or (
                    rows[i] == "pass" and type(value) is str and re.fullmatch("[0-9a-f]{64}", value)
                ),
                "protocol",
            )
        return tuple(rows), tuple(digest)
    if digest is not None:
        box.check(
            count in (3, 5)
            and rows[2] == "pass"
            and type(digest) is str
            and re.fullmatch(r"[0-9a-f]{64}", digest),
            "protocol",
        )
    return (tuple(rows), digest) if observe else tuple(rows)


def make_runner(case, *, observe=False):
    """Snapshot only fixture fields. Opt in to (statuses, preservation digest or None)."""

    def failed(count, state="error"):
        statuses = (state,) * count
        return (statuses, (None, None) if count in (7, 10) else None) if observe else statuses

    try:
        key, group = case["id"], case["group"]
        box.check(re.fullmatch(r"[\w-]+", key) and re.fullmatch(r"[\w-][\w.-]*", group), "path")
        src, wheels = B / "cases" / key / "base.zip", B / "wheels" / group
        digest, manifest = case["sha256"], dict(case["wheels"])
        shim = _SHIMS[box.sha(case["bootstrap"].encode())]
    except Exception:
        return lambda overlay, tests: failed(len(tests))

    def run(overlay: dict[str, str], tests: tuple[str, ...]):
        count = len(tests)
        try:
            if (
                count not in (2, 3)
                and not (count == 4 and not observe)
                and not (count in (5, 7, 10) and observe)
            ):
                return failed(count, "invalid")
            tests = tuple(t if type(t) is str and len(t.encode()) <= 4096 else "" for t in tests)
            overlay = dict(overlay)
            box.check(len(overlay) <= 1, "scope")
            for path, text in overlay.items():
                box.check(
                    box.safe(path).endswith(".py")
                    and PurePosixPath(path).stem.isidentifier()
                    and box.indexer.is_safe_path(path)
                    and not _EXCLUDED.search(path)
                    and type(text) is str
                    and len(text.encode()) <= box.indexer.MAX_FILE_BYTES,
                    "scope",
                )
            with _LIMIT:
                payload = _payload(src, digest, wheels, manifest, shim, overlay, tuple(tests))
                return _execute(payload, count, observe=observe)
        except Exception:
            return failed(count)

    return run
