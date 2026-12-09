#!/usr/bin/env python3
"""Build a fully offline Windows setup: Scrawly-<version>-Windows-Setup.exe

The setup contains everything: a private Python runtime, every Python package
and the headless crawler browser. It makes no internet downloads while it
installs, so it also works on a computer that is offline.

The packages come from an existing virtual environment (the same ones
scripts/install.py installs), and the browser from Playwright's cache. Run on
Windows:

    python scripts/install.py                 # once, to fill the venv + browser
    python scripts/build_offline_windows.py --venv .venv

or in CI:

    python -m venv .build-venv
    .build-venv\\Scripts\\python -m pip install -e ".[desktop]"
    .build-venv\\Scripts\\python -m playwright install chromium
    python scripts/build_offline_windows.py --venv .build-venv
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON_EMBED_URL = "https://www.python.org/ftp/python/3.13.2/python-3.13.2-embed-amd64.zip"
NSIS_URLS = [
    "https://downloads.sourceforge.net/project/nsis/NSIS%203/3.10/nsis-3.10.zip",
    "https://sourceforge.net/projects/nsis/files/NSIS%203/3.10/nsis-3.10.zip/download",
]
# Development-only files. The runtime only needs src/, ui/dist, assets/, config/
# and the docs the user may open from the app folder.
SKIP_DIRS = {
    ".git", ".venv", ".build-venv", ".freebuff", ".github", ".mypy_cache",
    ".pytest_cache", ".ruff_cache", "__pycache__", "node_modules", "dist-release",
    "build", ".idea", ".vscode", "site", "tests", "packaging", "browsers",
    ".cloud-attachments",
}
SKIP_FILES = {".env", "scrawly.db", "scrawly.db-journal", "Scrawly.bat", "Makefile",
              "docker-compose.yml", "ruff.toml", "mypy.ini"}
UI_KEEP = {"dist", "index.html", "package.json", "package-lock.json"}


def version() -> str:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    if not m:
        raise SystemExit("Could not read the version from pyproject.toml")
    return m.group(1)


def _download(url: str, dest: Path, timeout: int = 180) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    req = urllib.request.Request(url, headers={"User-Agent": "scrawly-release-builder"})
    with urllib.request.urlopen(req, timeout=timeout) as resp, open(dest, "wb") as out:  # noqa: S310
        shutil.copyfileobj(resp, out)
    return dest


def _makensis() -> str:
    found = shutil.which("makensis")
    if found:
        return found
    print("makensis is not on PATH; using a portable NSIS download...")
    tmp = Path(tempfile.mkdtemp(prefix="scrawly-nsis-"))
    zip_path = tmp / "nsis.zip"
    last: Exception | None = None
    for url in NSIS_URLS:
        try:
            _download(url, zip_path)
            with zipfile.ZipFile(zip_path) as zf:
                zf.extractall(tmp)
            for exe in tmp.rglob("makensis.exe"):
                return str(exe)
            raise FileNotFoundError("makensis.exe is not in the NSIS archive")
        except Exception as exc:  # noqa: BLE001 (try the next mirror)
            last = exc
            zip_path.unlink(missing_ok=True)
    raise SystemExit(f"Could not download NSIS: {last}. Install NSIS from https://nsis.sourceforge.io.")


def _prepare_runtime(stage: Path, py_zip: Path) -> None:
    runtime = stage / "runtime"
    if runtime.exists():
        shutil.rmtree(runtime)
    runtime.mkdir(parents=True)
    with zipfile.ZipFile(py_zip) as zf:
        zf.extractall(runtime)
    pth = next(runtime.glob("python*._pth"), None)
    if pth is None:
        raise SystemExit("The embeddable Python archive has no ._pth file")
    # ..\\src keeps the project layout, so desktop.py and the UI resolver find
    # assets/, browsers/ and ui/dist exactly as they do in a source checkout.
    pth.write_text(f"{pth.stem}.zip\n.\nLib\\site-packages\n..\\src\nimport site\n",
                   encoding="utf-8")
    (runtime / "Lib" / "site-packages").mkdir(parents=True, exist_ok=True)


def _copy_packages(venv: Path, stage: Path) -> None:
    src = venv / "Lib" / "site-packages"
    if not src.is_dir():
        raise SystemExit(f"{src} does not exist. Pass the root of the virtual environment with --venv.")
    dest = stage / "runtime" / "Lib" / "site-packages"
    if dest.exists():
        shutil.rmtree(dest)
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "__editable__*")
    shutil.copytree(src, dest, ignore=ignore)
    # The app is imported from ..\src (the project layout), never from a stale
    # copy or an editable-install pointer into the build machine.
    for stale in [dest / "sentinelseo", *dest.glob("__editable__*")]:
        if stale.is_dir():
            shutil.rmtree(stale)
        elif stale.exists():
            stale.unlink()


def _copy_app(stage: Path) -> None:
    def copy_file(src: Path, rel: Path) -> None:
        target = stage / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)

    for src in ROOT.rglob("*"):
        rel = src.relative_to(ROOT)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if src.name in SKIP_FILES or src.name.startswith(("_strings", ".cloud-")):
            continue
        if src.suffix in {".pyc", ".pyo", ".log", ".db-journal"}:
            continue
        if rel.parts and rel.parts[0] == "ui":
            if len(rel.parts) == 1:
                continue
            if rel.parts[1] not in UI_KEEP:
                continue
        if src.is_dir():
            continue
        copy_file(src, rel)


def _copy_browser_builds(stage: Path, cache: Path, folders: list[str], full: bool) -> None:
    if full:
        full_folder = next((p.name for p in cache.glob("chromium-*") if not p.name.startswith("chromium_headless_shell")), None)
        if full_folder:
            folders = [*folders, full_folder]
    dest_root = stage / "browsers"
    if dest_root.exists():
        shutil.rmtree(dest_root)
    dest_root.mkdir(parents=True)
    missing = []
    for name in folders:
        src = cache / name
        if not src.is_dir():
            missing.append(name)
            continue
        shutil.copytree(src, dest_root / name)
    if missing:
        raise SystemExit("Missing browser builds in the Playwright cache: " + ", ".join(missing))


def _write_notes(stage: Path) -> None:
    shutil.copy2(ROOT / "packaging" / "INSTALL.txt", stage / "INSTALL.txt")
    shutil.copy2(ROOT / "README.md", stage / "README.md")
    shutil.copy2(ROOT / "README.en.md", stage / "README.en.md")
    (stage / "Scrawly (debug).bat").write_text(
        "@echo off\r\n"
        "cd /d \"%~dp0\"\r\n"
        "\"%~dp0runtime\\python.exe\" -m sentinelseo.desktop\r\n"
        "pause\r\n", encoding="utf-8")


def _check_space(stage: Path) -> None:
    usage = shutil.disk_usage(stage.parent)
    free_gb = usage.free / (1024 ** 3)
    if free_gb < 2.5:
        raise SystemExit(f"Only {free_gb:.1f} GB free on {stage.drive}. Use --stage on a drive with at least 3 GB free.")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--venv", type=Path, required=True, help="virtual environment with the app and Playwright")
    ap.add_argument("--browsers", type=Path, default=None,
                    help="Playwright browser cache (default: %LOCALAPPDATA%\\ms-playwright)")
    ap.add_argument("--stage", type=Path, default=ROOT / "build" / "offline",
                    help="folder to assemble the app in (needs about 3 GB free)")
    ap.add_argument("--out", type=Path, default=ROOT / "dist-release")
    ap.add_argument("--full-browser", action="store_true",
                    help="also bundle the full Chromium build (larger setup)")
    ap.add_argument("--reuse-stage", action="store_true",
                    help="reuse an assembled --stage folder; only refresh notes and rebuild the setup")
    args = ap.parse_args()

    if os.name != "nt":
        raise SystemExit("The offline Windows setup can only be built on Windows.")

    ver = version()
    venv = args.venv.resolve()
    browsers = (args.browsers or Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright").resolve()
    stage = args.stage.resolve()
    stage.parent.mkdir(parents=True, exist_ok=True)
    _check_space(stage)
    if args.reuse_stage and stage.is_dir():
        print("reusing the staged files ...")
    else:
        if stage.exists():
            shutil.rmtree(stage)
        stage.mkdir(parents=True)

        print("1/5 embedding Python 3.13 ...")
        py_zip = _download(PYTHON_EMBED_URL, stage.parent / "python-3.13.2-embed-amd64.zip")
        _prepare_runtime(stage, py_zip)

        print("2/5 copying the Python packages ...")
        _copy_packages(venv, stage)

        print("3/5 copying the app ...")
        _copy_app(stage)

        print("4/5 copying the crawler browser ...")
        # Revisions come from the Playwright package that goes into the setup.
        data = json.loads((venv / "Lib" / "site-packages" / "playwright" / "driver" / "package" / "browsers.json")
                          .read_text(encoding="utf-8"))
        folders = [f"{e['name'].replace('-', '_')}-{e['revision']}"
                   for e in data.get("browsers", [])
                   if e.get("name") in {"chromium-headless-shell", "ffmpeg", "winldd"}]
        _copy_browser_builds(stage, browsers, folders, args.full_browser)

    print("5/5 writing the install notes and building the setup ...")
    _write_notes(stage)
    args.out.mkdir(parents=True, exist_ok=True)
    out = (args.out / f"Scrawly-{ver}-Windows-Setup.exe").resolve()
    size_kb = max(1, sum(f.stat().st_size for f in stage.rglob("*") if f.is_file()) // 1024)
    makensis = _makensis()
    start = time.time()
    subprocess.run(
        [makensis, "-V3", f"-DSTAGE={stage}", f"-DVERSION={ver}",
         f"-DOUTFILE={out}", f"-DAPPSIZEKB={size_kb}",
         str(ROOT / "packaging" / "windows" / "offline.nsi")],
        check=True, cwd=str(ROOT),
    )
    if not out.exists():
        raise SystemExit(f"makensis finished but {out} is missing")
    print(f"built {out.name} ({out.stat().st_size / 1048576:.1f} MB) in {time.time() - start:.0f}s")


if __name__ == "__main__":
    main()
