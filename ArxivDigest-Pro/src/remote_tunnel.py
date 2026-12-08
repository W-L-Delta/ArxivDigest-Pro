"""
Cross-network remote tunnel manager so your phone (on 4G/5G or any different Wi-Fi)
can connect directly to your PC's ArxivDigest-Pro backend without router port forwarding.

Supported providers (auto-detected in order):
  1. cloudflared (Cloudflare Quick Tunnel -> free instant https://*.trycloudflare.com, no account needed)
  2. tailscale   (Tailscale private IP / MagicDNS -> permanent encrypted 100.x.x.x:port)
  3. ngrok       (if NGROK_AUTHTOKEN is set and ngrok CLI is installed)
"""
import atexit
import logging
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from typing import Any, Dict, Optional

import requests

logger = logging.getLogger(__name__)

TRYCLOUDFLARE_RE = re.compile(r"https://[a-zA-Z0-9\-]+\.trycloudflare\.com")
NGROK_RE = re.compile(r"https://[a-zA-Z0-9\-\.]+\.ngrok(?:-free)?\.(?:app|io)")

CLOUDFLARED_URLS = {
    ("Windows", "AMD64"): "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe",
    ("Windows", "ARM64"): "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-arm64.exe",
    ("Darwin", "x86_64"): "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-darwin-amd64.tgz",
    ("Darwin", "arm64"): "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-darwin-arm64.tgz",
    ("Linux", "x86_64"): "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64",
    ("Linux", "aarch64"): "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-arm64",
}

_custom_base_dir: str = ""


def set_base_dir(path: str) -> None:
    """Set writable base directory for tunnel config and auto-downloaded cloudflared binary."""
    global _custom_base_dir
    _custom_base_dir = str(path or "").strip()


def _win_no_window() -> Dict[str, Any]:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def _edition_root() -> str:
    if _custom_base_dir:
        return _custom_base_dir
    env_dir = os.getenv("ADP_DATA_DIR", "").strip()
    if env_dir:
        return env_dir
    if getattr(sys, "frozen", False):
        return os.getcwd()
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _fixed_config_path() -> str:
    return os.path.join(_edition_root(), "data", "remote_tunnel.json")


def load_fixed_config() -> Dict[str, str]:
    """Fixed-address settings, so the phone always uses the same URL.

    A Cloudflare Quick Tunnel hands out a brand new random hostname every single time, which
    means re-scanning a QR code and re-bookmarking on every launch. A named tunnel (or an
    ngrok reserved domain) keeps one permanent address.
    """
    cfg: Dict[str, str] = {
        "provider": os.getenv("TUNNEL_FIXED_PROVIDER", "").strip().lower(),
        "token": os.getenv("CLOUDFLARE_TUNNEL_TOKEN", "").strip() or os.getenv("NGROK_AUTHTOKEN", "").strip(),
        "hostname": os.getenv("CLOUDFLARE_HOSTNAME", "").strip() or os.getenv("NGROK_DOMAIN", "").strip(),
    }
    try:
        import json

        with open(_fixed_config_path(), "r", encoding="utf-8") as f:
            saved = json.load(f) or {}
        for k in ("provider", "token", "hostname"):
            if not cfg[k] and str(saved.get(k) or "").strip():
                cfg[k] = str(saved[k]).strip()
    except Exception:
        pass
    if not cfg["provider"]:
        cfg["provider"] = "ngrok" if cfg["hostname"].endswith((".ngrok.app", ".ngrok.io", ".ngrok.dev")) else "cloudflared"
    return cfg


def save_fixed_config(provider: str, token: str, hostname: str) -> Dict[str, str]:
    import json

    cfg = {
        "provider": (provider or "").strip().lower(),
        "token": (token or "").strip(),
        "hostname": (hostname or "").strip().replace("https://", "").replace("http://", "").rstrip("/"),
    }
    path = _fixed_config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return cfg


def _bin_dir() -> str:
    """Where a locally downloaded cloudflared binary is kept (writable directory)."""
    return os.path.join(_edition_root(), "bin")


