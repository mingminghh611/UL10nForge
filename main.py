"""UL10nForge entry point — starts local FastAPI studio and opens the browser."""
from __future__ import annotations

import argparse
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn

from ul10n import VERSION
from ul10n.core.db import GlobalStore
from ul10n.server.app import create_app

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _is_port_listening(host: str, port: int) -> bool:
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "localhost") else host
    try:
        with socket.create_connection((probe_host, port), timeout=0.4):
            return True
    except OSError:
        return False


def _open_browser_when_ready(host: str, port: int, url: str, timeout: float = 8.0) -> None:
    def _go() -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if _is_port_listening(host, port):
                try:
                    webbrowser.open(url)
                except Exception:
                    pass
                return
            time.sleep(0.15)

    threading.Thread(target=_go, daemon=True).start()


def main() -> None:
    parser = argparse.ArgumentParser(description=f"UL10nForge v{VERSION} — Unity 游戏汉化工作台")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0, help="0 = 使用设置中的默认端口 (18765)")
    parser.add_argument("--no-browser", action="store_true", help="启动时不自动打开浏览器")
    parser.add_argument("--no-overlay", action="store_true", help="不启用游戏内悬浮编辑窗快捷键 (Alt+L)")
    parser.add_argument("--allow-remote", action="store_true", help="显式允许绑定非本机地址（存在局域网风险）")
    args = parser.parse_args()

    host = (args.host or "127.0.0.1").strip()
    if host not in _LOOPBACK_HOSTS and not args.allow_remote:
        print(f"[安全限制] 默认仅允许监听本机回环地址，已拒绝 --host {host}（如确需局域网监听请加 --allow-remote）")
        sys.exit(2)

    app_root = Path(__file__).resolve().parent
    port = args.port
    if port <= 0:
        gs = GlobalStore(Path.home() / ".ul10nforge")
        try:
            port = gs.load_settings().server_port
        finally:
            gs.close()

    url = f"http://{host}:{port}"

    # Single-instance check: if an existing UL10nForge instance is already listening on this port, open it and exit
    if _is_port_listening(host, port):
        print(f"UL10nForge 已在运行：{url}")
        if not args.no_browser:
            try:
                webbrowser.open(url)
            except Exception:
                pass
        return

    app = create_app(app_root=app_root, allow_remote=args.allow_remote, bind_host=host)
    try:
        if not args.no_overlay:
            from ul10n.overlay.hud import InGameOverlayHUD

            cfg = app.state.services.settings()
            hk = cfg.overlay_hotkey or "Alt+L"
            overlay = InGameOverlayHUD(
                app.state.services,
                hotkey_label=hk,
                show_original=cfg.overlay_show_original,
            )
            app.state.services.overlay = overlay
            overlay.start()
            print(f"悬浮编辑窗已待命：按 {hk} 呼出/隐藏")

        print(f"UL10nForge v{VERSION} 启动中：{url}")
        if not args.no_browser:
            _open_browser_when_ready(host, port, url)

        uvicorn.run(app, host=host, port=port, log_level="warning")
    finally:
        try:
            app.state.services.shutdown()
        except Exception:
            pass


if __name__ == "__main__":
    main()
