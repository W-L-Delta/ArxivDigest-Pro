"""
ArxivDigest-Pro Visual Web Admin Dashboard & Mobile PWA.

Capabilities
  - Unlimited real-time paper feed (arXiv / Hugging Face / Hexagon) with true pagination
  - On-demand deep review (评分机制 / 创新核心点 / 是否 solid / 是否工程拼接)
  - PaperSwipe (探探) + ArxivTok (抖音) + Paperscape galaxy (星河) + snarXiv mini game
  - Academic poster -> **PDF** download, explainer video (self-collected materials, no AI video gen)
  - Explicit email push with PDF attachment + every required section, with real delivery report
  - Real-time notes & comments synced between phone and PC
  - Cross-WiFi remote tunnel + QR code
"""
import argparse
from contextlib import asynccontextmanager
import ctypes
import datetime
import glob
import hashlib
import hmac
import html
import io
import json
import logging
import os
import platform
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

import pytz
import yaml
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(CURRENT_DIR)
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

from action import run_pipeline
from announcements import AnnouncementStore
from arxiv_taxonomy import COMMON_CATEGORIES, normalize_categories
from galaxy import build_galaxy
from idea_checker import check_idea_novelty, check_idea_novelty_offline
from live_feed import build_feed, clean_arxiv_id, find_paper_anywhere, seed_resources_from_text
from llm_client import LLMClient, is_placeholder_value
from media_studio import (
    build_fallback_storyboard,
    collect_video_materials,
    generate_academic_poster_pdf,
    generate_video_storyboard,
    render_explainer_video,
)
import gmail_pusher
from notifier import diagnose_smtp, dispatch_notifications, resolve_smtp_config, smtp_status
from notes_store import NotesStore
from paper_analyzer import AnalysisCache, analyze_paper
from prompt_configurator import parse_user_prompt_to_config, save_config_with_backup
from remote_tunnel import RemoteTunnelManager, load_fixed_config, save_fixed_config
from renderer import render_html_digest, render_markdown_digest
from snarxiv_game import build_round
from social_buzz import ECOSYSTEM_TOOLS, build_paper_ecosystem_links, get_social_buzz_feed

try:  # Math edition only
    from download_hexagon_papers import get_hexagon_papers
except ImportError:  # pragma: no cover - AI edition
    get_hexagon_papers = None

try:  # Math edition only
    from download_hexagon_papers import fetch_hexagon_work
except ImportError:  # pragma: no cover - AI edition
    fetch_hexagon_work = None

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("arxiv_web_dashboard")


def _resolve_static(name: str) -> str:
    bundle_dir = getattr(sys, "_MEIPASS", "") or ""
    candidates = [os.path.join(CURRENT_DIR, name)]
    if bundle_dir:
        candidates.append(os.path.join(bundle_dir, name))
        candidates.append(os.path.join(bundle_dir, "src", name))
    for path in candidates:
        if os.path.exists(path):
            return path
    return os.path.join(CURRENT_DIR, name)


PWA_ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">
  <rect width="512" height="512" rx="112" fill="#0f172a"/>
  <rect x="44" y="44" width="424" height="424" rx="84" fill="none" stroke="#38bdf8" stroke-width="14" opacity="0.35"/>
  <path d="M148 360 L256 124 L364 360" fill="none" stroke="#38bdf8" stroke-width="34" stroke-linecap="round" stroke-linejoin="round"/>
  <line x1="186" y1="286" x2="326" y2="286" stroke="#10b981" stroke-width="28" stroke-linecap="round"/>
  <circle cx="256" cy="124" r="20" fill="#10b981"/>
