"""
ArxivDigest-Pro Native Desktop App Launcher (macOS / Windows / Linux).
Starts the FastAPI + 08:00 Scheduler + Cross-WiFi Remote Tunnel backend,
and opens the independent PC UI (/desktop) inside a native desktop App window via pywebview.
"""
import argparse
import json
import os
import shutil
import socket
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from typing import Any, Dict, Optional

import uvicorn
from dotenv import load_dotenv

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(CURRENT_DIR)
_BUNDLE_DIR = getattr(sys, "_MEIPASS", "")
if _BUNDLE_DIR:
    ROOT_DIR = _BUNDLE_DIR
    CURRENT_DIR = os.path.join(_BUNDLE_DIR, "src")
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

from remote_tunnel import load_fixed_config
from web_dashboard import create_app, detect_lan_ip

IS_FROZEN = bool(getattr(sys, "frozen", False))
_cached_data_dir = ""


def _is_writable(path: str) -> bool:
    try:
        os.makedirs(path, exist_ok=True)
        probe = os.path.join(path, ".write_probe")
        with open(probe, "w", encoding="utf-8") as fh:
            fh.write("ok")
        os.remove(probe)
        return True
    except OSError:
        return False


def _user_data_dir() -> str:
    """打包后不能写进自身安装包；优先用 App 旁边那层目录，方便找到配置和 PDF。"""
    global _cached_data_dir
    if _cached_data_dir:
        return _cached_data_dir

    if not IS_FROZEN:
        _cached_data_dir = ROOT_DIR
        return _cached_data_dir

    candidates = []
    if sys.platform == "darwin" and ".app/Contents/MacOS" in sys.executable:
        app_parent = sys.executable
        for _ in range(4):
            app_parent = os.path.dirname(app_parent)
        candidates.append(app_parent)
    else:
        candidates.append(os.path.dirname(sys.executable))

    if sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    elif os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    candidates.append(os.path.join(base, "ArxivDigest-Pro"))
    candidates.append(os.path.expanduser("~/Documents/ArxivDigest-Pro"))

    for path in candidates:
        if _is_writable(path):
            _cached_data_dir = path
            return path
    _cached_data_dir = candidates[-1]
    return _cached_data_dir


def _prepare_runtime() -> str:
    """建好可写数据目录，首次运行从安装包内复制 config.yaml / .env 模板，并加载环境变量。"""
    data_dir = _user_data_dir()
    os.makedirs(data_dir, exist_ok=True)
    os.environ["ADP_DATA_DIR"] = data_dir

    for name in ("config.yaml", "config.math.yaml", ".env"):
        dst = os.path.join(data_dir, name)
        src = os.path.join(ROOT_DIR, name)
        if not os.path.exists(dst) and os.path.exists(src):
            try:
                shutil.copyfile(src, dst)
            except OSError:
                pass

    env_primary = os.path.join(data_dir, ".env")
    if not os.path.exists(env_primary):
        template = os.path.join(ROOT_DIR, ".env.template")
        if os.path.exists(template):
            try:
                shutil.copyfile(template, env_primary)
            except OSError:
                pass

    for env_path in (env_primary, os.path.join(ROOT_DIR, ".env")):
        if os.path.exists(env_path):
            load_dotenv(env_path, override=False)

    os.chdir(data_dir)
    return data_dir


def _pick_available_port(host: str, preferred_port: int, max_tries: int = 20) -> int:
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "", "::") else host
    for offset in range(max_tries):
        cand = preferred_port + offset
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((probe_host, cand))
                return cand
            except OSError:
                continue
    return preferred_port


def _wait_for_own_backend(port: int, timeout_sec: float = 40.0) -> bool:
    health_url = f"http://127.0.0.1:{port}/api/health"
    deadline = time.time() + timeout_sec
    my_pid = os.getpid()
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(health_url, timeout=2) as resp:
                if resp.status == 200:
                    payload = json.loads(resp.read().decode("utf-8"))
                    if payload.get("app") == "ArxivDigest-Pro" and int(payload.get("pid", -1)) == my_pid:
                        return True
        except Exception:
            time.sleep(0.35)
    return False


def _desktop_window_size() -> tuple:
    target_w, target_h = 1440, 900
    try:
        if os.name == "nt":
            import ctypes

            sw = ctypes.windll.user32.GetSystemMetrics(0)
            sh = ctypes.windll.user32.GetSystemMetrics(1)
            if sw > 600 and sh > 500:
                target_w = min(target_w, max(1080, sw - 60))
                target_h = min(target_h, max(720, sh - 80))
    except Exception:
        pass
    return target_w, target_h