def ensure_cloudflared() -> str:
    """Return a usable cloudflared path, downloading the official binary if needed.

    Requiring the user to install cloudflared by hand was the single biggest reason the
    cross-network feature "didn't work"; this makes it a one-click operation.
    """
    found = shutil.which("cloudflared")
    if found:
        return found

    local = os.path.join(_bin_dir(), "cloudflared.exe" if platform.system() == "Windows" else "cloudflared")
    if os.path.isfile(local) and os.access(local, os.X_OK):
        return local

    key = (platform.system(), platform.machine())
    url = CLOUDFLARED_URLS.get(key)
    if not url:
        logger.warning("No cloudflared build known for %s", key)
        return ""

    os.makedirs(_bin_dir(), exist_ok=True)
    tmp = local + ".download"
    try:
        logger.info("Downloading cloudflared from %s ...", url)
        with requests.get(url, stream=True, timeout=120) as resp:
            resp.raise_for_status()
            with open(tmp, "wb") as f:
                for chunk in resp.iter_content(chunk_size=1 << 16):
                    if chunk:
                        f.write(chunk)
        if url.endswith(".tgz"):
            import tarfile

            with tarfile.open(tmp) as tar:
                member = next((m for m in tar.getmembers() if m.name.endswith("cloudflared")), None)
                if member is None:
                    raise RuntimeError("压缩包里没有 cloudflared")
                with tar.extractfile(member) as src, open(local, "wb") as dst:  # type: ignore[union-attr]
                    shutil.copyfileobj(src, dst)
            os.remove(tmp)
        else:
            os.replace(tmp, local)
        os.chmod(local, os.stat(local).st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
        return local
    except Exception as err:  # noqa: BLE001
        logger.warning("cloudflared download failed: %s", err)
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
        return ""


def verify_public_url(url: str, timeout: float = 25.0, attempts: int = 8) -> Dict[str, Any]:
    """Confirm the tunnel really reaches this app before telling the user it is ready."""
    if not url:
        return {"ok": False, "error": "没有可验证的地址"}
    last = ""
    for i in range(attempts):
        try:
            resp = requests.get(f"{url.rstrip('/')}/api/auth-status", timeout=timeout / max(1, attempts) + 4)
            if resp.status_code == 200:
                return {"ok": True, "status_code": 200, "attempts": i + 1}
            last = f"HTTP {resp.status_code}"
        except Exception as err:  # noqa: BLE001
            last = str(err)
        time.sleep(1.5)
    return {"ok": False, "error": last}


class RemoteTunnelManager:
    """Manages an on-demand HTTPS tunnel to localhost:<port> for cross-WiFi phone access."""

    def __init__(self, port: int = 8080) -> None:
        self.port = port
        self._proc: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()
        self._gen: int = 0
        self.provider: str = ""
        self.public_url: str = ""
        self.status: str = "stopped"  # stopped | starting | running | error
        self.error: str = ""
        self.verified: bool = False
        self.verify_error: str = ""
        self.fixed_mode: bool = False
        atexit.register(self._safe_atexit_stop)

    def _safe_atexit_stop(self) -> None:
        try:
            self.stop()
        except Exception:
            pass

    def detect_available_providers(self) -> Dict[str, bool]:
        local_cf = os.path.join(_bin_dir(), "cloudflared.exe" if platform.system() == "Windows" else "cloudflared")
        return {
            "cloudflared": bool(shutil.which("cloudflared") or os.path.isfile(local_cf)),
            "tailscale": shutil.which("tailscale") is not None,
            "ngrok": shutil.which("ngrok") is not None,
        }

    def get_tailscale_url(self) -> str:
        """If Tailscale is installed and connected, return its permanent private IP URL."""
        if shutil.which("tailscale") is None:
            return ""
        try:
            out = subprocess.check_output(
                ["tailscale", "ip", "-4"], text=True, timeout=4, stderr=subprocess.DEVNULL
            ).strip()
            ip = out.splitlines()[0].strip() if out else ""
            if ip:
                return f"http://{ip}:{self.port}"
        except Exception:
            pass
        return ""

    def fixed_url(self) -> str:
        cfg = load_fixed_config()
        host = cfg.get("hostname", "")
        return f"https://{host}" if host else ""

    def get_info(self) -> Dict[str, Any]:
        return {
            "fixed": bool(self.fixed_url()),
            "status": self.status,
            "provider": self.provider,
            "public_url": self.public_url,
            "error": self.error,
            "verified": self.verified,
            "verify_error": self.verify_error,
            "tailscale_url": self.get_tailscale_url(),
            "available_providers": self.detect_available_providers(),
        }

    def start(self, preferred: str = "auto", wait_seconds: float = 12.0) -> Dict[str, Any]:
        with self._lock:
            if self.status == "running" and self.public_url:
                return self.get_info()
            self._stop_locked()
            self.status = "starting"
            self.error = ""
            self.public_url = ""

            avail = self.detect_available_providers()
            chosen = preferred.lower().strip()
            fixed = load_fixed_config()
            if chosen in ("auto", "fixed") and fixed["hostname"] and fixed["token"]:
                chosen = fixed["provider"] or "cloudflared"
                self.fixed_mode = True
            else:
                self.fixed_mode = False
            if chosen == "auto":
                if avail["cloudflared"] or ensure_cloudflared():
                    chosen = "cloudflared"
                elif self.get_tailscale_url():
                    chosen = "tailscale"
                elif avail["ngrok"]:
                    chosen = "ngrok"
                else:
                    self.status = "error"
                    self.error = (
                        "未检测到 cloudflared / tailscale / ngrok。"
                        "推荐安装免费的 cloudflared（Mac: brew install cloudflared；"
                        "Windows: winget install Cloudflare.cloudflared）后即可一键开启跨 Wi-Fi 远程直连。"
                    )
                    return self.get_info()

            if chosen == "tailscale":
                ts_url = self.get_tailscale_url()
                if ts_url:
                    self.provider = "tailscale"
                    self.public_url = ts_url
                    self.status = "running"
                    return self.get_info()
                self.status = "error"
                self.error = "Tailscale 未登录或未连接，请先在电脑和手机登录 Tailscale。"
                return self.get_info()

            if chosen == "cloudflared" and self.fixed_mode:
                binary = ensure_cloudflared()
                if not binary:
                    self.status = "error"
                    self.error = "未找到 cloudflared，且自动下载失败。"
                    return self.get_info()
                self.provider = "cloudflared"
                self.public_url = f"https://{fixed['hostname']}"
                cmd = [binary, "tunnel", "--no-autoupdate", "run", "--token", fixed["token"]]
                self._launch_and_watch(cmd, TRYCLOUDFLARE_RE, wait_seconds, expect_url=self.public_url)
                return self.get_info()

            if chosen == "ngrok" and self.fixed_mode:
                if not avail["ngrok"]:
                    self.status = "error"
                    self.error = "未找到 ngrok 命令，无法使用固定域名。"
                    return self.get_info()
                self.provider = "ngrok"
                self.public_url = f"https://{fixed['hostname']}"
                cmd = [
                    "ngrok", "http", str(self.port), "--log=stdout",
                    "--authtoken", fixed["token"], "--domain", fixed["hostname"],
                ]
                self._launch_and_watch(cmd, NGROK_RE, wait_seconds, expect_url=self.public_url)
                return self.get_info()

            if chosen == "cloudflared":
                binary = ensure_cloudflared()
                if not binary:
                    self.status = "error"
                    self.error = (
                        "未找到 cloudflared，且自动下载失败。"
                        "请手动安装：Mac: brew install cloudflared；Windows: winget install Cloudflare.cloudflared"
                    )
                    return self.get_info()
                self.provider = "cloudflared"
                cmd = [
                    binary,
                    "tunnel",
                    "--no-autoupdate",
                    "--url",
                    f"http://127.0.0.1:{self.port}",
                ]
                self._launch_and_watch(cmd, TRYCLOUDFLARE_RE, wait_seconds)
                return self.get_info()

            if chosen == "ngrok":
                if not avail["ngrok"]:
                    self.status = "error"
                    self.error = "未找到 ngrok 命令。"
                    return self.get_info()
                self.provider = "ngrok"
                cmd = ["ngrok", "http", str(self.port), "--log=stdout"]
                token = os.getenv("NGROK_AUTHTOKEN", "").strip()
                if token:
                    cmd += ["--authtoken", token]
                self._launch_and_watch(cmd, NGROK_RE, wait_seconds)
                return self.get_info()

            self.status = "error"
            self.error = f"不支持的隧道类型: {chosen}"
            return self.get_info()

    def _spawn_verify(self, url: str, gen: int) -> None:
        def _verify() -> None:
            res = verify_public_url(url)
            with self._lock:
                if self._gen != gen or self.public_url != url:
                    return
                self.verified = bool(res.get("ok"))
                self.verify_error = "" if self.verified else str(res.get("error", ""))
                if self.verified:
                    self.status = "running"
                    self.error = ""
                else:
                    self.status = "error"
                    short = self.verify_error.split("(Caused by")[-1].strip(" )")[:120]
                    self.error = (
                        f"隧道地址已生成，但外网实测访问不通（{short or self.verify_error[:120]}）。"
                        "请确认本机防火墙 / 杀毒软件没有拦截 cloudflared，然后点「重新连接」重试。"
                    )

        threading.Thread(target=_verify, daemon=True).start()

    def _launch_and_watch(
        self, cmd: list, url_pattern: re.Pattern, wait_seconds: float, expect_url: str = ""
    ) -> None:
        self._gen += 1
        gen = self._gen
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                **_win_no_window(),
            )
            self._proc = proc
        except Exception as err:
            self.status = "error"
            self.error = f"启动隧道进程失败: {err}"
            return

        found_event = threading.Event()
        verify_started = {"flag": False}
        if expect_url:
            found_event.set()

        def _reader() -> None:
            assert proc.stdout is not None
            try:
                for line in proc.stdout:
                    m = url_pattern.search(line)
                    if m:
                        discovered = m.group(0)
                        should_verify = False
                        with self._lock:
                            if self._gen != gen:
                                return
                            if not self.public_url:
                                self.public_url = discovered
                                self.status = "starting"
                                self.error = ""
                                found_event.set()
                                if not verify_started["flag"]:
                                    verify_started["flag"] = True
                                    should_verify = True
                                logger.info("Remote tunnel URL discovered (%s): %s", self.provider, self.public_url)
                        if should_verify:
                            self._spawn_verify(discovered, gen)
            finally:
                rc = proc.poll()
                with self._lock:
                    if self._gen == gen and rc is not None and self.status in ("starting", "running"):
                        self.status = "error"
                        self.verified = False
                        self.error = f"{self.provider} 隧道进程已退出（code={rc}），请重新连接。"

        threading.Thread(target=_reader, daemon=True).start()
        if not expect_url:
            # Release lock while waiting so _reader can update state cleanly
            self._lock.release()
            try:
                found_event.wait(timeout=wait_seconds)
            finally:
                self._lock.acquire()

        if self._gen != gen:
            return

        if not self.public_url:
            if proc.poll() is not None:
                self.status = "error"
                self.error = f"{self.provider} 进程提前退出，请检查网络连接。"
            else:
                self.status = "starting"
                self.error = "正在建立公网 HTTPS 隧道，请几秒后刷新连接信息。"
            return

        self.verified = False
        self.verify_error = ""
        if not verify_started["flag"]:
            verify_started["flag"] = True
            self._spawn_verify(self.public_url, gen)

    def _stop_locked(self) -> None:
        self._gen += 1
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=3)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None
        self.status = "stopped"
        self.public_url = ""
        self.provider = ""
        self.error = ""
        self.verified = False
        self.verify_error = ""

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            self._stop_locked()
            return self.get_info()
