"""Build a self-contained, per-user Windows installer from the current API and web/dist."""

import argparse
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from importlib import metadata
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
WEB = ROOT / "web" / "dist"


def validate():
    if (
        sys.platform != "win32"
        or platform.machine().upper() != "AMD64"
        or sys.maxsize <= 2**32
        or sys.version_info[:2] != (3, 12)
        or sys.prefix == sys.base_prefix
    ):
        raise SystemExit("Use a dedicated Python 3.12 x64 Windows venv.")
    for line in (ROOT / "api/requirements.lock").read_text(encoding="ascii").splitlines():
        line = line.partition("#")[0].strip()
        if line:
            package, pin = line.split("==")
            if metadata.version(package) != pin:
                raise SystemExit(f"Dependency mismatch: {package}, expected {pin}")
    index = (WEB / "index.html").read_text(encoding="utf-8")
    assets = re.findall(r'(?:src|href)="(/assets/[^"]+)"', index)
    if not assets or not all((WEB / path[1:]).is_file() for path in assets):
        raise SystemExit("Build web/dist before packaging.")
    source = (ROOT / "api/repomind/__init__.py").read_text(encoding="utf-8")
    return re.search(r'^__version__ = "(\d+\.\d+\.\d+)"$', source, re.M)[1]


def notices(bundle):
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.txt"):
        shutil.copyfile(ROOT / name, bundle / name)
    licenses = bundle / "licenses"
    licenses.mkdir()
    base = Path(sys.base_prefix)
    shutil.copyfile(base / "LICENSE.txt", licenses / "Python.txt")
    for folder in ("tk8.6", "tcl8.6"):
        license_file = base / "tcl" / folder / "license.terms"
        if license_file.exists():
            shutil.copyfile(license_file, licenses / (folder + ".txt"))
    for dist in metadata.distributions():
        for rel in dist.files or []:
            if ".dist-info" not in rel.as_posix():
                continue
            if rel.name.lower().startswith(("license", "copying", "notice", "copyright")):
                target = licenses / dist.name / rel.name
                target.parent.mkdir(exist_ok=True)
                shutil.copyfile(dist.locate_file(rel), target)


def freeze(work, version):
    parts = (*map(int, version.split(".")), 0)
    resource = work / "version.txt"
    resource.write_text(
        f"""VSVersionInfo(ffi=FixedFileInfo(filevers={parts}, prodvers={parts}),
        kids=[StringFileInfo([StringTable('040904B0', [
        StringStruct('FileDescription', 'RepoMind'),
        StringStruct('ProductName', 'RepoMind'),
        StringStruct('ProductVersion', '{version}'),
        StringStruct('FileVersion', '{version}'),
        StringStruct('OriginalFilename', 'RepoMind.exe')])]),
        VarFileInfo([VarStruct('Translation', [1033,1200])])])""",
        encoding="ascii",
    )
    # fmt: off
    command = [
        sys.executable, "-I", "-m", "PyInstaller", "--noconfirm", "--onedir", "--windowed",
        "--name", "RepoMind", "--noupx", "--log-level", "WARN",
        "--workpath", work / "cache", "--specpath", work, "--distpath", work / "dist",
        "--paths", ROOT / "api", "--paths", ROOT / "scripts",
        "--icon", HERE / "mark.ico", "--add-data", f"{HERE / 'mark.ico'};.",
        "--version-file", resource, "--hidden-import", "repomind.api",
        "--hidden-import", "sqlalchemy.dialects.sqlite", "--hidden-import", "python_multipart",
        "--collect-submodules", "langchain_core", "--collect-submodules", "langgraph",
        "--exclude-module", "psycopg", "--exclude-module", "psycopg_binary",
        "--exclude-module", "pytest", "--exclude-module", "ruff",
    ]
    # fmt: on
    for name in ("langchain-core", "langgraph", "langgraph-checkpoint", "langsmith"):
        command.extend(["--copy-metadata", name])
    subprocess.run([*command, HERE / "launcher.py"], cwd=work, check=True)
    bundle = work / "dist" / "RepoMind"
    # repomind.api resolves parents[2]/web/dist, one level above _internal.
    for path in WEB.rglob("*"):
        relative = path.relative_to(WEB)
        if path.is_symlink() or path.is_junction() or path.name.startswith("."):
            raise SystemExit(f"Unexpected web asset: {relative}")
        if path.is_file():
            if path.suffix not in {".html", ".css", ".js", ".svg", ".png", ".woff2"}:
                raise SystemExit(f"Unexpected file in web/dist: {relative}")
            target = bundle / "web" / "dist" / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
    notices(bundle)
    return bundle


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--iscc", type=Path, default=shutil.which("ISCC.exe"))
    cli.add_argument("--output", type=Path, default=ROOT / "release")
    cli.add_argument("--work", type=Path, default=ROOT / "build")
    args = cli.parse_args()
    if not args.iscc or not Path(args.iscc).is_file():
        cli.error("Specify --iscc with the path to the Inno Setup 7 compiler.")
    version = validate()
    args.output.mkdir(parents=True, exist_ok=True)
    args.work.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.work.resolve(), prefix="rm-") as temp:
        work = Path(temp)
        bundle = freeze(work, version)
        subprocess.run(
            [
                Path(args.iscc).resolve(),
                "/Qp",
                f"/DAppVersion={version}",
                f"/DBundle={bundle}",
                f"/O{work}",
                HERE / "setup.iss",
            ],
            check=True,
        )
        name = f"RepoMind-Setup-{version}-x64.exe"
        # Publish only a complete installer, atomically even with a separate work volume.
        dest = args.output / name
        with tempfile.NamedTemporaryFile(dir=args.output, delete=False) as output:
            tmp = Path(output.name)
        try:
            shutil.copyfile(work / name, tmp)
            os.replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)
        print(dest.resolve())


if __name__ == "__main__":
    main()
