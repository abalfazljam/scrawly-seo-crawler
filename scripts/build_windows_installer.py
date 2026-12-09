#!/usr/bin/env python3
"""Build the Windows setup wizard: dist-release/Scrawly-<version>-Windows-Setup.exe

Uses makensis (NSIS). When makensis is not installed, a portable NSIS is
downloaded into a temporary folder, so this works on a clean Windows machine.
Run on Windows (the setup itself installs the app on the user's machine).

    python scripts/build_windows_installer.py
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NSIS_URLS = [
    "https://downloads.sourceforge.net/project/nsis/NSIS%203/3.10/nsis-3.10.zip",
    "https://sourceforge.net/projects/nsis/files/NSIS%203/3.10/nsis-3.10.zip/download",
]


def version() -> str:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    if not m:
        raise SystemExit("Could not read the version from pyproject.toml")
    return m.group(1)


def _download_nsis(tmp: Path) -> Path:
    zip_path = tmp / "nsis.zip"
    last: Exception | None = None
    for url in NSIS_URLS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "scrawly-release-builder"})
            with urllib.request.urlopen(req, timeout=120) as resp, open(zip_path, "wb") as out:  # noqa: S310
                shutil.copyfileobj(resp, out)
            with zipfile.ZipFile(zip_path) as zf:
                zf.extractall(tmp)
            for candidate in tmp.rglob("makensis.exe"):
                return candidate
            raise FileNotFoundError("makensis.exe is not in the NSIS archive")
        except Exception as exc:  # noqa: BLE001 (try the next mirror)
            last = exc
            continue
    raise SystemExit(f"Could not download NSIS: {last}. Install NSIS from https://nsis.sourceforge.io and run again.")


def main() -> None:
    ver = version()
    makensis = shutil.which("makensis")
    tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
    try:
        if not makensis:
            if os.name != "nt":
                raise SystemExit("makensis is not installed. Install NSIS (for example: sudo apt install nsis) and run again.")
            tmp_ctx = tempfile.TemporaryDirectory(prefix="scrawly-nsis-")
            makensis = str(_download_nsis(Path(tmp_ctx.name)))
        out_dir = ROOT / "dist-release"
        out_dir.mkdir(exist_ok=True)
        nsi = ROOT / "packaging" / "windows" / "installer.nsi"
        print("compiling", nsi.name, "with", makensis)
        subprocess.run(
            [makensis, "-V3", f"-DROOT={ROOT}", f"-DVERSION={ver}", str(nsi)],
            check=True,
            cwd=str(ROOT),
        )
        out = out_dir / f"Scrawly-{ver}-Windows-Setup.exe"
        if not out.exists():
            raise SystemExit(f"makensis finished but {out} is missing")
        print(f"built {out.name} ({out.stat().st_size / 1048576:.1f} MB)")
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


if __name__ == "__main__":
    main()
