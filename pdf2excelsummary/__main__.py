"""CLI launcher for the pdf2excelsummary local browser app."""

from __future__ import annotations

import argparse
import multiprocessing
import socket
import sys
import threading
import time
import traceback
import webbrowser

import uvicorn


def _find_free_port(host: str, start_port: int, max_tries: int = 30) -> int:
    for offset in range(max_tries):
        port = start_port + offset
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, port))
                return port
            except OSError:
                continue
    raise RuntimeError(f"無法在 {start_port}~{start_port + max_tries - 1} 找到可用埠號。")


def _open_browser_when_ready(host: str, port: int, url: str) -> None:
    deadline = time.time() + 15.0
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.3)
            if sock.connect_ex((host, port)) == 0:
                webbrowser.open(url)
                return
        time.sleep(0.25)


def _configure_stdio_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    multiprocessing.freeze_support()
    _configure_stdio_utf8()

    parser = argparse.ArgumentParser(
        prog="pdf2excelsummary",
        description="PDF 合約基本資料擷取與 Excel 彙整瀏覽器介面",
    )
    parser.add_argument("--host", default="127.0.0.1", help="監聽位址（預設 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8765, help="起始埠號（預設 8765）")
    parser.add_argument("--no-browser", action="store_true", help="啟動後不自動開啟瀏覽器")
    args = parser.parse_args(argv)

    try:
        from .server import PROJECT_ROOT, app

        port = _find_free_port(args.host, args.port)
        url = f"http://{args.host}:{port}"

        print("=" * 60)
        print("  pdf2excelsummary — 合約 PDF 基本資料擷取與 Excel 彙整")
        print(f"  瀏覽器介面：{url}")
        print(f"  資料與 Excel 路徑：{PROJECT_ROOT}")
        print("  關閉此視窗或按 Ctrl+C 即可停止服務")
        print("=" * 60)

        if not args.no_browser:
            threading.Thread(
                target=_open_browser_when_ready,
                args=(args.host, port, url),
                daemon=True,
            ).start()

        uvicorn.run(
            app,
            host=args.host,
            port=port,
            log_level="warning",
        )
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception:
        traceback.print_exc()
        if getattr(sys, "frozen", False) and sys.stdin is not None and sys.stdin.isatty():
            try:
                input("按 Enter 鍵關閉視窗...")
            except EOFError:
                pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
