"""Open Scrawly without a console on Windows.

The Start Menu and desktop shortcuts start ``pythonw.exe``, which has no
stdout or stderr. A warning during import used to close the app before the
window appeared, with no message. This launcher points both streams at a log
file first, then starts the app. If startup fails, it writes the traceback to
the log and shows a short message.
"""
from __future__ import annotations

import os
import sys
import traceback
from datetime import datetime
from pathlib import Path


def _data_dir() -> Path:
    override = os.environ.get("SCRAWLY_DATA_DIR")
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", str(Path.home()))) / "Scrawly"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Scrawly"
    return Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share"))) / "scrawly"


def _message(text: str) -> None:
    if os.name != "nt":
        return
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "Scrawly", 0x10)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 (a message box must never block startup)
        pass


def main() -> None:
    log_path = _data_dir() / "launcher.log"
    stream = None
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        stream = open(log_path, "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = stream
        if sys.stderr is None:
            sys.stderr = stream
        print("--- Scrawly launch", datetime.now().isoformat(timespec="seconds"), "---", flush=True)
        from sentinelseo.desktop import main as start
        start()
    except BaseException as exc:  # noqa: BLE001 (show every startup failure)
        traceback.print_exc()
        _message("Scrawly could not start.\n\n" + str(exc) + "\n\nDetails: " + str(log_path))
    finally:
        if stream is not None:
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                pass


if __name__ == "__main__":
    main()
