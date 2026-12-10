"""CLI entry point for launching the ProbeAutoDLoad workbench server and window."""

from __future__ import annotations

import argparse
import errno
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn

from probe_auto_dload.web.app import create_app

DEFAULT_PORT = 18765


class PortBindError(OSError):
    """Raised when the requested listening address/port cannot be bound."""


def _try_bind_single_port(host: str, port: int) -> tuple[socket.socket, int]:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        elif os.name != "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        sock.set_inheritable(True)
        bound_port = int(sock.getsockname()[1])
        return sock, bound_port
    except OSError:
        sock.close()
        raise


def _is_port_conflict_error(exc: OSError) -> bool:
    winerr = getattr(exc, "winerror", None)
    if winerr in (10013, 10048):
        return True
    return exc.errno in (errno.EACCES, errno.EADDRINUSE)


def _describe_bind_error(host: str, port: int, exc: OSError) -> str:
    winerr = getattr(exc, "winerror", None)
    if winerr == 10013 or exc.errno == errno.EACCES:
        return (
            f"端口 {host}:{port} 被系统保留或禁止访问 (WinError 10013 / Errno 13，"
            "常见于 Windows Hyper-V / WSL2 / WinNAT 动态保留端口段，"
            '可执行 "netsh interface ipv4 show excludedportrange protocol=tcp" 查看)'
        )
    return f"端口 {host}:{port} 已被其他进程占用 ({exc})"


def bind_server_socket(
    host: str,
    preferred_port: int,
    *,
    strict_port: bool = False,
    max_scan: int = 200,
) -> tuple[socket.socket, int, str | None]:
    """Bind a TCP listening socket, automatically hopping past occupied or WinNAT-reserved ports."""
    if preferred_port < 0 or preferred_port > 65535:
        raise PortBindError(f"端口号必须在 0..65535 之间，当前值: {preferred_port}")

    if preferred_port == 0:
        try:
            sock, actual_port = _try_bind_single_port(host, 0)
            return sock, actual_port, None
        except OSError as exc:
            raise PortBindError(f"无法在 {host} 上分配可用端口: {exc}") from exc

    try:
        sock, actual_port = _try_bind_single_port(host, preferred_port)
        return sock, actual_port, None
    except OSError as first_err:
        reason = _describe_bind_error(host, preferred_port, first_err)
        if strict_port or not _is_port_conflict_error(first_err):
            raise PortBindError(reason) from first_err

        upper = min(65535, preferred_port + max_scan)
        candidates = [*range(preferred_port + 1, upper + 1), 0]
        for candidate in candidates:
            try:
                sock, actual_port = _try_bind_single_port(host, candidate)
                notice = f"{reason}；已自动切换至可用端口 {actual_port}"
                return sock, actual_port, notice
            except OSError:
                continue

        raise PortBindError(f"{reason}；且未能在附近扫描到可用端口") from first_err


def _format_browser_url(host: str, port: int) -> str:
    if host in ("0.0.0.0", ""):
        connect_host = "127.0.0.1"
    elif host == "::":
        connect_host = "[::1]"
    elif ":" in host and not host.startswith("["):
        connect_host = f"[{host}]"
    else:
        connect_host = host
    return f"http://{connect_host}:{port}"


def _open_workbench_ui(
    url: str,
    *,
    server: uvicorn.Server | None = None,
    app_window: bool = True,
) -> None:
    if server is not None:
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            if server.started:
                break
            if server.should_exit:
                return
            time.sleep(0.05)
    else:
        time.sleep(0.5)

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
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"Preferred bind port; auto-selects next free port if reserved/occupied (default: {DEFAULT_PORT}, use 0 for OS random port)",
    )
    parser.add_argument(
        "--strict-port",
        action="store_true",
        help="Fail immediately instead of switching to another free port when --port is unavailable",
    )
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

    try:
        sock, actual_port, fallback_notice = bind_server_socket(
            args.host,
            args.port,
            strict_port=args.strict_port,
        )
    except PortBindError as exc:
        print(f"[ProbeAutoDLoad] 启动失败：{exc}", file=sys.stderr)
        return 1

    runtime_dir = Path(args.runtime_dir).resolve() if args.runtime_dir else None
    app = create_app(runtime_dir=runtime_dir)

    url = _format_browser_url(args.host, actual_port)
    if fallback_notice:
        print(f"[ProbeAutoDLoad] 提示：{fallback_notice}", flush=True)
    print(f"[ProbeAutoDLoad] 工作台服务监听地址: {url} (按 Ctrl+C 停止)", flush=True)

    config = uvicorn.Config(app, host=args.host, port=actual_port, log_level="info")
    server = uvicorn.Server(config)

    if not args.no_browser:
        threading.Thread(
            target=_open_workbench_ui,
            args=(url,),
            kwargs={"server": server, "app_window": not args.tab},
            daemon=True,
        ).start()

    try:
        server.run(sockets=[sock])
    finally:
        sock.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