def main() -> None:
    data_dir = _prepare_runtime()
    default_config = os.path.join(data_dir, "config.yaml")
    if not os.path.exists(default_config):
        default_config = os.path.join(ROOT_DIR, "config.yaml")

    parser = argparse.ArgumentParser(description="ArxivDigest-Pro 电脑桌面 App（支持跨 Wi-Fi 手机实时联动）")
    parser.add_argument("--config", default=default_config, help="配置文件路径")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1 仅本机；传 0.0.0.0 开启局域网）")
    parser.add_argument("--port", type=int, default=8080, help="首选监听端口（被占用时自动顺延）")
    parser.add_argument("--no-scheduler", action="store_true", help="禁用内置每日 08:00 定时推送")
    parser.add_argument("--no-tunnel", action="store_true", help="禁用启动时自动建立跨网隧道")
    args = parser.parse_args()

    active_port = _pick_available_port(args.host, args.port)
    if active_port != args.port:
        print(f"提示：端口 {args.port} 已被占用，已自动切换至空闲端口 {active_port}。")

    enable_tunnel = (not args.no_tunnel) and (
        os.getenv("ENABLE_REMOTE_TUNNEL", "false").strip().lower() in ("1", "true", "yes")
    )
    provider = os.getenv("REMOTE_TUNNEL_PROVIDER", "auto")

    app = create_app(
        config_path=args.config,
        enable_scheduler=not args.no_scheduler,
        port=active_port,
        edition="desktop_app",
        auto_start_tunnel=False,
        tunnel_provider=provider,
        bind_host=args.host,
    )
    server_config = uvicorn.Config(app, host=args.host, port=active_port, log_level="warning")
    server = uvicorn.Server(server_config)

    server_thread = threading.Thread(target=server.run, daemon=True)
    server_thread.start()

    t0 = time.time()
    ready = _wait_for_own_backend(active_port, timeout_sec=40.0)
    print(f"后端就绪：{ready}（端口 {active_port}，耗时 {time.time() - t0:.1f}s）")
    if not ready:
        raise RuntimeError(f"ArxivDigest-Pro 后端在端口 {active_port} 启动超时，请检查端口或日志。")

    if enable_tunnel:
        def _start_tunnel_bg() -> None:
            try:
                use_p = provider
                fx = load_fixed_config()
                if use_p == "auto" and fx.get("hostname") and fx.get("token"):
                    use_p = "fixed"
                app.state.tunnel.start(preferred=use_p)
            except Exception as err:
                print(f"自动开启跨网隧道失败（可稍后在 App 内手动开启）：{err}")

        threading.Thread(target=_start_tunnel_bg, daemon=True).start()

    desktop_url = f"http://127.0.0.1:{active_port}/desktop"
    lan_ip = detect_lan_ip()
    print("\n============================================================")
    print("  ArxivDigest-Pro 电脑桌面 App 已启动（独立 PC / 手机双端架构）")
    print(f"  电脑端地址：{desktop_url}")
    if args.host in ("0.0.0.0", "::"):
        print(f"  局域网手机地址：http://{lan_ip}:{active_port}/mobile")
    print("  公网 HTTPS 跨网地址与二维码请在 App 内「跨网连手机」一键开启")
    print("============================================================\n")

    def _cleanup() -> None:
        try:
            app.state.tunnel.stop()
        except Exception:
            pass
        sched = app.state.runtime_state.get("scheduler")
        if sched is not None:
            try:
                sched.shutdown(wait=False)
            except Exception:
                pass
        server.should_exit = True

    try:
        try:
            import webview

            win_w, win_h = _desktop_window_size()
            webview.create_window(
                title="ArxivDigest-Pro · 空间玻璃科研工作台",
                url=desktop_url,
                width=win_w,
                height=win_h,
                min_size=(1024, 680),
            )
            webview.start()
        except ImportError:
            print("未检测到 pywebview（可运行 pip install pywebview 启用独立桌面窗口），已自动在浏览器打开。")
            webbrowser.open(desktop_url)
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                pass
    finally:
        _cleanup()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        try:
            log_dir = _user_data_dir()
            os.makedirs(log_dir, exist_ok=True)
            with open(os.path.join(log_dir, "crash.log"), "a", encoding="utf-8") as fh:
                fh.write("\n" + time.strftime("%Y-%m-%d %H:%M:%S") + "\n")
                fh.write(traceback.format_exc())
        except OSError:
            pass
        raise
