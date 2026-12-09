"""CLI entry point for launching the ProbeAutoDLoad workbench server and window."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn

from probe_auto_dload.web.app import create_app


def _open_workbench_ui(url: str, *, app_window: bool = True) -> None:
    time.sleep(0.8)
    if app_window:
        for browser_bin in (
            "msedge",
            "chrome",
            "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
            "C:/Program Files/Microsoft/Edge/Application/msedge.exe",
            "C:/Program Files/Google/Chrome/Application/chrome.exe",
        ):
            resolved = (
                shutil.which(browser_bin)
                if "/" not in browser_bin
                else (browser_bin if Path(browser_bin).is_file() else None)
            )
            if resolved:
                try:
                    subprocess.Popen([resolved, f"--app={url}"])
                    return
                except OSError:
                    pass
    webbrowser.open(url)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="probe-auto-dload",
        description="ProbeAutoDLoad: MCU batch auto-detection and multi-firmware programming host",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not automatically open the UI window on startup",
    )
    parser.add_argument(
        "--tab",
        action="store_true",
        help="Open in regular browser tab instead of standalone desktop --app window",
    )
    parser.add_argument(
        "--runtime-dir",
        default="",
        help="Directory for storing uploaded firmwares and saved presets",
    )
    args = parser.parse_args(argv)

    runtime_dir = Path(args.runtime_dir).resolve() if args.runtime_dir else None
    app = create_app(runtime_dir=runtime_dir)

    url = f"http://{args.host}:{args.port}"
    if not args.no_browser:
        threading.Thread(
            target=_open_workbench_ui,
            args=(url,),
            kwargs={"app_window": not args.tab},
            daemon=True,
        ).start()

    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