</svg>"""

SERVICE_WORKER_JS = """const CACHE_NAME = 'arxiv-digest-pro-v9';
self.addEventListener('install', (event) => { self.skipWaiting(); });
self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k.startsWith('arxiv-digest-pro-') && k !== CACHE_NAME).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});
self.addEventListener('fetch', (event) => {
  event.respondWith(fetch(event.request, { cache: 'no-store' }).catch(() => caches.match(event.request)));
});
"""

_MOBILE_PHONE_UA_RE = re.compile(
    r"(iphone|ipod|windows phone|blackberry|opera mini|mobile safari|android.*mobile)",
    re.I,
)
_TABLET_UA_RE = re.compile(r"(ipad|tablet|playbook|silk)", re.I)


def _is_mobile_phone_ua(user_agent: str) -> bool:
    """Return True only for handheld phones; desktops and iPads/tablets get desktop_ui.html."""
    ua = str(user_agent or "")
    if not ua or _TABLET_UA_RE.search(ua):
        return False
    return bool(_MOBILE_PHONE_UA_RE.search(ua))


def _dump_model(model: BaseModel) -> Dict[str, Any]:
    if hasattr(model, "model_dump"):
        return model.model_dump()
    return model.dict()


def _model_fields_set(model: BaseModel) -> set:
    if hasattr(model, "model_fields_set"):
        return set(model.model_fields_set)
    return set(getattr(model, "__fields_set__", set()))


def detect_lan_ip() -> str:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(1.0)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
        return ip
    except Exception:
        return "127.0.0.1"


def _make_auth_token(password: str) -> str:
    return hmac.new(password.encode("utf-8"), b"arxiv-digest-pro-session", hashlib.sha256).hexdigest()


_PROXY_FORWARD_HEADERS = (
    "cf-connecting-ip",
    "cf-ray",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-real-ip",
    "forwarded",
    "ngrok-trace-id",
)
_LOCAL_HOSTS = ("127.0.0.1", "::1", "localhost")


def _extract_host_without_port(host_header: str) -> str:
    raw = (host_header or "").strip().lower()
    if not raw:
        return ""
    if raw.startswith("["):
        end = raw.find("]")
        return raw[1:end] if end != -1 else raw
    if ":" in raw:
        return raw.rsplit(":", 1)[0]
    return raw


def _is_direct_local_request(request: Request) -> bool:
    """
    Return True ONLY when the request directly originates from the local machine itself.

    Crucial security fix: cloudflared / ngrok tunnels proxy external internet traffic to
    127.0.0.1:<port>, so checking request.client.host alone wrongly treats every remote
    internet caller as local. We therefore reject any request carrying reverse-proxy
    forwarding headers or a non-loopback Host header.
    """
    client_host = (request.client.host if request.client else "").strip().lower()
    if client_host not in _LOCAL_HOSTS:
        return False
    for hdr in _PROXY_FORWARD_HEADERS:
        if request.headers.get(hdr):
            return False
    host_only = _extract_host_without_port(request.headers.get("host", ""))
    if host_only and host_only not in _LOCAL_HOSTS:
        return False
    return True


def _client_rate_key(request: Request) -> str:
    for hdr in ("cf-connecting-ip", "x-forwarded-for", "x-real-ip"):
        val = (request.headers.get(hdr) or "").strip()
        if val:
            return val.split(",")[0].strip()
    return (request.client.host if request.client else "unknown") or "unknown"


def _sanitize_env_value(val: str) -> str:
    """Strip CR/LF/NUL to prevent .env newline injection."""
    return re.sub(r"[\r\n\x00]+", "", str(val or "")).strip()


def _open_url_in_browser(url: str) -> Dict[str, Any]:
    """在系统默认浏览器里打开 http(s) 链接；返回真实结果，绝不静默失败。"""
    import shutil as _shutil

    if not re.match(r"^https?://", url or "", re.I):
        return {"opened": False, "error": "只允许 http/https 链接"}
    system = platform.system()
    if system == "Darwin":
        exe, args = "/usr/bin/open", ["/usr/bin/open", url]
    elif system == "Windows":
        exe, args = None, None
    else:
        exe = _shutil.which("xdg-open")
        args = [exe, url] if exe else None
    try:
        if system == "Windows":
            os.startfile(url)  # type: ignore[attr-defined]
            return {"opened": True, "error": ""}
        if not args:
            return {"opened": False, "error": "找不到 xdg-open，请手动复制链接"}
        proc = subprocess.run(args, capture_output=True, text=True, timeout=10)
        return {"opened": proc.returncode == 0, "error": (proc.stderr or "").strip()[:300]}
    except Exception as err:  # noqa: BLE001
        return {"opened": False, "error": f"{type(err).__name__}: {err}"[:300]}


def _open_local_path_on_pc(path: str) -> Dict[str, Any]:
    system = platform.system()
    try:
        if system == "Darwin":
            proc = subprocess.run(["/usr/bin/open", path], capture_output=True, text=True, timeout=10)
            return {"opened": proc.returncode == 0, "error": (proc.stderr or "").strip()[:300]}
        elif system == "Windows":
            os.startfile(path)  # type: ignore[attr-defined]
            return {"opened": True, "error": ""}
        else:
            exe = shutil.which("xdg-open")
            if not exe:
                return {"opened": False, "error": "找不到 xdg-open"}
            proc = subprocess.run([exe, path], capture_output=True, text=True, timeout=10)
            return {"opened": proc.returncode == 0, "error": (proc.stderr or "").strip()[:300]}
    except Exception as err:  # noqa: BLE001
        logger.warning("Failed to open local path %s: %s", path, err)
        return {"opened": False, "error": f"{type(err).__name__}: {err}"[:300]}


# --------------------------------------------------------------------------- request models
class PromptUpdateRequest(BaseModel):
    prompt: str
    apply: bool = False


class EnvSettingsRequest(BaseModel):
    openai_api_key: Optional[str] = None
    openai_base_url: Optional[str] = None
    email_to: Optional[str] = None
    smtp_host: Optional[str] = None
    smtp_port: Optional[str] = None
    smtp_user: Optional[str] = None
    smtp_pass: Optional[str] = None
    clear_api_key: bool = False
    clear_smtp_pass: bool = False


class ConfigSaveRequest(BaseModel):
    mode: Optional[str] = None
    sources: Optional[List[str]] = None
    categories: List[str]
    interest: str
    extra_requirements: str = ""
    top_k: Optional[int] = None
    pass_threshold: Optional[float] = None
    enable_fulltext_method_check: Optional[bool] = None
    fetch_code_and_weights: Optional[bool] = None
    download_pdfs: Optional[bool] = None
    attach_pdfs_to_email: Optional[bool] = None
    max_email_attachment_mb: Optional[float] = None
    stage1_model: Optional[str] = None
    stage2_model: Optional[str] = None
    schedule_hour: Optional[int] = None
    schedule_minute: Optional[int] = None
    schedule_timezone: Optional[str] = None


class AnnouncementReadRequest(BaseModel):
    id: str = ""
    all: bool = False


class RunTriggerRequest(BaseModel):
    dry_run: bool = False
    custom_prompt: str = ""


class LoginRequest(BaseModel):
    password: str
    email: str = ""


class RemoteAuthUpdate(BaseModel):
    email: str = ""
    password: str = ""


class SyncViewRequest(BaseModel):
    tab: str = "digest"
    date: str = ""
    source: str = "mobile"


class OpenLocalPdfRequest(BaseModel):
    date: str
    filename: str = ""


class TunnelStartRequest(BaseModel):
    provider: str = "auto"


class GmailClientRequest(BaseModel):
    client_id: str
    client_secret: str


class GmailPushRequest(BaseModel):
    paper_id: str = ""
    date: str = ""
    subject: str = ""
    attach_pdf: bool = True
    deliver_to_inbox: bool = True


class FixedTunnelRequest(BaseModel):
    provider: str = "cloudflared"
    token: str = ""
    hostname: str = ""


class NoteSaveRequest(BaseModel):
    note: str


class CommentCreateRequest(BaseModel):
    author: str = "我"
    content: str


class IdeaCheckRequest(BaseModel):
    idea: str


class PaperRefRequest(BaseModel):
    paper_id: str
    date: str = ""
    force: bool = False


class MediaGenerateRequest(BaseModel):
    paper_id: str
    date: str = ""
    speed: float = 1.5
    style: str = "cyber_dark"
    narrative: str = "core_60s"
    aspect_ratio: str = "9:16"
    focus: str = "innovation_vs_stitch"
    subtitle_style: str = "highlight_bar"
    voice_tone: str = "energetic"
    custom_prompt: str = ""
    voice_over: bool = False
    voice: str = "alloy"


class EmailSendRequest(BaseModel):
    paper_id: str = ""
    date: str = ""
    attach_pdf: bool = True
    subject: str = ""


class DigestEmailRequest(BaseModel):
    date: str
    attach_pdfs: bool = True


class LikeAndEmailRequest(BaseModel):
    date: str = ""
    paper_id: str
    source_mode: str = "tok"  # tok (抖音喜欢) or swipe (探探待精读)
    title: str = ""
    url: str = ""
    score: float = 0.0
    summary: str = ""
    review_content: str = ""
    send_email: bool = True


class ReadingListAddRequest(BaseModel):
    paper_id: str
    title: str
    url: str = ""
    score: float = 0.0


class AutoPushConfigRequest(BaseModel):
    enabled: bool = False
    channel: str = "gmail"  # gmail | local | smtp
    mode: str = "daily"  # on_like | daily
    hour: int = 8
    minute: int = 30
    attach_pdf: bool = True
    max_papers: int = 8


class AutoPushRunRequest(BaseModel):
    channel: str = ""
    attach_pdf: Optional[bool] = None
    paper_ids: List[str] = []
    resend_all: bool = False


def create_app(
    config_path: Optional[str] = None,
    enable_scheduler: bool = False,
    port: int = 8080,
    dashboard_password: Optional[str] = None,
    edition: str = "web",
    auto_start_tunnel: bool = False,
    tunnel_provider: str = "auto",
    bind_host: str = "127.0.0.1",
) -> FastAPI:
    load_dotenv()
    cfg_path = os.path.abspath(config_path or os.path.join(ROOT_DIR, "config.yaml"))

    # ---- 双配置（AI / 数学）安全解析：支持双文件独立切换，也兼容自定义 --config 单文件 ----
    _CFG_DIR = os.path.dirname(cfg_path)
    _CFG_BASENAME = os.path.basename(cfg_path)
    _MODE_FILE = os.path.join(_CFG_DIR, "active_mode.txt")
    _CFG_BY_MODE = {"standard": "config.yaml", "math": "config.math.yaml"}
    _IS_CUSTOM_CFG = _CFG_BASENAME not in _CFG_BY_MODE.values()
    _cfg_lock = threading.Lock()

    def _read_yaml_safe(path: str) -> Dict[str, Any]:
        with open(path, "r", encoding="utf-8") as _fh:
            data = yaml.safe_load(_fh)
        if data is None:
            return {}
        if not isinstance(data, dict):
            raise ValueError(f"配置文件格式无效（非 YAML 对象）：{path}")
        return data

    def _copy_mode_template(mode_name: str) -> str:
        target_name = _CFG_BY_MODE[mode_name]
        dst = os.path.join(_CFG_DIR, target_name)
        if os.path.isfile(dst):
            return dst
        for root_cand in (getattr(sys, "_MEIPASS", "") or "", ROOT_DIR):
            if not root_cand:
                continue
            src = os.path.join(root_cand, target_name)
            if os.path.isfile(src) and os.path.abspath(src) != os.path.abspath(dst):
                try:
                    os.makedirs(_CFG_DIR, exist_ok=True)
                    shutil.copyfile(src, dst)
                    return dst
                except OSError:
                    pass
        return dst

    def _has_dual_mode_files() -> bool:
        return (
            not _IS_CUSTOM_CFG
            and os.path.isfile(os.path.join(_CFG_DIR, "config.yaml"))
            and os.path.isfile(os.path.join(_CFG_DIR, "config.math.yaml"))
        )

    def _active_mode() -> str:
        if _IS_CUSTOM_CFG:
            try:
                raw = _read_yaml_safe(cfg_path)
                return "math" if str(raw.get("mode", "")).strip().lower() == "math" else "standard"
            except Exception:
                return "standard"
        try:
            with open(_MODE_FILE, "r", encoding="utf-8") as _fh:
                _m = _fh.read().strip()
            if _m in _CFG_BY_MODE:
                return _m
        except OSError:
            pass
        try:
            raw = _read_yaml_safe(cfg_path)
            return "math" if str(raw.get("mode", "")).strip().lower() == "math" else "standard"
        except Exception:
            return "standard"

    def _active_cfg_path() -> str:
        if _IS_CUSTOM_CFG:
            return cfg_path
        m = _active_mode()
        cand = os.path.join(_CFG_DIR, _CFG_BY_MODE[m])
        if os.path.isfile(cand):
            return cand
        # Single-file directory (e.g. test temp dir with only config.yaml): stay on cfg_path safely
        if os.path.isfile(cfg_path):
            return cfg_path
        return _copy_mode_template(m)

    desktop_ui_path = _resolve_static("desktop_ui.html")
    mobile_ui_path = _resolve_static("mobile_ui.html")
    legacy_ui_path = _resolve_static("spatial_ui.html")

    def _load_cfg() -> Dict[str, Any]:
        return _read_yaml_safe(_active_cfg_path())

    def _resolve_dir(raw_dir: str) -> str:
        if os.path.isabs(raw_dir):
            return raw_dir
        return os.path.normpath(os.path.join(_CFG_DIR, raw_dir))

    def _output_dir() -> str:
        return _resolve_dir(_load_cfg().get("output", {}).get("dir", "./outputs"))

    def _data_dir() -> str:
        return _resolve_dir(_load_cfg().get("output", {}).get("data_dir", "./data"))

    announcements = AnnouncementStore(
        state_file=os.path.join(_data_dir(), "read_announcements.json"),
        local_manifest_path=os.path.join(getattr(sys, "_MEIPASS", ROOT_DIR), "announcements.json"),
        current_version="4.3.0",
    )

    # Point gmail_pusher & remote_tunnel at writable runtime dirs (never _MEIPASS)
    gmail_pusher.set_data_dir(_data_dir())
    from remote_tunnel import set_base_dir as _set_tunnel_base_dir

    _set_tunnel_base_dir(_CFG_DIR)

    explicit_no_password = dashboard_password == ""
    auth_state: Dict[str, Any] = {
        "password": (
            dashboard_password
            if dashboard_password is not None
            else os.getenv("DASHBOARD_PASSWORD", "").strip()
        ),
        "auto_generated": False,
        "email": "",
    }
    auth_file = os.path.join(_data_dir(), "remote_auth.json")
    login_failures: Dict[str, List[float]] = {}
    login_failures_lock = threading.Lock()
    # Random revocable session store: token -> expires_at (unix ts)
    sessions: Dict[str, float] = {}
    sessions_lock = threading.Lock()
    SESSION_TTL_SEC = 30 * 24 * 3600

    def _issue_session() -> str:
        tok = secrets.token_urlsafe(32)
        now = time.time()
        with sessions_lock:
            for k in [k for k, exp in sessions.items() if exp <= now]:
                sessions.pop(k, None)
            sessions[tok] = now + SESSION_TTL_SEC
        return tok

    def _is_valid_session(tok: str) -> bool:
        if not tok:
            return False
        now = time.time()
        with sessions_lock:
            exp = sessions.get(tok)
            if exp is None:
                return False
            if exp <= now:
                sessions.pop(tok, None)
                return False
            return True

    def _revoke_session(tok: str) -> None:
        if not tok:
            return
        with sessions_lock:
            sessions.pop(tok, None)

    def _revoke_all_sessions() -> None:
        with sessions_lock:
            sessions.clear()

    def _has_proxy_headers(request: Request) -> bool:
        return any(request.headers.get(hdr) for hdr in _PROXY_FORWARD_HEADERS)

    def _is_local_admin_request(request: Request) -> bool:
        if _is_direct_local_request(request):
            return True
        if explicit_no_password and not _has_proxy_headers(request):
            return True
        return False

    def _require_local_admin(request: Request, msg: str = "该敏感配置仅允许在电脑本机操作") -> None:
        if not _is_local_admin_request(request):
            raise HTTPException(status_code=403, detail=msg)

    def _persist_auth() -> None:
        try:
            os.makedirs(os.path.dirname(auth_file), exist_ok=True)
            tmp = f"{auth_file}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(
                    {"email": auth_state["email"], "password": auth_state["password"]}, f, ensure_ascii=False
                )
            os.replace(tmp, auth_file)
            try:
                os.chmod(auth_file, 0o600)
            except OSError:
                pass
        except Exception as err:  # noqa: BLE001
            logger.warning("could not persist remote auth: %s", err)

    def _configured_email() -> str:
        """The mailbox configured on this PC (ignoring .env.template placeholders)."""
        cfg, _ = resolve_smtp_config()
        for value in (cfg.get("to_email", ""), cfg.get("username", "")):
            value = str(value or "").strip()
            if "@" in value and not is_placeholder_value(value):
                return value
        mail = _load_cfg().get("email", {})
        if isinstance(mail, dict):
            for value in (mail.get("to_email", ""), mail.get("username", "")):
                value = str(value or "").strip()
                if "@" in value and not is_placeholder_value(value):
                    return value
        return ""

    def _load_persisted_auth() -> None:
        if explicit_no_password:
            return
        if auth_state["password"]:
            auth_state["email"] = _configured_email()
            return
        try:
            with open(auth_file, "r", encoding="utf-8") as f:
                saved = json.load(f) or {}
        except Exception:
            saved = {}
        pwd = str(saved.get("password") or "").strip()
        if pwd:
            auth_state["password"] = pwd
            auth_state["auto_generated"] = True
        saved_email = str(saved.get("email") or "").strip()
        if is_placeholder_value(saved_email):
            saved_email = ""
        auth_state["email"] = _configured_email() or saved_email

    tunnel = RemoteTunnelManager(port=port)

    def _ensure_remote_password() -> None:
        if explicit_no_password:
            return
        if not auth_state["password"]:
            auth_state["password"] = secrets.token_urlsafe(8)[:10]
            auth_state["auto_generated"] = True
        if not auth_state["email"]:
            auth_state["email"] = _configured_email()
        _persist_auth()

    # Only auto-start tunnel when explicitly requested (CLI --no-tunnel / --tunnel none always wins).
    if auto_start_tunnel:
        use_provider = tunnel_provider
        fixed_cfg = load_fixed_config()
        if use_provider == "auto" and fixed_cfg.get("hostname") and fixed_cfg.get("token"):
            use_provider = "fixed"
        info = tunnel.start(preferred=use_provider)
        if info.get("status") in ("running", "starting") and info.get("provider") in ("cloudflared", "ngrok"):
            _ensure_remote_password()

    _load_persisted_auth()
    _ensure_remote_password()

    # Small in-process TTL cache. The mini-game and the buzz board re-scrape the network on
    # every open, which made a single quiz round take ~13s; caching keeps them instant while
    # still refreshing every few minutes.
    _memo: Dict[str, Any] = {}
    _memo_lock = threading.Lock()

    def _cached(key: str, ttl: float, producer):
        now = time.monotonic()
        with _memo_lock:
            hit = _memo.get(key)
            if hit and now - hit[0] < ttl:
                return hit[1]
        value = producer()
        with _memo_lock:
            _memo[key] = (time.monotonic(), value)
        return value

    def _mode() -> str:
        return str(_load_cfg().get("mode", "standard")).strip().lower()

    def _categories() -> List[str]:
        return normalize_categories(_load_cfg().get("categories", ["cs.AI", "cs.LG"]))

    def _sources() -> List[str]:
        cfg = _load_cfg()
        default = ["arxiv", "hexagon"] if _mode() == "math" else ["arxiv", "huggingface"]
        return [str(s).lower() for s in (cfg.get("sources") or default)]

    def _feed_key() -> str:
        """Identity of the current feed configuration, so cached pools follow settings changes."""
        return f"{_mode()}|{','.join(_categories())}|{','.join(_sources())}"

    notes_store = NotesStore(os.path.join(_data_dir(), "notes_comments.json"))
    analysis_cache = AnalysisCache(os.path.join(_data_dir(), "analysis_cache.json"))

    state: Dict[str, Any] = {
        "running": False,
        "last_run": None,
        "last_error": "",
        "logs": [],
        "scheduler": None,
        "scheduler_paused": False,
        "port": port,
        "bind_host": bind_host,
        "edition": edition,
        "sync_version": 0,
        "sync_event": None,
    }

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        try:
            yield
        finally:
            try:
                tunnel.stop()
            except Exception:
                pass
            sched = state.get("scheduler")
            if sched is not None:
                try:
                    sched.shutdown(wait=False)
                except Exception:
                    pass

    app = FastAPI(title="ArxivDigest-Pro Complete Research Studio", version="4.3.0", lifespan=_lifespan)
    app.state.tunnel = tunnel
    app.state.runtime_state = state

    run_lock = threading.Lock()
    analyze_lock = threading.Lock()

    def _emit_sync(event_type: str, payload: Dict[str, Any], message: str = "") -> None:
        state["sync_version"] += 1
        state["sync_event"] = {
            "version": state["sync_version"],
            "type": event_type,
            "payload": payload,
            "message": message,
            "timestamp": datetime.datetime.now(pytz.timezone("Asia/Shanghai")).isoformat(),
        }

    @app.middleware("http")
    async def auth_middleware(request: Request, call_next):
        pwd = auth_state["password"]
        if pwd and request.url.path.startswith("/api/"):
            open_paths = {"/api/login", "/api/logout", "/api/auth-status", "/api/gmail/callback", "/api/health"}
            is_local_pc = _is_direct_local_request(request)
            if request.url.path not in open_paths and not is_local_pc:
                cookie_token = request.cookies.get("adp_session", "")
                if not _is_valid_session(cookie_token):
                    return JSONResponse(status_code=401, content={"detail": "请输入后台访问口令"})
        return await call_next(request)

    def _append_log(msg: str) -> None:
        ts = datetime.datetime.now(pytz.timezone("Asia/Shanghai")).strftime("%H:%M:%S")
        state["logs"].append(f"[{ts}] {msg}")
        state["logs"] = state["logs"][-200:]

    def _execute_pipeline_bg(dry_run: bool = False, custom_prompt: str = "") -> None:
        with run_lock:
            if state["running"]:
                return
            state["running"] = True
            state["last_error"] = ""
            _append_log(f"开始执行任务（dry_run={dry_run}）...")
            _emit_sync("run_started", {"dry_run": dry_run}, "远端已触发论文抓取与评审任务")
        try:
            result = run_pipeline(
                config_path=_active_cfg_path(),
                custom_prompt=custom_prompt,
                save_prompt_changes=False,
                dry_run=dry_run,
            )
            state["last_run"] = result
            stats = result.get("stats", {})
            _append_log(f"执行完成：入选 {stats.get('accepted', 0)} 篇。")
            _emit_sync(
                "run_finished",
                {"date": result.get("date", ""), "accepted": stats.get("accepted", 0)},
                f"任务完成：今日入选 {stats.get('accepted', 0)} 篇",
            )
        except Exception as err:
            state["last_error"] = str(err)
            _append_log(f"执行失败：{err}")
            _emit_sync("run_error", {"error": str(err)}, f"任务执行失败：{err}")
        finally:
            state["running"] = False

    def _setup_or_reschedule() -> None:
        if not enable_scheduler:
            return
        try:
            from apscheduler.schedulers.background import BackgroundScheduler
            from apscheduler.triggers.cron import CronTrigger
        except ImportError:
            return
        cfg = _load_cfg()
        sc = cfg.get("schedule", {})
        tz = pytz.timezone(sc.get("timezone", "Asia/Shanghai"))
        sched = state.get("scheduler")
        if sched is None:
            sched = BackgroundScheduler(timezone=tz)
            sched.start()
            state["scheduler"] = sched
        sched.add_job(
            lambda: _execute_pipeline_bg(dry_run=False, custom_prompt=""),
            CronTrigger(hour=int(sc.get("hour", 8)), minute=int(sc.get("minute", 0)), timezone=tz),
            id="daily_arxiv_digest",
            replace_existing=True,
            max_instances=1,
            misfire_grace_time=1800,
        )
        if state.get("scheduler_paused"):
            sched.pause_job("daily_arxiv_digest")

    if enable_scheduler:
        _setup_or_reschedule()

    # -------------------- PWA & Independent Dual-Frontend Static Routes --------------------
    def _serve_html_file(path: str) -> Response:
        with open(path, "r", encoding="utf-8") as f:
            html_content = f.read()
        return HTMLResponse(
            content=html_content,
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )

    def _pick_desktop_file() -> str:
        return desktop_ui_path if os.path.isfile(desktop_ui_path) else legacy_ui_path

    def _pick_mobile_file() -> str:
        return mobile_ui_path if os.path.isfile(mobile_ui_path) else legacy_ui_path

    @app.get("/desktop", response_class=HTMLResponse)
    def serve_desktop_ui() -> Response:
        return _serve_html_file(_pick_desktop_file())

    @app.get("/mobile", response_class=HTMLResponse)
    def serve_mobile_ui() -> Response:
        return _serve_html_file(_pick_mobile_file())

    @app.get("/spatial", response_class=HTMLResponse)
    @app.get("/", response_class=HTMLResponse)
    def serve_auto_ui(request: Request) -> Response:
        if _is_mobile_phone_ua(request.headers.get("user-agent", "")):
            return _serve_html_file(_pick_mobile_file())
        return _serve_html_file(_pick_desktop_file())

    @app.get("/classic", response_class=HTMLResponse)
    def serve_classic_ui(request: Request) -> Response:
        return serve_auto_ui(request)

    @app.get("/api/health")
    def api_health() -> Dict[str, Any]:
        return {
            "app": "ArxivDigest-Pro",
            "version": "4.3.0",
            "edition": state["edition"],
            "mode": _mode(),
            "pid": os.getpid(),
            "port": state["port"],
        }

    @app.get("/assets/{asset_path:path}")
    def serve_asset(asset_path: str) -> FileResponse:
        """Serve bundled wallpapers, videos, and local KaTeX assets safely."""
        bundle_dir = getattr(sys, "_MEIPASS", "") or ""
        candidate_roots = [os.path.join(ROOT_DIR, "assets")]
        if bundle_dir:
            candidate_roots.append(os.path.join(bundle_dir, "assets"))
        rel = asset_path.replace("\\", "/").lstrip("/")
        if not rel or ".." in rel.split("/"):
            raise HTTPException(status_code=400, detail="非法资源路径")
        resolved = ""
        for root in candidate_roots:
            real_root = os.path.realpath(root)
            cand = os.path.realpath(os.path.join(real_root, rel))
            if (cand == real_root or cand.startswith(real_root + os.sep)) and os.path.isfile(cand):
                resolved = cand
                break
        if not resolved:
            raise HTTPException(status_code=404, detail="资源不存在")
        mtype = {
            ".mp4": "video/mp4",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".webp": "image/webp",
            ".svg": "image/svg+xml",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".woff2": "font/woff2",
            ".woff": "font/woff",
            ".ttf": "font/ttf",
        }.get(os.path.splitext(resolved)[1].lower(), "application/octet-stream")
        return FileResponse(resolved, media_type=mtype, headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/api/announcements")
    def get_announcements() -> JSONResponse:
        return JSONResponse(announcements.get_feed(), headers={"Cache-Control": "no-store"})

    @app.post("/api/announcements/read")
    def mark_announcements_read(req: AnnouncementReadRequest) -> Dict[str, Any]:
        return announcements.mark_read(ann_id=req.id, mark_all=req.all)

    @app.get("/manifest.json")
    def pwa_manifest() -> Dict[str, Any]:
        is_math = _mode() == "math"
        return {
            "name": "MathDigest-Pro 数学特化版" if is_math else "ArxivDigest-Pro 论文精选",
            "short_name": "MathDigest" if is_math else "ArxivDigest",
            "start_url": "/mobile",
            "scope": "/mobile",
            "display": "standalone",
            "orientation": "portrait",
            "background_color": "#080a0f",
            "theme_color": "#080a0f",
            "icons": [
                {"src": "/assets/app_icon.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
                {"src": "/assets/apple-touch-icon.png", "sizes": "180x180", "type": "image/png"},
            ],
        }

    @app.get("/sw.js")
    def service_worker() -> Response:
        return Response(
            content=SERVICE_WORKER_JS,
            media_type="application/javascript",
            headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
        )

    @app.get("/icon.svg")
    def pwa_icon() -> Response:
        return Response(content=PWA_ICON_SVG, media_type="image/svg+xml")

    @app.get("/api/system/battery")
    def get_system_battery() -> Dict[str, Any]:
        """Return real host device battery percentage & charging status (zero-popup on Windows)."""
        sys_name = platform.system()
        try:
            if sys_name == "Darwin":
                out = subprocess.check_output(["pmset", "-g", "batt"], text=True, timeout=2)
                m = re.search(r"(\d+)%", out)
                if m:
                    return {
                        "available": True,
                        "percent": int(m.group(1)),
                        "charging": ("charging" in out.lower() and "discharging" not in out.lower()) or "ac power" in out.lower(),
                    }
            elif sys_name == "Linux":
                for bat_dir in sorted(glob.glob("/sys/class/power_supply/BAT*")):
                    cap_f = os.path.join(bat_dir, "capacity")
                    st_f = os.path.join(bat_dir, "status")
                    if os.path.isfile(cap_f):
                        with open(cap_f, "r", encoding="utf-8") as fh:
                            pct = int(fh.read().strip())
                        st_txt = ""
                        if os.path.isfile(st_f):
                            with open(st_f, "r", encoding="utf-8") as fh:
                                st_txt = fh.read().strip().lower()
                        return {"available": True, "percent": pct, "charging": st_txt in ("charging", "full")}
            elif sys_name == "Windows":
                class _SYSTEM_POWER_STATUS(ctypes.Structure):
                    _fields_ = [
                        ("ACLineStatus", ctypes.c_byte),
                        ("BatteryFlag", ctypes.c_byte),
                        ("BatteryLifePercent", ctypes.c_byte),
                        ("SystemStatusFlag", ctypes.c_byte),
                        ("BatteryLifeTime", ctypes.c_ulong),
                        ("BatteryFullLifeTime", ctypes.c_ulong),
                    ]

                status = _SYSTEM_POWER_STATUS()
                if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
                    pct = int(status.BatteryLifePercent)
                    if 0 <= pct <= 100 and status.BatteryFlag != 128:
                        return {
                            "available": True,
                            "percent": pct,
                            "charging": status.ACLineStatus == 1 or bool(status.BatteryFlag & 8),
                        }
        except Exception:
            pass
        return {"available": False, "percent": None, "charging": False}

    # -------------------- Auth --------------------
    @app.get("/api/auth-status")
    def auth_status(request: Request) -> Dict[str, Any]:
        pwd = auth_state["password"]
        is_local_pc = _is_direct_local_request(request)
        if not pwd or is_local_pc:
            return {"auth_required": False, "authenticated": True, "is_local_pc": is_local_pc}
        cookie_token = request.cookies.get("adp_session", "")
        return {
            "auth_required": True,
            "authenticated": _is_valid_session(cookie_token),
            "is_local_pc": False,
            "email_required": bool((auth_state["email"] or "").strip()),
        }

    @app.post("/api/login")
    def login(req: LoginRequest, request: Request, response: Response) -> Dict[str, Any]:
        pwd = auth_state["password"]
        if not pwd:
            return {"status": "ok"}
        rate_key = _client_rate_key(request)
        now = time.monotonic()
        with login_failures_lock:
            recent = [t for t in login_failures.get(rate_key, []) if now - t < 60.0]
            if len(recent) >= 10:
                login_failures[rate_key] = recent
                raise HTTPException(status_code=429, detail="登录失败次数过多，请 1 分钟后再试")
        want_email = (auth_state["email"] or "").strip().lower()
        failed_detail = ""
        if want_email and req.email.strip().lower() != want_email:
            failed_detail = "邮箱不正确（请填写这台电脑上配置的邮箱）"
        elif not hmac.compare_digest(req.password.strip().encode("utf-8"), pwd.encode("utf-8")):
            # compare_digest() raises TypeError for non-ASCII str, so a Chinese
            # passcode used to turn every remote login into a 500 instead of a
            # clean 401/200. Compare bytes to stay constant-time for any input.
            failed_detail = "访问密码不正确"
        if failed_detail:
            with login_failures_lock:
                recent = [t for t in login_failures.get(rate_key, []) if now - t < 60.0]
                recent.append(now)
                login_failures[rate_key] = recent
            raise HTTPException(status_code=401, detail=failed_detail)
        with login_failures_lock:
            login_failures.pop(rate_key, None)
        is_https = (
            request.url.scheme == "https"
            or (request.headers.get("x-forwarded-proto") or "").lower() == "https"
        )
        session_tok = _issue_session()
        response.set_cookie(
            key="adp_session",
            value=session_tok,
            httponly=True,
            secure=is_https,
            samesite="lax",
            max_age=SESSION_TTL_SEC,
        )
        return {"status": "ok"}

    @app.post("/api/logout")
    def logout(request: Request, response: Response) -> Dict[str, Any]:
        _revoke_session(request.cookies.get("adp_session", ""))
        response.delete_cookie("adp_session")
        return {"status": "ok"}

    @app.get("/api/remote-auth")
    def remote_auth(request: Request) -> Dict[str, Any]:
        _require_local_admin(request, "只能在电脑本机查看登录凭据")
        return {
            "email": auth_state["email"],
            "password": auth_state["password"],
            "email_configured": bool(_configured_email()),
            "auto_generated": auth_state["auto_generated"],
        }

    @app.post("/api/remote-auth")
    def update_remote_auth(req: RemoteAuthUpdate, request: Request) -> Dict[str, Any]:
        _require_local_admin(request, "只能在电脑本机修改登录凭据")
        if req.password.strip():
            auth_state["password"] = req.password.strip()
            auth_state["auto_generated"] = False
            _revoke_all_sessions()
        auth_state["email"] = _configured_email() or req.email.strip()
        _persist_auth()
        return {
            "email": auth_state["email"],
            "password": auth_state["password"],
            "auto_generated": auth_state["auto_generated"],
        }

    # -------------------- Remote Tunnel & Sync --------------------
    @app.post("/api/tunnel/start")
    def start_remote_tunnel(req: TunnelStartRequest, request: Request) -> Dict[str, Any]:
        _require_local_admin(request, "只能在电脑本机开启公网隧道")
        info = tunnel.start(preferred=req.provider)
        if info.get("status") in ("running", "starting") and info.get("provider") in ("cloudflared", "ngrok"):
            _ensure_remote_password()
        return {
            "tunnel": info,
            "passcode_hint": auth_state["password"] if auth_state["auto_generated"] else "",
            "auth_enabled": bool(auth_state["password"]),
        }

    @app.get("/api/tunnel/fixed")
    def get_fixed_tunnel() -> Dict[str, Any]:
        cfg = load_fixed_config()
        return {
            "provider": cfg["provider"],
            "hostname": cfg["hostname"],
            "has_token": bool(cfg["token"]),
            "fixed_url": f"https://{cfg['hostname']}" if cfg["hostname"] else "",
        }

    @app.post("/api/tunnel/fixed")
    def set_fixed_tunnel(req: FixedTunnelRequest, request: Request) -> Dict[str, Any]:
        _require_local_admin(request, "只能在电脑本机设置固定地址")
        if not req.hostname.strip() or not req.token.strip():
            raise HTTPException(status_code=400, detail="固定域名和隧道令牌都要填")
        cfg = save_fixed_config(req.provider, req.token, req.hostname)
        tunnel.stop()
        info = tunnel.start(preferred="fixed")
        _ensure_remote_password()
        return {"fixed_url": f"https://{cfg['hostname']}", "tunnel": info}

    @app.post("/api/tunnel/stop")
    def stop_remote_tunnel(request: Request) -> Dict[str, Any]:
        _require_local_admin(request, "只能在电脑本机关闭公网隧道")
        return {"tunnel": tunnel.stop()}

    def _preferred_mobile_base_url(request: Request) -> tuple:
        lan_ip = detect_lan_ip()
        active_port = state["port"] or request.url.port or 8080
        lan_accessible = state.get("bind_host", "127.0.0.1") in ("0.0.0.0", "::", "")
        lan_url = f"http://{lan_ip}:{active_port}/mobile" if lan_accessible else ""
        t_info = tunnel.get_info()
        tunnel_url = t_info.get("public_url") if t_info.get("status") in ("running", "starting") else ""
        ts_url = t_info.get("tailscale_url") or ""
        if tunnel_url:
            preferred = tunnel_url.rstrip("/") + "/mobile"
        elif ts_url:
            preferred = ts_url.rstrip("/") + "/mobile"
        elif lan_url:
            preferred = lan_url
        else:
            preferred = f"http://127.0.0.1:{active_port}/mobile"
        # 手机扫不出去 127.0.0.1：优先用云端地址，其次局域网 IP
        try:
            cloud = (os.getenv("COMMENT_API_BASE") or "").strip().rstrip("/")
        except Exception:
            cloud = ""
        if "127.0.0.1" in preferred or "localhost" in preferred:
            if cloud.startswith("http"):
                preferred = cloud + "/mobile"
            elif lan_url:
                preferred = lan_url
        return preferred, lan_url, lan_accessible, t_info

    @app.get("/api/connect-info")
    def connect_info(request: Request) -> Dict[str, Any]:
        preferred, lan_url, lan_accessible, t_info = _preferred_mobile_base_url(request)
        qr_ok = False
        try:
            import qrcode  # noqa: F401

            qr_ok = True
        except ImportError:
            pass
        is_local_pc = _is_direct_local_request(request)
        return {
            "edition": state["edition"],
            "mode": _mode(),
            "lan_url": lan_url,
            "lan_accessible": lan_accessible,
            "preferred_mobile_url": preferred,
            "tunnel": t_info,
            "auth_enabled": bool(auth_state["password"]),
            "auto_passcode": auth_state["password"] if is_local_pc else "",
            "login_email": auth_state["email"] if is_local_pc else "",
            "fixed_url": tunnel.fixed_url(),
            "qr_available": qr_ok,
            "is_local_pc": is_local_pc,
        }

    @app.get("/api/qrcode.svg")
    def qrcode_svg(request: Request) -> Response:
        target_url, _, _, _ = _preferred_mobile_base_url(request)
        try:
            import qrcode
            import qrcode.image.svg

            img = qrcode.make(target_url, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2)
            buf = io.BytesIO()
            img.save(buf)
            return Response(
                content=buf.getvalue(),
                media_type="image/svg+xml",
                headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
            )
        except ImportError:
            raise HTTPException(status_code=501, detail="未安装 qrcode 库")

    @app.get("/api/sync-state")
    def get_sync_state() -> Dict[str, Any]:
        return {"edition": state["edition"], "sync_version": state["sync_version"], "sync_event": state["sync_event"]}

    @app.post("/api/pc/sync-view")
    def sync_view_to_pc(req: SyncViewRequest) -> Dict[str, Any]:
        _emit_sync("sync_view", {"tab": req.tab, "date": req.date, "source": req.source}, f"手机端已将「{req.date or req.tab}」同步到电脑")
        return {"status": "ok", "sync_version": state["sync_version"]}

    @app.post("/api/pc/open-pdf")
    def open_pdf_on_pc(req: OpenLocalPdfRequest) -> Dict[str, Any]:
        safe_date = os.path.basename(req.date)
        pdf_dir = os.path.join(_output_dir(), f"pdfs_{safe_date}")
        target = os.path.join(pdf_dir, os.path.basename(req.filename)) if req.filename else pdf_dir
        if req.filename and not os.path.isfile(target):
            raise HTTPException(status_code=404, detail="电脑端未找到该 PDF")
        if not req.filename and not os.path.isdir(target):
            raise HTTPException(status_code=404, detail="电脑端未找到当日 PDF 目录")
        res = _open_local_path_on_pc(target)
        if not res.get("opened"):
            raise HTTPException(status_code=500, detail=f"电脑端打开 PDF 失败：{res.get('error') or '未知错误'}")
        return {"status": "ok", "opened": req.filename or f"pdfs_{safe_date}"}

    # -------------------- Notes & Comments (Synced PC <-> Phone) --------------------
    @app.get("/api/notes-index")
    def get_all_notes() -> Dict[str, Any]:
        return {"records": notes_store.get_all_records()}

    @app.get("/api/notes/{paper_id:path}")
    def get_paper_notes(paper_id: str) -> Dict[str, Any]:
        return notes_store.get_paper_record(paper_id)

    @app.post("/api/notes/{paper_id:path}/star")
    def toggle_paper_star(paper_id: str) -> Dict[str, Any]:
        rec = notes_store.toggle_star(paper_id)
        if rec.get("starred"):
            # A star anywhere in the app counts as "点赞", so it joins the auto-delivery queue.
            try:
                paper = _resolve_paper(paper_id)
            except HTTPException:
                paper = {}
            notes_store.remember_like(
                paper_id=paper_id,
                title=str(paper.get("title_zh") or paper.get("title") or ""),
                url=str(paper.get("main_page") or paper.get("pdf") or ""),
                score=float(paper.get("final_score") or 0.0),
                summary=str(paper.get("summary") or paper.get("abstract_zh") or paper.get("abstract") or ""),
                source_mode="star",
            )
        else:
            notes_store.forget_like(paper_id)
        _emit_sync("notes_updated", {"paper_id": paper_id}, "收藏状态已同步")
        return rec

    @app.post("/api/notes/{paper_id:path}/comments")
    def add_paper_comment(paper_id: str, req: CommentCreateRequest) -> Dict[str, Any]:
        try:
            comment = notes_store.add_comment(paper_id, req.author, req.content)
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err))
        _emit_sync("notes_updated", {"paper_id": paper_id}, f"{comment['author']} 发表了一条新评论")
        return comment

    @app.delete("/api/notes/{paper_id:path}/comments/{comment_id}")
    def delete_paper_comment(paper_id: str, comment_id: str) -> Dict[str, Any]:
        ok = notes_store.delete_comment(paper_id, comment_id)
        if not ok:
            raise HTTPException(status_code=404, detail="评论不存在")
        _emit_sync("notes_updated", {"paper_id": paper_id}, "已删除一条评论")
        return {"status": "ok"}

    @app.post("/api/notes/{paper_id:path}")
    def save_paper_note(paper_id: str, req: NoteSaveRequest) -> Dict[str, Any]:
        rec = notes_store.save_note(paper_id, req.note)
        _emit_sync("notes_updated", {"paper_id": paper_id}, "实时笔记已同步保存")
        return rec

    # -------------------- Unlimited live feed --------------------
    def _hexagon_fetcher():
        if get_hexagon_papers is None:
            return None
        return lambda data_dir: get_hexagon_papers(data_dir=data_dir, max_papers=160)

    @app.get("/api/feed")
    def api_feed(
        page: int = 0,
        page_size: int = 40,
        q: str = "",
        sources: str = "",
        force: bool = False,
    ) -> Dict[str, Any]:
        """Unlimited, real-time paginated feed. Keep paging - there is no cap."""
        src = [s.strip() for s in sources.split(",") if s.strip()] or _sources()
        try:
            feed = build_feed(
                mode=_mode(),
                categories=_categories(),
                sources=src,
                page=page,
                page_size=page_size,
                query=q,
                output_dir=_output_dir(),
                data_dir=_data_dir(),
                force_refresh=force,
                hexagon_fetcher=_hexagon_fetcher(),
            )
        except Exception as err:
            logger.warning("feed failed: %s", err)
            raise HTTPException(status_code=502, detail=f"论文流抓取失败：{err}")
        all_notes = notes_store.get_all_records()
        cur_mode = _mode()
        for item in feed["items"]:
            pid = item.get("paper_id", "")
            item["ecosystem_links"] = item.get("ecosystem_links") or build_paper_ecosystem_links(
                pid, item.get("source", "arxiv")
            )
            item["user_data"] = all_notes.get(pid) or {"starred": False, "note": "", "comments": []}
            cached = analysis_cache.get(pid, mode=cur_mode)
            if cached and not item.get("reviewed"):
                item.update({k: v for k, v in cached.items() if v not in (None, "", [], {})})
                item["reviewed"] = True
        return feed

    @app.get("/api/paper/{paper_id:path}")
    def api_get_paper(paper_id: str, date: str = "") -> Dict[str, Any]:
        paper = _resolve_paper(paper_id, date)
        return {"paper": _attach_user_data(paper)}

    # -------------------- On-demand deep review --------------------
    def _attach_user_data(paper: Dict[str, Any]) -> Dict[str, Any]:
        pid = paper.get("paper_id", "")
        paper = dict(paper)
        paper["ecosystem_links"] = paper.get("ecosystem_links") or build_paper_ecosystem_links(
            pid, paper.get("source", "arxiv")
        )
        paper["user_data"] = notes_store.get_paper_record(pid)
        return paper

    def _resolve_paper(paper_id: str, date: str = "") -> Dict[str, Any]:
        raw_id = str(paper_id or "").strip()
        # Hexagon ids keep their version suffix; clean_arxiv_id would strip it and break lookups.
        is_hex = raw_id.lower().startswith("hexagon:")
        pid = raw_id if is_hex else (clean_arxiv_id(raw_id) or raw_id)
        if date:
            try:
                return _find_paper_in_digest(date, pid)
            except HTTPException:
                pass
        cached = analysis_cache.get(pid, mode=_mode())
        paper = find_paper_anywhere(
            pid,
            output_dir=_output_dir(),
            data_dir=_data_dir(),
            categories=_categories(),
        )
        if paper is None and is_hex and fetch_hexagon_work:
            for candidate in (raw_id, raw_id.split(":", 1)[1], re.sub(r"v\d+$", "", raw_id.split(":", 1)[1])):
                paper = fetch_hexagon_work(candidate)
                if paper is not None:
                    paper.setdefault("paper_id", pid)
                    break
        if paper is None and cached is None:
            raise HTTPException(status_code=404, detail=f"未找到论文 {pid}")
        if paper is None:
            paper = dict(cached or {})
            paper.setdefault("paper_id", pid)
        if not paper.get("reviewed"):
            seed_resources_from_text(paper)
        if cached:
            paper.update({k: v for k, v in cached.items() if v not in (None, "", [], {})})
        return paper

    def _ensure_reviewed(paper: Dict[str, Any], force: bool = False) -> Dict[str, Any]:
        """Guarantee the review fields the user requires (评分机制 / 创新点 / solid / 拼接)."""
        pid = str(paper.get("paper_id", "")).strip()
        if paper.get("reviewed") and paper.get("scoring_rubric") and not force:
            return paper
        cur_mode = _mode()
        cached = None if force else analysis_cache.get(pid, mode=cur_mode)
        if cached:
            merged = dict(paper)
            merged.update({k: v for k, v in cached.items() if v not in (None, "", [], {})})
            merged["reviewed"] = True
            return merged

        cfg = _load_cfg()
        try:
            llm_client = LLMClient()
            with analyze_lock:
                reviewed = analyze_paper(
                    paper,
                    mode=cur_mode,
                    llm_client=llm_client,
                    model=cfg.get("llm", {}).get("stage2_model", "gpt-4o"),
                    interest=str(cfg.get("interest", "")),
                    extra_requirements=str(cfg.get("extra_requirements", "")),
                    pass_threshold=float(cfg.get("pipeline", {}).get("pass_threshold", 3.0)),
                    enable_fulltext=bool(cfg.get("pipeline", {}).get("enable_fulltext_method_check", True)),
                    fulltext_max_chars=int(cfg.get("pipeline", {}).get("fulltext_max_chars", 9000)),
                    enrich_resources=bool(cfg.get("resources", {}).get("fetch_code_and_weights", True)),
                    download_pdf=False,
                    pdf_dir=os.path.join(_output_dir(), "pdfs_ondemand"),
                )
        except Exception as err:
            logger.warning("on-demand review failed for %s: %s", pid, err)
            raise HTTPException(
                status_code=400,
                detail=f"深度评审失败（请确认已在「后台设置」配置可用的 API Key 与 Base URL）：{err}",
            )
        analysis_cache.put(
            pid,
            {k: v for k, v in reviewed.items() if k not in ("user_data", "ecosystem_links")},
            mode=cur_mode,
        )
        return reviewed

    @app.post("/api/analyze")
    def api_analyze(req: PaperRefRequest) -> Dict[str, Any]:
        paper = _resolve_paper(req.paper_id, req.date)
        reviewed = _ensure_reviewed(paper, force=req.force)
        _emit_sync("paper_reviewed", {"paper_id": reviewed.get("paper_id", "")}, "已完成一篇论文的深度评审")
        return {"paper": _attach_user_data(reviewed)}

    # -------------------- Social Buzz --------------------
    @app.get("/api/buzz")
    def api_social_buzz() -> Dict[str, Any]:
        def _produce() -> Dict[str, Any]:
            try:
                return get_social_buzz_feed(limit=15)
            except Exception as err:
                logger.warning("Social buzz feed fallback triggered: %s", err)
                return {"items": [], "notice": f"热榜抓取暂时异常（{err}），可直接点击下方社区直达链接。", "tools": ECOSYSTEM_TOOLS}

        return _cached("buzz", 300.0, _produce)

    @app.get("/api/ecosystem-tools")
    def api_ecosystem_tools() -> Dict[str, Any]:
        return {"tools": ECOSYSTEM_TOOLS}

    # -------------------- Galaxy (Paperscape) & snarXiv mini game --------------------
    @app.get("/api/galaxy")
    def api_galaxy(page_size: int = 160) -> Dict[str, Any]:
        def _produce() -> List[Dict[str, Any]]:
            try:
                feed = build_feed(
                    mode=_mode(),
                    categories=_categories(),
                    sources=_sources(),
                    page=0,
                    page_size=min(200, max(20, page_size)),
                    output_dir=_output_dir(),
                    data_dir=_data_dir(),
                    hexagon_fetcher=_hexagon_fetcher(),
                )
            except Exception as err:
                raise HTTPException(status_code=502, detail=f"星河数据抓取失败：{err}")
            return feed["items"]

        return build_galaxy(_cached(f"galaxy:{page_size}:{_feed_key()}", 300.0, _produce))

    @app.get("/api/game/snarxiv")
    def api_snarxiv_round(flavour: str = "ai", seed: Optional[int] = None) -> Dict[str, Any]:
        def _produce() -> List[Dict[str, Any]]:
            try:
                feed = build_feed(
                    mode=_mode(),
                    categories=_categories(),
                    sources=_sources(),
                    page=0,
                    page_size=40,
                    output_dir=_output_dir(),
                    data_dir=_data_dir(),
                    hexagon_fetcher=_hexagon_fetcher(),
                )
            except Exception as err:
                raise HTTPException(status_code=502, detail=f"游戏题库抓取失败：{err}")
            return feed["items"]

        # Cache the paper pool, not the round, so every new round still reshuffles the options.
        return build_round(_cached(f"game:pool:{_feed_key()}", 300.0, _produce), flavour=flavour, seed=seed)

    # -------------------- Media Studio (Poster PDF & Explainer Video) --------------------
    def _find_paper_in_digest(date_str: str, paper_id: str) -> Dict[str, Any]:
        safe_date = os.path.basename(date_str)
        json_path = os.path.join(_output_dir(), f"digest_{safe_date}.json")
        if not os.path.isfile(json_path):
            raise HTTPException(status_code=404, detail="未找到当日结构化日报数据")
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        target = next((p for p in data.get("papers", []) if p.get("paper_id") == paper_id), None)
        if not target:
            raise HTTPException(status_code=404, detail="未找到该论文")
        return target

    @app.post("/api/media/poster")
    def api_generate_poster(req: MediaGenerateRequest) -> Dict[str, Any]:
        paper = _resolve_paper(req.paper_id, req.date)
        reviewed = True
        degraded_reason = ""
        try:
            paper = _ensure_reviewed(paper)
        except HTTPException as err:
            logger.warning("poster without review for %s: %s", req.paper_id, err.detail)
            reviewed = False
            degraded_reason = "未配置可用大模型 API Key，已自动降级为基础版三栏学术海报（基于原文标题、摘要与资源链接）。"
        try:
            result = generate_academic_poster_pdf(paper, _output_dir())
        except Exception as err:
            raise HTTPException(status_code=500, detail=f"学术海报生成失败：{err}")
        return {
            "status": "ok",
            "reviewed": reviewed,
            "degraded": not reviewed,
            "degraded_reason": degraded_reason,
            "filename": result["filename"],
            "download_url": f"/api/media/files/{result['filename']}?download=1",
            "view_url": f"/api/media/files/{result['filename']}",
            "preview_url": f"/api/media/files/{result['png_filename']}",
            "paper2poster_url": "https://github.com/Paper2Poster/Paper2Poster",
        }

    @app.post("/api/media/video")
    def api_generate_explainer_video(req: MediaGenerateRequest) -> Dict[str, Any]:
        if shutil.which("ffmpeg") is None:
            raise HTTPException(
                status_code=500,
                detail=(
                    "未检测到 ffmpeg，无法合成视频。"
                    "请先安装 ffmpeg（Windows: winget install Gyan.FFmpeg / macOS: brew install ffmpeg / "
                    "Ubuntu: sudo apt install ffmpeg），然后重启程序。"
                ),
            )
        paper = _resolve_paper(req.paper_id, req.date)
        reviewed = True
        degraded_reasons: List[str] = []
        try:
            paper = _ensure_reviewed(paper)
        except HTTPException as err:
            logger.warning("video without review for %s: %s", req.paper_id, err.detail)
            reviewed = False
            degraded_reasons.append("未完成 AI 深度评审")
        cfg = _load_cfg()
        storyboard_degraded = False
        try:
            materials = collect_video_materials(paper, _output_dir(), max_materials=10)
            storyboard = None
            try:
                storyboard = generate_video_storyboard(
                    paper,
                    llm_client=LLMClient(),
                    model=cfg.get("llm", {}).get("stage1_model", "gpt-4o-mini"),
                    narrative=req.narrative,
                    focus=req.focus,
                    voice_tone=req.voice_tone,
                    subtitle_style=req.subtitle_style,
                    custom_prompt=req.custom_prompt,
                    materials=materials,
                )
            except Exception as err:
                logger.warning("storyboard LLM failed for %s: %s", req.paper_id, err)
            if not storyboard or not storyboard.get("scenes"):
                storyboard = build_fallback_storyboard(paper, materials)
                storyboard_degraded = True
                degraded_reasons.append("未配置可用 LLM，已降级为基础版规则分镜")
            mp4_path = render_explainer_video(
                paper,
                storyboard,
                _output_dir(),
                materials=materials,
                speed=req.speed,
                style=req.style,
                aspect_ratio=req.aspect_ratio,
                voice_over=req.voice_over,
                voice=req.voice,
            )
        except HTTPException:
            raise
        except Exception as err:
            raise HTTPException(status_code=500, detail=f"解说视频生成失败：{err}")
        if not mp4_path:
            raise HTTPException(
                status_code=500,
                detail=(
                    "视频合成失败（请确认已安装 Pillow 与 ffmpeg，并查看后台日志）。"
                    "安装命令：pip install Pillow；Windows: winget install Gyan.FFmpeg / "
                    "macOS: brew install ffmpeg / Ubuntu: sudo apt install ffmpeg。"
                ),
            )
        fname = os.path.basename(mp4_path)
        degraded = (not reviewed) or storyboard_degraded
        return {
            "status": "ok",
            "reviewed": reviewed,
            "degraded": degraded,
            "storyboard_degraded": storyboard_degraded,
            "degraded_reason": "；".join(degraded_reasons),
            "video_title": storyboard.get("video_title", ""),
            "scenes": storyboard.get("scenes", []),
            "materials": [
                {
                    "index": i,
                    "kind": m.get("kind", ""),
                    "caption": m.get("caption") or m.get("label") or "",
                    "label": m.get("caption") or m.get("label") or "",
                }
                for i, m in enumerate(materials)
            ],
            "video_url": f"/api/media/files/{fname}",
            "download_url": f"/api/media/files/{fname}?download=1",
            "filename": fname,
            "vidxiv_url": "https://github.com/gauravfs-14/vidxiv",
            "paper2video_url": "https://github.com/showlab/Paper2Video",
        }

    @app.get("/api/media/files/{filename}")
    def serve_media_file(filename: str, download: int = 0) -> FileResponse:
        safe = os.path.basename(filename)
        path = os.path.join(_output_dir(), "media", safe)
        if not os.path.isfile(path):
            raise HTTPException(status_code=404, detail="媒体文件不存在")
        if safe.endswith(".pdf"):
            mtype = "application/pdf"
        elif safe.endswith(".png"):
            mtype = "image/png"
        elif safe.endswith(".mp4"):
            mtype = "video/mp4"
        elif safe.endswith(".pptx"):
            mtype = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        else:
            mtype = "application/octet-stream"
        if download:
            return FileResponse(path, media_type=mtype, filename=safe)
        return FileResponse(path, media_type=mtype)

    # -------------------- Explicit email push --------------------
    def _email_status_payload() -> Dict[str, Any]:
        st = smtp_status()
        missing = st["missing"]
        label_map = {
            "host": "SMTP 服务器",
            "username": "发件邮箱账号",
            "password": "邮箱授权码",
            "to_email": "收件邮箱",
        }
        st["missing_labels"] = [label_map.get(k, k) for k in missing]
        return st

    @app.get("/api/email/status")
    def api_email_status() -> Dict[str, Any]:
        return _email_status_payload()

    def _download_pdf_for_email(paper: Dict[str, Any]) -> str:
        from resource_finder import download_paper_pdf

        if not (paper.get("pdf") or paper.get("paper_id")):
            return ""
        try:
            return download_paper_pdf(paper, os.path.join(_output_dir(), "pdfs_ondemand"))
        except Exception as err:
            logger.warning("PDF download for email failed: %s", err)
            return ""

    @app.post("/api/email/send")
    def api_send_paper_email(req: EmailSendRequest) -> Dict[str, Any]:
        status = _email_status_payload()
        if not status["ready"]:
            raise HTTPException(
                status_code=400,
                detail="邮箱未配置完整，缺少：" + "、".join(status["missing_labels"]) + "（请到「后台设置」补齐）",
            )
        if not req.paper_id:
            raise HTTPException(status_code=400, detail="缺少 paper_id")

        paper = _resolve_paper(req.paper_id, req.date)
        # A missing/unusable API key must not block delivery: send what we have and say so.
        reviewed = True
        try:
            paper = _ensure_reviewed(paper)
        except HTTPException as err:
            logger.warning("paper email without review for %s: %s", req.paper_id, err.detail)
            reviewed = False

        pdf_path = ""
        if req.attach_pdf:
            pdf_path = _download_pdf_for_email(paper)
            if pdf_path:
                paper.setdefault("resources", {})["local_pdf_path"] = pdf_path
                paper["resources"]["attached_in_email"] = True

        cfg = _load_cfg()
        mode = _mode()
        date_label = req.date or datetime.datetime.now(pytz.timezone("Asia/Shanghai")).strftime("%Y-%m-%d")
        stats = {"fetched": 1, "stage1_kept": 1, "accepted": 1}
        score_txt = f"{float(paper.get('final_score', 0.0)):.1f}/5.0" if reviewed else "未评审"
        subject = req.subject.strip() or f"[ArxivDigest-Pro] {paper.get('title', '')[:60]} ({score_txt})"
        html_body = render_html_digest(
            [paper], date_label, stats, cfg.get("categories", []),
            pass_threshold=float(cfg.get("pipeline", {}).get("pass_threshold", 3.0)),
            mode=mode,
            headline=f"单篇精选推送（{date_label}）",
        )
        md_body = render_markdown_digest(
            [paper], date_label, stats, cfg.get("categories", []),
            pass_threshold=float(cfg.get("pipeline", {}).get("pass_threshold", 3.0)),
            mode=mode,
        )
        delivery = dispatch_notifications(
            subject, html_body, md_body,
            pdf_attachments=[pdf_path] if pdf_path else None,
            max_attachment_mb=float(cfg.get("resources", {}).get("max_email_attachment_mb", 100.0)),
            only=["SMTP", "SendGrid"],
        )
        ok = bool(delivery["sent"])
        _emit_sync(
            "email_sent" if ok else "email_failed",
            {"paper_id": paper.get("paper_id", ""), "delivery": delivery},
            f"邮件推送{'成功' if ok else '失败'}：{paper.get('title', '')[:24]}",
        )
        if not delivery["sent"]:
            try:
                delivery["diagnosis"] = diagnose_smtp()
            except Exception as err:  # noqa: BLE001
                logger.warning("SMTP diagnosis failed: %s", err)
        return {
            "status": "ok" if ok else "failed",
            "subject": subject,
            "delivery": delivery,
            "reviewed": reviewed,
            "pdf_attached": bool(pdf_path),
            "pdf_filename": os.path.basename(pdf_path) if pdf_path else "",
            "smtp": status,
        }

    @app.post("/api/email/digest")
    def api_send_digest_email(req: DigestEmailRequest) -> Dict[str, Any]:
        status = _email_status_payload()
        if not status["ready"]:
            raise HTTPException(
                status_code=400,
                detail="邮箱未配置完整，缺少：" + "、".join(status["missing_labels"]) + "（请到「后台设置」补齐）",
            )
        safe_date = os.path.basename(req.date)
        json_path = os.path.join(_output_dir(), f"digest_{safe_date}.json")
        if not os.path.isfile(json_path):
            raise HTTPException(status_code=404, detail="未找到当日结构化日报数据")
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        papers = data.get("papers", [])
        cfg = _load_cfg()
        mode = _mode()
        pass_threshold = float(cfg.get("pipeline", {}).get("pass_threshold", 3.0))

        attachments: List[str] = []
        if req.attach_pdfs:
            for p in papers:
                local = (p.get("resources") or {}).get("local_pdf_path")
                if local and os.path.isfile(local):
                    attachments.append(local)
                    p["resources"]["attached_in_email"] = True

        html_body = render_html_digest(
            papers, safe_date, data.get("stats", {}), data.get("categories", []),
            pass_threshold=pass_threshold, mode=mode,
        )
        md_body = render_markdown_digest(
            papers, safe_date, data.get("stats", {}), data.get("categories", []),
            pass_threshold=pass_threshold, mode=mode,
        )
        subject = f"ArxivDigest-Pro 每日精选 Top {len(papers)} ({safe_date})"
        delivery = dispatch_notifications(
            subject, html_body, md_body,
            pdf_attachments=attachments or None,
            max_attachment_mb=float(cfg.get("resources", {}).get("max_email_attachment_mb", 100.0)),
            only=["SMTP", "SendGrid"],
        )
        ok = bool(delivery["sent"])
        _emit_sync("email_sent" if ok else "email_failed", {"date": safe_date, "delivery": delivery}, f"日报邮件推送{'成功' if ok else '失败'}（{safe_date}）")
        return {"status": "ok" if ok else "failed", "subject": subject, "delivery": delivery, "pdf_count": len(attachments), "smtp": status}


    # -------------------- No-SMTP local outbox --------------------
    def _outbox_dir() -> str:
        return os.path.join(_output_dir(), "outbox")

    @app.get("/api/email/outbox")
    def api_list_outbox() -> Dict[str, Any]:
        index_path = os.path.join(_outbox_dir(), "index.json")
        if not os.path.isfile(index_path):
            return {"items": []}
        try:
            with open(index_path, "r", encoding="utf-8") as f:
                items = json.load(f) or []
        except Exception:  # noqa: BLE001
            items = []
        return {"items": items}

    @app.get("/api/email/outbox/{mail_id}/{kind}")
    def api_open_outbox_mail(mail_id: str, kind: str) -> Response:
        safe_id = os.path.basename(mail_id)
        if kind not in ("html", "eml"):
            raise HTTPException(status_code=400, detail="kind 只能是 html 或 eml")
        path = os.path.join(_outbox_dir(), f"{safe_id}.{kind}")
        if not os.path.isfile(path):
            raise HTTPException(status_code=404, detail="邮件不存在")
        if kind == "html":
            with open(path, "r", encoding="utf-8") as fh:
                return Response(content=fh.read(), media_type="text/html; charset=utf-8")
        return FileResponse(
            path,
            media_type="message/rfc822",
            filename=f"{safe_id}.eml",
        )

    @app.post("/api/email/digest-local")
    def api_send_digest_email_local(req: DigestEmailRequest) -> Dict[str, Any]:
        """Deliver a full daily digest into the local outbox without requiring SMTP."""
        safe_date = os.path.basename(req.date)
        json_path = os.path.join(_output_dir(), f"digest_{safe_date}.json")
        if not os.path.isfile(json_path):
            raise HTTPException(status_code=404, detail="未找到当日结构化日报数据")
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        papers = data.get("papers", [])
        cfg = _load_cfg()
        mode = _mode()
        pass_threshold = float(cfg.get("pipeline", {}).get("pass_threshold", 3.0))
        attachments: List[str] = []
        if req.attach_pdfs:
            for p in papers:
                local = (p.get("resources") or {}).get("local_pdf_path")
                if local and os.path.isfile(local):
                    attachments.append(local)
                    p.setdefault("resources", {})["attached_in_email"] = True
        html_body = render_html_digest(
            papers, safe_date, data.get("stats", {}), data.get("categories", []),
            pass_threshold=pass_threshold, mode=mode,
        )
        md_body = render_markdown_digest(
            papers, safe_date, data.get("stats", {}), data.get("categories", []),
            pass_threshold=pass_threshold, mode=mode,
        )
        subject = f"ArxivDigest-Pro 每日精选 Top {len(papers)} ({safe_date})"
        delivery = dispatch_notifications(
            subject, html_body, md_body,
            pdf_attachments=attachments or None,
            max_attachment_mb=float(cfg.get("resources", {}).get("max_email_attachment_mb", 100.0)),
            only=["Local"],
            local_outbox_dir=_outbox_dir(),
        )
        return {
            "status": "ok" if delivery["sent"] else "failed",
            "subject": subject,
            "delivery": delivery,
            "pdf_count": len(attachments),
        }

    @app.post("/api/email/send-local")
    def api_send_paper_email_local(req: EmailSendRequest) -> Dict[str, Any]:
        """Push a paper into the on-disk outbox - no SMTP account required."""
        if not req.paper_id:
            raise HTTPException(status_code=400, detail="缺少 paper_id")
        paper = _resolve_paper(req.paper_id, req.date)
        reviewed = True
        try:
            paper = _ensure_reviewed(paper)
        except HTTPException as err:
            logger.warning("local paper mail without review for %s: %s", req.paper_id, err.detail)
            reviewed = False

        pdf_path = ""
        if req.attach_pdf:
            pdf_path = _download_pdf_for_email(paper)
            if pdf_path:
                paper.setdefault("resources", {})["local_pdf_path"] = pdf_path
                paper["resources"]["attached_in_email"] = True

        cfg = _load_cfg()
        date_label = req.date or datetime.datetime.now(pytz.timezone("Asia/Shanghai")).strftime("%Y-%m-%d")
        score_txt = f"{float(paper.get('final_score', 0.0)):.1f}/5.0" if reviewed else "未评审"
        subject = req.subject.strip() or f"[ArxivDigest-Pro] {paper.get('title', '')[:60]} ({score_txt})"
        html_body = render_html_digest(
            [paper], date_label, {"fetched": 1, "stage1_kept": 1, "accepted": 1}, cfg.get("categories", []),
            pass_threshold=float(cfg.get("pipeline", {}).get("pass_threshold", 3.0)),
            mode=_mode(),
            headline=f"单篇精选推送（{date_label}）",
        )
        md_body = render_markdown_digest(
            [paper], date_label, {"fetched": 1, "stage1_kept": 1, "accepted": 1}, cfg.get("categories", []),
            pass_threshold=float(cfg.get("pipeline", {}).get("pass_threshold", 3.0)),
            mode=_mode(),
        )
        delivery = dispatch_notifications(
            subject, html_body, md_body,
            pdf_attachments=[pdf_path] if pdf_path else None,
            max_attachment_mb=float(cfg.get("resources", {}).get("max_email_attachment_mb", 100.0)),
            only=["Local"],
            local_outbox_dir=_outbox_dir(),
        )
        return {
            "status": "ok" if delivery["sent"] else "failed",
            "subject": subject,
            "delivery": delivery,
            "reviewed": reviewed,
            "pdf_attached": bool(pdf_path),
            "pdf_filename": os.path.basename(pdf_path) if pdf_path else "",
        }

    @app.post("/api/email/test-local")
    def api_send_test_email_local() -> Dict[str, Any]:
        now = datetime.datetime.now(pytz.timezone("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S")
        html_body = (
            "<div style='font-family:sans-serif;padding:24px;'>"
            "<h2>ArxivDigest-Pro 本机收件箱测试</h2>"
            f"<p>时间：{now}</p>"
            "<p>这是<strong>免 SMTP</strong> 通道：邮件直接写入本机收件箱，不需要任何邮箱账号或授权码。</p>"
            "</div>"
        )
        delivery = dispatch_notifications(
            "[ArxivDigest-Pro] 本机收件箱测试", html_body, "本机收件箱测试",
            only=["Local"], local_outbox_dir=_outbox_dir(),
        )
        return {"status": "ok" if delivery["sent"] else "failed", "delivery": delivery}

    # -------------------- Gmail API push (no SMTP, no app password) --------------------
    def _gmail_redirect_uri(request: Request) -> str:
        # Google only auto-approves loopback redirects for "Desktop app" OAuth clients, so the
        # callback must always point at 127.0.0.1 even when the user opened the page over a tunnel.
        port = state.get("port") or request.url.port or 8080
        return f"http://127.0.0.1:{port}/api/gmail/callback"

    @app.get("/api/gmail/status")
    def api_gmail_status() -> Dict[str, Any]:
        return gmail_pusher.status()

    @app.post("/api/gmail/config")
    def api_gmail_config(req: GmailClientRequest, request: Request) -> Dict[str, Any]:
        _require_local_admin(request, "只能在电脑本机配置 Gmail OAuth 凭据")
        if not req.client_id.strip() or not req.client_secret.strip():
            raise HTTPException(status_code=400, detail="Client ID 和 Client Secret 都要填")
        gmail_pusher.save_client(req.client_id, req.client_secret)
        return gmail_pusher.status()

    class _OpenUrlRequest(BaseModel):
        url: str = ""

    @app.post("/api/open-url")
    def api_open_url(req: _OpenUrlRequest, request: Request) -> Dict[str, Any]:
        _require_local_admin(request, "只能在电脑本机调用系统浏览器打开链接")
        result = _open_url_in_browser(req.url.strip())
        logger.info("open-url -> %s (opened=%s)", req.url[:120], result.get("opened"))
        return result

    @app.get("/api/gmail/auth-url")
    def api_gmail_auth_url(request: Request) -> Dict[str, Any]:
        _require_local_admin(request, "Gmail OAuth 授权只能在电脑本机发起（回调地址为 127.0.0.1）")
        if not gmail_pusher.load_client()["client_id"]:
            raise HTTPException(status_code=400, detail="请先填写 Client ID / Client Secret")
        return {"url": gmail_pusher.auth_url(_gmail_redirect_uri(request))}

    @app.get("/api/gmail/callback")
    def api_gmail_callback(request: Request, code: str = "", error: str = "", state: str = "") -> Response:
        if error:
            safe_err = html.escape(str(error))
            return HTMLResponse(f"<meta charset='utf-8'><body style='font-family:sans-serif;padding:30px'>"
                                f"<h3>授权失败</h3><p>{safe_err}</p></body>")
        if not code:
            return HTMLResponse("<meta charset='utf-8'><body style='font-family:sans-serif;padding:30px'>"
                                "<h3>缺少授权码</h3></body>")
        if not gmail_pusher.verify_oauth_state(state):
            return HTMLResponse(
                "<meta charset='utf-8'><body style='font-family:sans-serif;padding:30px'>"
                "<h3>授权状态校验失败（state 无效或已过期）</h3>"
                "<p>请回到电脑端 ArxivDigest-Pro 重新点击「授权 Gmail」。</p></body>",
                status_code=400,
            )
        try:
            token = gmail_pusher.exchange_code(code, _gmail_redirect_uri(request))
        except Exception as err:  # noqa: BLE001
            safe_err = html.escape(str(err))
            return HTMLResponse(f"<meta charset='utf-8'><body style='font-family:sans-serif;padding:30px'>"
                                f"<h3>授权失败</h3><p>{safe_err}</p></body>")
        safe_email = html.escape(str(token.get("email", "")))
        return HTMLResponse(
            "<meta charset='utf-8'><body style='font-family:sans-serif;padding:30px'>"
            f"<h3>✅ Gmail 授权成功</h3><p>账号：{safe_email}</p>"
            "<p>可以关掉这个页面，回到 ArxivDigest-Pro 点「推送到 Gmail」。</p></body>"
        )

    @app.post("/api/gmail/logout")
    def api_gmail_logout(request: Request) -> Dict[str, Any]:
        _require_local_admin(request, "只能在电脑本机断开 Gmail 授权")
        gmail_pusher.clear_token()
        return gmail_pusher.status()

    @app.post("/api/gmail/test")
    def api_gmail_test(req: GmailPushRequest) -> Dict[str, Any]:
        now = datetime.datetime.now(pytz.timezone("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S")
        html_body = (
            "<div style='font-family:sans-serif;padding:24px;'>"
            "<h2>ArxivDigest-Pro · Gmail API 推送测试</h2>"
            f"<p>时间：{now}</p>"
            "<p>这封邮件通过 <strong>Gmail 官方 API（OAuth）</strong> 直接投递，"
            "不需要 SMTP 服务器，也不需要应用专用密码。</p>"
            "</div>"
        )
        try:
            res = gmail_pusher.push(
                "[ArxivDigest-Pro] Gmail 推送测试", html_body,
                to_email=_configured_email(), deliver_to_inbox=req.deliver_to_inbox,
            )
        except Exception as err:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=str(err))
        return {"status": "ok", "result": res}

    @app.post("/api/gmail/send")
    def api_gmail_send(req: GmailPushRequest) -> Dict[str, Any]:
        if not req.paper_id:
            raise HTTPException(status_code=400, detail="缺少 paper_id")
        paper = _resolve_paper(req.paper_id, req.date)
        reviewed = True
        try:
            paper = _ensure_reviewed(paper)
        except HTTPException as err:
            logger.warning("gmail push without review for %s: %s", req.paper_id, err.detail)
            reviewed = False

        pdf_path = ""
        if req.attach_pdf:
            pdf_path = _download_pdf_for_email(paper)
            if pdf_path:
                paper.setdefault("resources", {})["local_pdf_path"] = pdf_path
                paper["resources"]["attached_in_email"] = True

        cfg = _load_cfg()
        date_label = req.date or datetime.datetime.now(pytz.timezone("Asia/Shanghai")).strftime("%Y-%m-%d")
        score_txt = f"{float(paper.get('final_score', 0.0)):.1f}/5.0" if reviewed else "未评审"
        subject = req.subject.strip() or f"[ArxivDigest-Pro] {paper.get('title', '')[:60]} ({score_txt})"
        html_body = render_html_digest(
            [paper], date_label, {"fetched": 1, "stage1_kept": 1, "accepted": 1}, cfg.get("categories", []),
            pass_threshold=float(cfg.get("pipeline", {}).get("pass_threshold", 3.0)),
            mode=_mode(),
            headline=f"单篇精选推送（{date_label}）",
        )
        try:
            res = gmail_pusher.push(
                subject, html_body,
                to_email=_configured_email(),
                pdf_attachments=[pdf_path] if pdf_path else None,
                max_attachment_mb=float(cfg.get("resources", {}).get("max_email_attachment_mb", 100.0)),
                deliver_to_inbox=req.deliver_to_inbox,
            )
        except Exception as err:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=str(err))
        return {
            "status": "ok",
            "subject": subject,
            "result": res,
            "reviewed": reviewed,
            "pdf_attached": bool(pdf_path),
            "pdf_filename": os.path.basename(pdf_path) if pdf_path else "",
        }

    # -------------------- Automatic delivery of liked papers (自动投送) --------------------
    AUTO_PUSH_DEFAULTS: Dict[str, Any] = {
        "enabled": False,
        "channel": "gmail",  # gmail | local | smtp
        "mode": "daily",  # on_like | daily
        "hour": 8,
        "minute": 30,
        "attach_pdf": True,
        "max_papers": 8,
    }

    def _auto_push_path() -> str:
        return os.path.join(_data_dir(), "auto_push.json")

    def _read_auto_push_file() -> Dict[str, Any]:
        try:
            with open(_auto_push_path(), "r", encoding="utf-8") as f:
                data = json.load(f) or {}
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _load_auto_push() -> Dict[str, Any]:
        cfg = dict(AUTO_PUSH_DEFAULTS)
        saved = _read_auto_push_file()
        cfg.update({k: v for k, v in saved.items() if k in AUTO_PUSH_DEFAULTS})
        cfg["enabled"] = bool(cfg.get("enabled"))
        channel = str(cfg.get("channel") or "gmail").lower()
        cfg["channel"] = channel if channel in ("gmail", "local", "smtp") else "gmail"
        mode = str(cfg.get("mode") or "daily").lower()
        cfg["mode"] = mode if mode in ("on_like", "daily") else "daily"
        cfg["attach_pdf"] = bool(cfg.get("attach_pdf", True))
        try:
            cfg["hour"] = max(0, min(23, int(cfg.get("hour", 8))))
        except Exception:
            cfg["hour"] = 8
        try:
            cfg["minute"] = max(0, min(59, int(cfg.get("minute", 30))))
        except Exception:
            cfg["minute"] = 30
        try:
            cfg["max_papers"] = max(1, min(30, int(cfg.get("max_papers", 8))))
        except Exception:
            cfg["max_papers"] = 8
        return cfg

    def _save_auto_push(cfg: Dict[str, Any]) -> Dict[str, Any]:
        raw = _read_auto_push_file()
        raw.update({k: v for k, v in cfg.items() if k in AUTO_PUSH_DEFAULTS})
        os.makedirs(os.path.dirname(_auto_push_path()), exist_ok=True)
        tmp = _auto_push_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(raw, f, ensure_ascii=False, indent=2)
        os.replace(tmp, _auto_push_path())
        return _load_auto_push()

    def _append_auto_push_history(record: Dict[str, Any]) -> None:
        raw = _read_auto_push_file()
        history = list(raw.get("history") or [])
        history.append(record)
        raw["history"] = history[-40:]
        os.makedirs(os.path.dirname(_auto_push_path()), exist_ok=True)
        tmp = _auto_push_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(raw, f, ensure_ascii=False, indent=2)
        os.replace(tmp, _auto_push_path())

    def _auto_push_channel_ready(channel: str) -> Dict[str, Any]:
        if channel == "gmail":
            st = gmail_pusher.status()
            if st.get("authorized"):
                return {"ready": True, "detail": f"已授权 {st.get('email', '')}"}
            if not st.get("client_configured"):
                return {"ready": False, "detail": "尚未填写 Gmail Client ID / Secret"}
            return {"ready": False, "detail": "尚未完成 Gmail 授权"}
        if channel == "local":
            return {"ready": True, "detail": "本机收件箱（免 SMTP）"}
        st = _email_status_payload()
        if st.get("ready"):
            return {"ready": True, "detail": "SMTP 已配置"}
        return {"ready": False, "detail": "缺少：" + "、".join(st.get("missing_labels") or [])}

    def _auto_push_next_run(ap: Dict[str, Any]) -> str:
        if not ap.get("enabled") or ap.get("mode") != "daily":
            return ""
        tz = pytz.timezone("Asia/Shanghai")
        now = datetime.datetime.now(tz)
        target = now.replace(hour=ap["hour"], minute=ap["minute"], second=0, microsecond=0)
        if target <= now:
            target += datetime.timedelta(days=1)
        return target.strftime("%Y-%m-%d %H:%M")

    def _auto_push_deliver(
        entries: List[Dict[str, Any]],
        channel: str,
        attach_pdf: bool,
        trigger: str = "manual",
    ) -> Dict[str, Any]:
        """Bundle the liked papers into ONE digest mail and deliver it through ``channel``."""
        cfg = _load_cfg()
        pass_threshold = float(cfg.get("pipeline", {}).get("pass_threshold", 3.0))
        max_mb = float(cfg.get("resources", {}).get("max_email_attachment_mb", 100.0))
        tz = pytz.timezone("Asia/Shanghai")
        now = datetime.datetime.now(tz)
        date_label = now.strftime("%Y-%m-%d")

        papers: List[Dict[str, Any]] = []
        attachments: List[str] = []
        skipped: List[Dict[str, str]] = []
        for entry in entries:
            pid = str(entry.get("paper_id") or "").strip()
            if not pid:
                continue
            try:
                paper = _resolve_paper(pid)
            except HTTPException as err:
                # The feed cache may have rotated; the like record still has everything we need.
                logger.warning("auto push fallback to like record for %s: %s", pid, err.detail)
                paper = {
                    "paper_id": pid,
                    "title": entry.get("title") or pid,
                    "main_page": entry.get("url", ""),
                    "pdf": entry.get("url", ""),
                    "abstract": entry.get("summary", ""),
                    "final_score": float(entry.get("score") or 0.0),
                    "reviewed": False,
                }
            try:
                paper = _ensure_reviewed(paper)
            except HTTPException as err:
                logger.warning("auto push without review for %s: %s", pid, err.detail)
            if attach_pdf and len(attachments) < 6:
                pdf_path = _download_pdf_for_email(paper)
                if pdf_path:
                    paper.setdefault("resources", {})["local_pdf_path"] = pdf_path
                    paper["resources"]["attached_in_email"] = True
                    attachments.append(pdf_path)
            papers.append(paper)

        if not papers:
            return {"status": "empty", "pushed": [], "skipped": skipped, "detail": "没有可投送的点赞论文"}

        subject = f"[ArxivDigest-Pro] 自动投送 · 我点赞的 {len(papers)} 篇论文（{date_label}）"
        stats = {"fetched": len(papers), "stage1_kept": len(papers), "accepted": len(papers)}
        headline = f"自动投送 · 我点赞的论文（{date_label}）"
        html_body = render_html_digest(
            papers, date_label, stats, cfg.get("categories", []),
            pass_threshold=pass_threshold, mode=_mode(), headline=headline,
        )
        md_body = render_markdown_digest(
            papers, date_label, stats, cfg.get("categories", []),
            pass_threshold=pass_threshold, mode=_mode(),
        )

        error = ""
        result: Dict[str, Any] = {}
        try:
            if channel == "gmail":
                result = gmail_pusher.push(
                    subject, html_body,
                    to_email=_configured_email(),
                    pdf_attachments=attachments or None,
                    max_attachment_mb=max_mb,
                    deliver_to_inbox=True,
                )
            elif channel == "local":
                result = dispatch_notifications(
                    subject, html_body, md_body,
                    pdf_attachments=attachments or None,
                    max_attachment_mb=max_mb,
                    only=["Local"],
                    local_outbox_dir=_outbox_dir(),
                )
            else:
                result = dispatch_notifications(
                    subject, html_body, md_body,
                    pdf_attachments=attachments or None,
                    max_attachment_mb=max_mb,
                    only=["SMTP", "SendGrid"],
                )
        except Exception as err:  # noqa: BLE001
            error = str(err)

        ok = (not error) and (channel == "gmail" or bool(result.get("sent")))
        if not ok and not error:
            error = "投递失败（通道返回未发送）"

        pushed_ids: List[str] = []
        for paper in papers:
            pid = str(paper.get("paper_id") or "").strip()
            if not pid:
                continue
            notes_store.mark_auto_pushed(pid, channel=channel, ok=ok, error=error)
            pushed_ids.append(pid)

        record = {
            "at": now.strftime("%Y-%m-%d %H:%M:%S"),
            "trigger": trigger,
            "channel": channel,
            "ok": ok,
            "count": len(papers),
            "subject": subject,
            "error": error,
            "attachments": len(attachments),
            "titles": [str(p.get("title", ""))[:80] for p in papers],
        }
        _append_auto_push_history(record)
        _emit_sync(
            "auto_push_done" if ok else "auto_push_failed",
            {"channel": channel, "count": len(papers), "error": error},
            f"自动投送{'成功' if ok else '失败'}：{len(papers)} 篇点赞论文",
        )
        return {
            "status": "ok" if ok else "failed",
            "channel": channel,
            "subject": subject,
            "pushed": pushed_ids,
            "count": len(papers),
            "attachments": [os.path.basename(p) for p in attachments],
            "skipped": skipped,
            "error": error,
            "result": result,
        }

    def _run_auto_push(
        channel: str = "",
        attach_pdf: Optional[bool] = None,
        paper_ids: Optional[List[str]] = None,
        trigger: str = "manual",
        resend_all: bool = False,
    ) -> Dict[str, Any]:
        ap = _load_auto_push()
        use_channel = (channel or ap["channel"]).lower()
        if use_channel not in ("gmail", "local", "smtp"):
            use_channel = "gmail"
        use_pdf = ap["attach_pdf"] if attach_pdf is None else bool(attach_pdf)

        if paper_ids:
            wanted = [str(x).strip() for x in paper_ids if str(x).strip()]
            known = {e["paper_id"]: e for e in notes_store.list_liked(limit=500)}
            entries = [known.get(pid) or {"paper_id": pid} for pid in wanted]
        elif resend_all:
            entries = notes_store.list_liked(limit=ap["max_papers"])
        else:
            entries = notes_store.list_liked_unpushed(limit=ap["max_papers"])
        entries = entries[: ap["max_papers"]]
        if not entries:
            return {"status": "empty", "pushed": [], "skipped": [], "detail": "没有待投送的点赞论文"}

        ready = _auto_push_channel_ready(use_channel)
        if not ready["ready"]:
            return {
                "status": "failed",
                "channel": use_channel,
                "pushed": [],
                "skipped": [],
                "error": f"投送通道未就绪：{ready['detail']}",
            }
        return _auto_push_deliver(entries, use_channel, use_pdf, trigger=trigger)

    def _run_auto_push_bg(trigger: str = "scheduled", paper_ids: Optional[List[str]] = None) -> None:
        try:
            _run_auto_push(trigger=trigger, paper_ids=paper_ids)
        except Exception as err:  # noqa: BLE001
            logger.warning("auto push failed: %s", err)

    def _setup_auto_push_job() -> None:
        if not enable_scheduler:
            return
        ap = _load_auto_push()
        sched = state.get("scheduler")
        if not (ap["enabled"] and ap["mode"] == "daily"):
            if sched is not None:
                try:
                    sched.remove_job("auto_push_liked")
                except Exception:
                    pass
            return
        try:
            from apscheduler.schedulers.background import BackgroundScheduler
            from apscheduler.triggers.cron import CronTrigger
        except ImportError:
            return
        tz = pytz.timezone("Asia/Shanghai")
        if sched is None:
            sched = BackgroundScheduler(timezone=tz)
            sched.start()
            state["scheduler"] = sched
        sched.add_job(
            lambda: _run_auto_push_bg("scheduled"),
            CronTrigger(hour=ap["hour"], minute=ap["minute"], timezone=tz),
            id="auto_push_liked",
            replace_existing=True,
            max_instances=1,
            misfire_grace_time=1800,
        )

    if enable_scheduler:
        _setup_auto_push_job()

    @app.get("/api/email/auto-push")
    def api_auto_push_status() -> Dict[str, Any]:
        ap = _load_auto_push()
        liked = notes_store.list_liked(limit=200)
        raw = _read_auto_push_file()
        return {
            "config": ap,
            "next_run": _auto_push_next_run(ap),
            "pending": [e for e in liked if not e["auto_pushed"]],
            "liked": liked,
            "history": list(raw.get("history") or [])[-20:][::-1],
            "channels": {c: _auto_push_channel_ready(c) for c in ("gmail", "local", "smtp")},
        }

    @app.post("/api/email/auto-push/config")
    def api_auto_push_config(req: AutoPushConfigRequest) -> Dict[str, Any]:
        saved = _save_auto_push(_dump_model(req))
        _setup_auto_push_job()
        return {"status": "ok", "config": saved, "next_run": _auto_push_next_run(saved)}

    @app.post("/api/email/auto-push/run")
    def api_auto_push_run(req: AutoPushRunRequest) -> Dict[str, Any]:
        return _run_auto_push(
            channel=req.channel,
            attach_pdf=req.attach_pdf,
            paper_ids=req.paper_ids or None,
            trigger="manual",
            resend_all=req.resend_all,
        )

    @app.post("/api/email/auto-push/forget/{paper_id:path}")
    def api_auto_push_forget(paper_id: str) -> Dict[str, Any]:
        ok = notes_store.forget_like(paper_id)
        _emit_sync("reading_list_updated", {"paper_id": paper_id}, "已从自动投送名单移除")
        return {"status": "ok", "removed": ok}

    @app.get("/api/email/diagnose")
    def api_diagnose_email() -> Dict[str, Any]:
        """Connect + log in without sending, so the UI can show the real SMTP failure."""
        return diagnose_smtp()
    @app.post("/api/email/test")
    def api_send_test_email() -> Dict[str, Any]:
        status = _email_status_payload()
        if not status["ready"]:
            raise HTTPException(
                status_code=400,
                detail="邮箱未配置完整，缺少：" + "、".join(status["missing_labels"]) + "（请到「后台设置」补齐）",
            )
        now = datetime.datetime.now(pytz.timezone("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S")
        html_body = (
            "<div style='font-family:sans-serif;padding:24px;'>"
            "<h2>ArxivDigest-Pro 邮件通道测试</h2>"
            f"<p>发送时间：{now}</p>"
            "<p>如果你收到这封邮件，说明 SMTP 配置正确，后续的论文推送（含 PDF 附件、论文/项目主页、"
            "模型权重、代码链接、评分机制、创新核心点、是否 solid、是否工程拼接）都能正常送达。</p>"
            "</div>"
        )
        delivery = dispatch_notifications(
            "[ArxivDigest-Pro] 邮件通道测试", html_body, "邮件通道测试", only=["SMTP", "SendGrid"]
        )
        if not delivery["sent"]:
            # "服务器已接受但收不到" is almost always a transport/auth problem, so hand the
            # user the concrete connection diagnosis instead of a bare failure.
            try:
                delivery["diagnosis"] = diagnose_smtp()
            except Exception as err:  # noqa: BLE001
                logger.warning("SMTP diagnosis failed: %s", err)
        return {"status": "ok" if delivery["sent"] else "failed", "delivery": delivery, "smtp": status}

    # -------------------- PaperSwipe / ArxivTok actions --------------------
    @app.post("/api/actions/like-and-email")
    def api_like_and_email(req: LikeAndEmailRequest) -> Dict[str, Any]:
        """Like (抖音) / right-swipe (探探) -> 24h 待精读 list, optionally emailing the full review."""
        paper_obj: Optional[Dict[str, Any]] = None
        try:
            paper_obj = _resolve_paper(req.paper_id, req.date)
        except HTTPException:
            paper_obj = None

        if paper_obj is not None and req.send_email:
            try:
                paper_obj = _ensure_reviewed(paper_obj)
            except HTTPException:
                pass

        title = req.title or (
            (paper_obj.get("title_zh") or paper_obj.get("title")) if paper_obj else req.paper_id
        )
        url = req.url or (
            (paper_obj.get("main_page") or paper_obj.get("pdf")) if paper_obj else ""
        )
        score = req.score or (float(paper_obj.get("final_score", 0.0)) if paper_obj else 0.0)
        summary = req.summary or (
            (paper_obj.get("summary") or paper_obj.get("abstract_zh") or paper_obj.get("abstract") or "")
            if paper_obj
            else ""
        )
        if req.review_content:
            review_content = req.review_content
        elif paper_obj:
            if paper_obj.get("core_idea"):
                hl = "；".join(
                    f"{h.get('step_or_lemma', '')}: {h.get('insight', '')}"
                    for h in (paper_obj.get("proof_highlights") or [])
                )
                review_content = f"【核心思想】{paper_obj['core_idea']} | 【证明亮点】{hl} | 【总结】{paper_obj.get('proof_summary', '')}"
            else:
                mods = "；".join(
                    f"{m.get('module_name', '')}←{m.get('source_paper', '')}"
                    for m in (paper_obj.get("method_modules") or [])
                )
                review_content = f"【实质改动判定】{paper_obj.get('substantive_change_verdict', '')} | 【模块拆解】{mods}"
        else:
            review_content = ""

        emailed = False
        email_detail: Dict[str, Any] = {}
        if req.send_email and paper_obj is not None:
            try:
                result = api_send_paper_email(
                    EmailSendRequest(paper_id=req.paper_id, date=req.date, attach_pdf=True)
                )
                emailed = result.get("status") == "ok"
                email_detail = result
            except HTTPException as err:
                email_detail = {"status": "failed", "detail": err.detail}
        elif req.send_email:
            email_detail = {"status": "failed", "detail": "未找到该论文，无法生成完整评审邮件"}

        entry = notes_store.add_to_reading_list_24h(
            paper_id=req.paper_id,
            title=title,
            url=url,
            score=score,
            source_mode=req.source_mode,
            summary=summary,
            review_content=review_content,
            emailed=emailed,
        )
        notes_store.set_star(req.paper_id, True)
        notes_store.remember_like(
            paper_id=req.paper_id,
            title=title,
            url=url,
            score=score,
            summary=summary,
            review_content=review_content,
            source_mode=req.source_mode,
        )
        auto_push: Dict[str, Any] = {"enabled": False}
        ap = _load_auto_push()
        if ap["enabled"]:
            auto_push = {"enabled": True, "mode": ap["mode"], "channel": ap["channel"]}
            if ap["mode"] == "on_like" and not emailed:
                # Deliver right away, off the request thread, so the like feels instant.
                threading.Thread(
                    target=_run_auto_push_bg,
                    kwargs={"trigger": "on_like", "paper_ids": [req.paper_id]},
                    daemon=True,
                ).start()
                auto_push["triggered"] = True
        _emit_sync(
            "reading_list_updated",
            {"paper_id": req.paper_id, "emailed": emailed},
            f"已加入喜欢/待精读栏{'并已发送邮件' if emailed else '（邮件未发送）'}：{title[:20]}",
        )
        return {"entry": entry, "emailed": emailed, "email": email_detail, "auto_push": auto_push}

    @app.get("/api/reading-list")
    def api_get_reading_list() -> Dict[str, Any]:
        return {"items": notes_store.get_active_reading_list_24h()}

    @app.post("/api/reading-list")
    def api_add_reading_list(req: ReadingListAddRequest) -> Dict[str, Any]:
        entry = notes_store.add_to_reading_list_24h(req.paper_id, req.title, req.url, req.score)
        _emit_sync("reading_list_updated", {"paper_id": req.paper_id}, f"已右滑加入 24h 待精读：{req.title[:24]}")
        return entry

    @app.delete("/api/reading-list/{paper_id:path}")
    def api_remove_reading_list(paper_id: str) -> Dict[str, Any]:
        notes_store.remove_from_reading_list_24h(paper_id)
        _emit_sync("reading_list_updated", {"paper_id": paper_id}, "已从 24h 待精读列表移除")
        return {"status": "ok"}

    @app.get("/api/favorites")
    def api_get_favorites() -> Dict[str, Any]:
        """Permanent favorites (liked or starred), independent of the 24h reading list TTL."""
        return {"items": notes_store.list_favorites(limit=500)}

    @app.delete("/api/favorites/{paper_id:path}")
    def api_remove_favorite(paper_id: str) -> Dict[str, Any]:
        removed = notes_store.remove_favorite(paper_id)
        _emit_sync("notes_updated", {"paper_id": paper_id}, "已从永久收藏夹移除")
        return {"status": "ok", "removed": removed}

    # -------------------- Idea Novelty Checker (新点子查重) --------------------
    @app.post("/api/idea-check")
    def api_idea_check(req: IdeaCheckRequest) -> Dict[str, Any]:
        if not req.idea.strip():
            raise HTTPException(status_code=400, detail="请先输入你的研究点子或假设")
        cfg = _load_cfg()
        model = cfg.get("llm", {}).get("stage1_model", "gpt-4o-mini")
        try:
            llm_client = LLMClient()
        except Exception as err:
            logger.warning("idea-check degraded (LLM client unavailable): %s", err)
            return check_idea_novelty_offline(req.idea, reason=f"LLM 客户端不可用：{err}")
        try:
            return check_idea_novelty(idea=req.idea, llm_client=llm_client, model=model)
        except Exception as err:
            logger.warning("idea-check degraded (LLM call failed): %s", err)
            return check_idea_novelty_offline(req.idea, reason=f"LLM 调用失败：{err}")

    # -------------------- Core Config / Run / Digest APIs --------------------
    @app.get("/api/status")
    def get_status() -> Dict[str, Any]:
        next_run = None
        has_daily_job = False
        sched = state.get("scheduler")
        if sched is not None:
            job = sched.get_job("daily_arxiv_digest")
            if job is not None:
                has_daily_job = True
                if job.next_run_time:
                    next_run = job.next_run_time.isoformat()
        return {
            "edition": state["edition"],
            "mode": _mode(),
            "running": state["running"],
            "last_run": state["last_run"],
            "last_error": state["last_error"],
            "logs": state["logs"][-40:],
            "scheduler_enabled": bool(enable_scheduler and has_daily_job),
            "scheduler_paused": state["scheduler_paused"],
            "next_run_time": next_run,
            "sync_version": state["sync_version"],
            "sync_event": state["sync_event"],
            "tunnel_url": tunnel.public_url,
            "email": _email_status_payload(),
        }

    @app.post("/api/scheduler/toggle")
    def toggle_scheduler() -> Dict[str, Any]:
        sched = state.get("scheduler")
        job = sched.get_job("daily_arxiv_digest") if sched is not None else None
        if not enable_scheduler or sched is None or job is None:
            raise HTTPException(status_code=400, detail="内置每日定时调度未开启（启动时使用了 --no-scheduler）")
        if state["scheduler_paused"]:
            sched.resume_job("daily_arxiv_digest")
            state["scheduler_paused"] = False
        else:
            sched.pause_job("daily_arxiv_digest")
            state["scheduler_paused"] = True
        return get_status()

    def _env_file_path() -> str:
        return os.path.join(_CFG_DIR, ".env")

    def _read_env_dict() -> Dict[str, str]:
        data: Dict[str, str] = {}
        ef = _env_file_path()
        if os.path.isfile(ef):
            with open(ef, "r", encoding="utf-8") as f:
                for raw in f:
                    line = raw.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    data[k.strip()] = v.strip().strip('"').strip("'")
        return data

    def _mask_secret(val: str) -> str:
        if not val:
            return ""
        if len(val) <= 8:
            return "****"
        return f"{val[:4]}****{val[-4:]}"

    def _clean_non_placeholder(val: str) -> str:
        return "" if is_placeholder_value(val) else val.strip()

    @app.get("/api/env-settings")
    def get_env_settings(request: Request) -> Dict[str, Any]:
        env_map = _read_env_dict()
        api_key = _clean_non_placeholder(env_map.get("OPENAI_API_KEY") or os.getenv("OPENAI_API_KEY", ""))
        smtp_pass = _clean_non_placeholder(
            env_map.get("SMTP_PASS") or env_map.get("SMTP_PASSWORD") or os.getenv("SMTP_PASS", "") or os.getenv("SMTP_PASSWORD", "")
        )
        return {
            "has_api_key": bool(api_key),
            "api_key_masked": _mask_secret(api_key),
            "openai_base_url": env_map.get("OPENAI_BASE_URL") or os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1"),
            "email_to": _clean_non_placeholder(env_map.get("EMAIL_TO") or env_map.get("TO_EMAIL") or os.getenv("EMAIL_TO", "") or os.getenv("TO_EMAIL", "")),
            "smtp_host": env_map.get("SMTP_HOST") or os.getenv("SMTP_HOST", "smtp.gmail.com"),
            "smtp_port": env_map.get("SMTP_PORT") or os.getenv("SMTP_PORT", "465"),
            "smtp_user": _clean_non_placeholder(env_map.get("SMTP_USER") or env_map.get("SMTP_USERNAME") or os.getenv("SMTP_USER", "") or os.getenv("SMTP_USERNAME", "")),
            "has_smtp_pass": bool(smtp_pass),
            "email": _email_status_payload(),
            "is_local_admin": _is_local_admin_request(request),
        }

    @app.post("/api/env-settings")
    def save_env_settings(req: EnvSettingsRequest, request: Request) -> Dict[str, Any]:
        _require_local_admin(request, "修改 API Key / Base URL / SMTP 凭据仅允许在电脑本机操作")
        env_map = _read_env_dict()
        fields_set = _model_fields_set(req)

        old_base = (env_map.get("OPENAI_BASE_URL") or os.getenv("OPENAI_BASE_URL", "")).strip().rstrip("/")
        old_smtp_host = (env_map.get("SMTP_HOST") or os.getenv("SMTP_HOST", "")).strip().lower()

        def _set_or_clear(key: str, raw_val: Optional[str]) -> None:
            clean = _sanitize_env_value(raw_val)
            if clean:
                env_map[key] = clean
                os.environ[key] = clean
            else:
                env_map.pop(key, None)
                os.environ.pop(key, None)

        clean_api_key = _sanitize_env_value(req.openai_api_key) if req.openai_api_key is not None else ""
        clean_smtp_pass = _sanitize_env_value(req.smtp_pass) if req.smtp_pass is not None else ""

        if "openai_base_url" in fields_set:
            new_base = _sanitize_env_value(req.openai_base_url).rstrip("/")
            if old_base and new_base and new_base.lower() != old_base.lower() and not clean_api_key:
                _set_or_clear("OPENAI_API_KEY", "")
            _set_or_clear("OPENAI_BASE_URL", new_base)

        if req.clear_api_key:
            _set_or_clear("OPENAI_API_KEY", "")
        elif clean_api_key:
            _set_or_clear("OPENAI_API_KEY", clean_api_key)

        if "smtp_host" in fields_set:
            new_host = _sanitize_env_value(req.smtp_host).lower()
            if old_smtp_host and new_host and new_host != old_smtp_host and not clean_smtp_pass:
                _set_or_clear("SMTP_PASS", "")
                _set_or_clear("SMTP_PASSWORD", "")
            _set_or_clear("SMTP_HOST", req.smtp_host)

        if "smtp_port" in fields_set:
            _set_or_clear("SMTP_PORT", req.smtp_port or "465")

        if "email_to" in fields_set:
            _set_or_clear("EMAIL_TO", req.email_to)
            _set_or_clear("TO_EMAIL", req.email_to)

        if "smtp_user" in fields_set:
            _set_or_clear("SMTP_USER", req.smtp_user)
            _set_or_clear("SMTP_USERNAME", req.smtp_user)

        if req.clear_smtp_pass:
            _set_or_clear("SMTP_PASS", "")
            _set_or_clear("SMTP_PASSWORD", "")
        elif clean_smtp_pass:
            _set_or_clear("SMTP_PASS", clean_smtp_pass)
            _set_or_clear("SMTP_PASSWORD", clean_smtp_pass)

        if env_map.get("SMTP_USER"):
            env_map["SMTP_USERNAME"] = env_map["SMTP_USER"]
            os.environ["SMTP_USERNAME"] = env_map["SMTP_USER"]
        if env_map.get("SMTP_PASS"):
            env_map["SMTP_PASSWORD"] = env_map["SMTP_PASS"]
            os.environ["SMTP_PASSWORD"] = env_map["SMTP_PASS"]
        if env_map.get("EMAIL_TO"):
            env_map["TO_EMAIL"] = env_map["EMAIL_TO"]
            os.environ["TO_EMAIL"] = env_map["EMAIL_TO"]

        ef = _env_file_path()
        lines = [f"{_sanitize_env_value(k)}={_sanitize_env_value(v)}" for k, v in env_map.items() if _sanitize_env_value(k)]
        tmp_ef = f"{ef}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
        with open(tmp_ef, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        os.replace(tmp_ef, ef)
        try:
            os.chmod(ef, 0o600)
        except OSError:
            pass
        if "email_to" in fields_set or "smtp_user" in fields_set:
            auth_state["email"] = _configured_email()
            _persist_auth()
        _emit_sync("config_updated", {"env_updated": True}, "API 与邮箱配置已热更新")
        return {"status": "ok", **get_env_settings(request)}

    @app.get("/api/modes")
    def api_modes() -> Dict[str, Any]:
        return {
            "active": _active_mode(),
            "modes": [{"id": "standard", "name": "AI 版"}, {"id": "math", "name": "数学版"}],
        }

    @app.post("/api/mode")
    def api_set_mode(mode: str = "standard") -> Dict[str, Any]:
        norm = str(mode or "standard").strip().lower()
        if norm not in _CFG_BY_MODE:
            raise HTTPException(status_code=400, detail="mode 只能是 standard 或 math")
        with _cfg_lock:
            target = _copy_mode_template(norm) if not _IS_CUSTOM_CFG else cfg_path
            if not os.path.isfile(target):
                raise HTTPException(status_code=400, detail=f"未找到模式配置文件：{os.path.basename(target)}")
            try:
                _read_yaml_safe(target)
            except Exception as err:
                raise HTTPException(status_code=400, detail=f"目标模式配置格式无效：{err}")
            if not _IS_CUSTOM_CFG:
                tmp_m = f"{_MODE_FILE}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
                with open(tmp_m, "w", encoding="utf-8") as fh:
                    fh.write(norm)
                os.replace(tmp_m, _MODE_FILE)
        try:
            _setup_or_reschedule()
        except Exception:
            pass
        logger.info("切换模式 -> %s (%s)", norm, _CFG_BY_MODE[norm])
        return {"ok": True, "active": norm}

    @app.get("/api/comment-config")
    def comment_config() -> Dict[str, Any]:
        """告诉前端：评论服务地址 + 当前版本（ai / math）。"""
        try:
            mode = str(_load_cfg().get("mode") or "").strip().lower()
        except Exception:
            mode = ""
        return {
            "base": (os.getenv("COMMENT_API_BASE") or "").rstrip("/"),
            "edition": "math" if mode == "math" else "ai",
        }

    @app.get("/api/config")
    def get_config() -> Dict[str, Any]:
        return {"config": _load_cfg(), "common_categories": COMMON_CATEGORIES, "mode": _mode()}

    @app.post("/api/config")
    def save_config(req: ConfigSaveRequest) -> Dict[str, Any]:
        try:
            norm_cats = normalize_categories(req.categories)
        except ValueError as err:
            raise HTTPException(status_code=400, detail=f"学科分类代码无效：{err}")

        with _cfg_lock:
            target_path = _active_cfg_path()
            if req.mode is not None:
                new_mode = req.mode.strip().lower()
                if new_mode not in ("standard", "math"):
                    raise HTTPException(status_code=400, detail="mode 只能是 standard 或 math")
                if _has_dual_mode_files():
                    target_path = os.path.join(_CFG_DIR, _CFG_BY_MODE[new_mode])
                    tmp_m = f"{_MODE_FILE}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
                    with open(tmp_m, "w", encoding="utf-8") as fh:
                        fh.write(new_mode)
                    os.replace(tmp_m, _MODE_FILE)
            cfg = _read_yaml_safe(target_path)
            if req.mode is not None:
                cfg["mode"] = req.mode.strip().lower()
            if req.sources is not None:
                cfg["sources"] = [s.strip().lower() for s in req.sources if s.strip()]
            cfg["categories"] = norm_cats
            cfg["interest"] = req.interest.strip()
            cfg["extra_requirements"] = req.extra_requirements.strip()
            cfg.setdefault("pipeline", {})
            if req.top_k is not None:
                cfg["pipeline"]["top_k"] = max(1, min(req.top_k, 30))
            if req.pass_threshold is not None:
                cfg["pipeline"]["pass_threshold"] = round(max(0.0, min(req.pass_threshold, 5.0)), 1)
            if req.enable_fulltext_method_check is not None:
                cfg["pipeline"]["enable_fulltext_method_check"] = req.enable_fulltext_method_check
            cfg.setdefault("resources", {})
            if req.fetch_code_and_weights is not None:
                cfg["resources"]["fetch_code_and_weights"] = req.fetch_code_and_weights
            if req.download_pdfs is not None:
                cfg["resources"]["download_pdfs"] = req.download_pdfs
            if req.attach_pdfs_to_email is not None:
                cfg["resources"]["attach_pdfs_to_email"] = req.attach_pdfs_to_email
            if req.max_email_attachment_mb is not None:
                cfg["resources"]["max_email_attachment_mb"] = max(1.0, float(req.max_email_attachment_mb))
            cfg.setdefault("llm", {})
            if req.stage1_model is not None and req.stage1_model.strip():
                cfg["llm"]["stage1_model"] = req.stage1_model.strip()
            if req.stage2_model is not None and req.stage2_model.strip():
                cfg["llm"]["stage2_model"] = req.stage2_model.strip()
            cfg.setdefault("schedule", {})
            if req.schedule_hour is not None:
                cfg["schedule"]["hour"] = max(0, min(req.schedule_hour, 23))
            if req.schedule_minute is not None:
                cfg["schedule"]["minute"] = max(0, min(req.schedule_minute, 59))
            if req.schedule_timezone is not None and req.schedule_timezone.strip():
                cfg["schedule"]["timezone"] = req.schedule_timezone.strip()
            backup = save_config_with_backup(cfg, target_path)
        _setup_or_reschedule()
        _emit_sync("config_updated", {"categories": cfg["categories"]}, "配置已更新并自动同步")
        return {"status": "ok", "config": cfg, "mode": _mode(), "backup": backup}

    @app.post("/api/config/prompt")
    def update_config_by_prompt(req: PromptUpdateRequest) -> Dict[str, Any]:
        if not req.prompt.strip():
            raise HTTPException(status_code=400, detail="提示词不能为空")
        cfg = _load_cfg()
        try:
            updated, summary = parse_user_prompt_to_config(req.prompt, cfg, LLMClient())
        except Exception as err:
            raise HTTPException(status_code=500, detail=f"解析提示词失败：{err}")
        backup = save_config_with_backup(updated, _active_cfg_path()) if req.apply else ""
        if req.apply:
            _emit_sync("config_updated", {"summary": summary}, f"提示词配置已同步：{summary}")
        return {"applied": req.apply, "change_summary": summary, "updated_config": updated, "backup": backup}

    @app.post("/api/run")
    def trigger_run(req: RunTriggerRequest) -> Dict[str, Any]:
        if state["running"]:
            raise HTTPException(status_code=409, detail="任务正在运行中")
        threading.Thread(
            target=_execute_pipeline_bg,
            kwargs={"dry_run": req.dry_run, "custom_prompt": req.custom_prompt},
            daemon=True,
        ).start()
        return {"status": "started", "dry_run": req.dry_run}

    @app.get("/api/digests")
    def list_digests() -> Dict[str, Any]:
        out_dir = _output_dir()
        if not os.path.isdir(out_dir):
            return {"dates": []}
        files = sorted(glob.glob(os.path.join(out_dir, "digest_????-??-??.html")), reverse=True)
        dates = []
        for path in files:
            date_str = os.path.basename(path).replace("digest_", "").replace(".html", "")
            pdf_dir = os.path.join(out_dir, f"pdfs_{date_str}")
            pdfs = sorted(os.listdir(pdf_dir)) if os.path.isdir(pdf_dir) else []
            has_json = os.path.isfile(os.path.join(out_dir, f"digest_{date_str}.json"))
            dates.append({"date": date_str, "pdf_count": len(pdfs), "pdfs": pdfs, "has_cards": has_json})
        return {"dates": dates}

    @app.get("/api/digests/{date_str}/json")
    def get_digest_json(date_str: str) -> Dict[str, Any]:
        safe_date = os.path.basename(date_str)
        path = os.path.join(_output_dir(), f"digest_{safe_date}.json")
        if not os.path.isfile(path):
            return {"date": safe_date, "papers": [], "stats": {}}
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        all_notes = notes_store.get_all_records()
        for p in data.get("papers", []):
            pid = p.get("paper_id", "")
            p["ecosystem_links"] = p.get("ecosystem_links") or build_paper_ecosystem_links(pid, p.get("source", "arxiv"))
            p["user_data"] = all_notes.get(pid) or {"starred": False, "note": "", "comments": []}
        return data

    @app.get("/api/digests/{date_str}", response_class=HTMLResponse)
    def get_digest_html(date_str: str) -> str:
        safe_date = os.path.basename(date_str)
        path = os.path.join(_output_dir(), f"digest_{safe_date}.html")
        if not os.path.isfile(path):
            raise HTTPException(status_code=404, detail="未找到日报文件")
        with open(path, "r", encoding="utf-8") as f:
            return f.read()

    @app.get("/api/rejected/{date_str}")
    def get_rejected_papers(date_str: str) -> Dict[str, Any]:
        safe_date = os.path.basename(date_str)
        path = os.path.join(_output_dir(), f"rejected_{safe_date}.json")
        if not os.path.isfile(path):
            return {"date": safe_date, "rejected": []}
        with open(path, "r", encoding="utf-8") as f:
            return {"date": safe_date, "rejected": json.load(f)}

    @app.get("/api/pdfs/{date_str}/{filename}")
    def download_local_pdf(date_str: str, filename: str) -> FileResponse:
        path = os.path.join(_output_dir(), f"pdfs_{os.path.basename(date_str)}", os.path.basename(filename))
        if not os.path.isfile(path):
            raise HTTPException(status_code=404, detail="PDF 不存在")
        return FileResponse(path, media_type="application/pdf", filename=os.path.basename(filename))

    return app


def main() -> None:
    import uvicorn

    load_dotenv()
    parser = argparse.ArgumentParser(description="ArxivDigest-Pro 可视化后台 & 跨网手机联动服务")
    parser.add_argument("--config", default=os.path.join(ROOT_DIR, "config.yaml"))
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1 仅本机；传 0.0.0.0 开启局域网访问）")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--no-scheduler", action="store_true")
    parser.add_argument("--no-tunnel", action="store_true")
    parser.add_argument(
        "--tunnel",
        default="",
        help="Tunnel provider: auto | cloudflared | tailscale | ngrok | fixed | none",
    )
    args = parser.parse_args()

    tunnel_arg = (args.tunnel or "").strip().lower()
    if args.no_tunnel or tunnel_arg == "none":
        enable_tunnel = False
        tunnel_provider = "auto"
    elif tunnel_arg:
        enable_tunnel = True
        tunnel_provider = tunnel_arg
    else:
        enable_tunnel = os.getenv("ENABLE_REMOTE_TUNNEL", "false").strip().lower() in ("1", "true", "yes")
        tunnel_provider = os.getenv("REMOTE_TUNNEL_PROVIDER", "auto")
    app = create_app(
        config_path=args.config,
        enable_scheduler=not args.no_scheduler,
        port=args.port,
        edition="web",
        auto_start_tunnel=False,
        tunnel_provider=tunnel_provider,
        bind_host=args.host,
    )
    if enable_tunnel:
        def _deferred_tunnel() -> None:
            time.sleep(1.5)
            try:
                use_p = tunnel_provider
                fx = load_fixed_config()
                if use_p == "auto" and fx.get("hostname") and fx.get("token"):
                    use_p = "fixed"
                app.state.tunnel.start(preferred=use_p)
            except Exception as err:
                logger.warning("Deferred tunnel start failed: %s", err)

        threading.Thread(target=_deferred_tunnel, daemon=True).start()

    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
