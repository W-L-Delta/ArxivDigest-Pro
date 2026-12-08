"""Push mail straight into a Gmail mailbox through the official Gmail API (OAuth2).

Why this exists: the Gmail mobile app cannot open a local .eml file, and Google no longer
accepts plain passwords for SMTP. The Gmail API needs neither an SMTP server nor an app
password - the user authorises the app once in the browser and the mail then lands in their
real Gmail inbox / sent folder.
"""
import base64
import json
import logging
import os
import secrets
import sys
import threading
import time
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formatdate, make_msgid
from typing import Any, Dict, List, Optional, Tuple

import requests

from notifier import _prepare_attachments

logger = logging.getLogger(__name__)

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
INSERT_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
PROFILE_URL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
SCOPES = "https://www.googleapis.com/auth/gmail.send https://www.googleapis.com/auth/gmail.modify"

_custom_data_dir: str = ""
_oauth_states: Dict[str, float] = {}
_oauth_states_lock = threading.Lock()


def set_data_dir(path: str) -> None:
    """Configure a writable data directory (crucial for PyInstaller bundles)."""
    global _custom_data_dir
    _custom_data_dir = str(path or "").strip()


def _edition_root() -> str:
    if _custom_data_dir:
        return _custom_data_dir
    env_dir = os.getenv("ADP_DATA_DIR", "").strip()
    if env_dir:
        return os.path.join(env_dir, "data")
    if getattr(sys, "frozen", False):
        return os.path.join(os.getcwd(), "data")
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


def _store_path(name: str) -> str:
    path = os.path.join(_edition_root(), name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return path


def create_oauth_state() -> str:
    """Generate a single-use OAuth2 CSRF state token valid for 10 minutes."""
    now = time.monotonic()
    tok = secrets.token_urlsafe(24)
    with _oauth_states_lock:
        for k in list(_oauth_states.keys()):
            if now - _oauth_states[k] > 600:
                _oauth_states.pop(k, None)
        _oauth_states[tok] = now
    return tok


def verify_oauth_state(state: str) -> bool:
    """Consume and verify an OAuth2 CSRF state token."""
    raw = str(state or "").strip()
    if not raw:
        return False
    now = time.monotonic()
    with _oauth_states_lock:
        ts = _oauth_states.pop(raw, None)
    return ts is not None and (now - ts) <= 600


def load_client() -> Dict[str, str]:
    """OAuth client credentials (from env or data/gmail_client.json)."""
    cfg = {
        "client_id": os.getenv("GOOGLE_CLIENT_ID", "").strip(),
        "client_secret": os.getenv("GOOGLE_CLIENT_SECRET", "").strip(),
    }
    try:
        with open(_store_path("gmail_client.json"), "r", encoding="utf-8") as f:
            saved = json.load(f) or {}
        for key in ("client_id", "client_secret"):
            if not cfg[key]:
                cfg[key] = str(saved.get(key) or "").strip()
    except Exception:
        pass
    return cfg


def save_client(client_id: str, client_secret: str) -> Dict[str, str]:
    cfg = {"client_id": client_id.strip(), "client_secret": client_secret.strip()}
    with open(_store_path("gmail_client.json"), "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    try:
        os.chmod(_store_path("gmail_client.json"), 0o600)
    except OSError:
        pass
    return cfg


def load_token() -> Dict[str, Any]:
    try:
        with open(_store_path("gmail_token.json"), "r", encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def _save_token(token: Dict[str, Any]) -> None:
    path = _store_path("gmail_token.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(token, f, ensure_ascii=False, indent=2)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def clear_token() -> None:
    path = _store_path("gmail_token.json")
    if os.path.isfile(path):
        os.remove(path)


def auth_url(redirect_uri: str, login_hint: str = "", state: str = "") -> str:
    cfg = load_client()
    oauth_state = state or create_oauth_state()
    params = {
        "client_id": cfg["client_id"],
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPES,
        "access_type": "offline",
        "prompt": "consent",
        "state": oauth_state,
    }
    if login_hint:
        params["login_hint"] = login_hint
    return requests.Request("GET", AUTH_URL, params=params).prepare().url


def exchange_code(code: str, redirect_uri: str) -> Dict[str, Any]:
    cfg = load_client()
    resp = requests.post(
        TOKEN_URL,
        data={
            "code": code,
            "client_id": cfg["client_id"],
            "client_secret": cfg["client_secret"],
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        },
        timeout=30,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"授权码换取令牌失败：{resp.text[:300]}")
    token = resp.json()
    token["expires_at"] = _now() + int(token.get("expires_in", 3000)) - 60
    token["email"] = _profile_email(token.get("access_token", ""))
    _save_token(token)
    return token


def _profile_email(access_token: str) -> str:
    try:
        resp = requests.get(PROFILE_URL, headers={"Authorization": f"Bearer {access_token}"}, timeout=20)
        if resp.status_code == 200:
            return str(resp.json().get("emailAddress") or "")
    except Exception:
        pass
    return ""


def _access_token() -> str:
    token = load_token()
    if not token.get("refresh_token"):
        raise RuntimeError("尚未完成 Gmail 授权，请先在邮箱模块里点「授权 Gmail」。")
    if token.get("access_token") and token.get("expires_at", 0) > _now():
        return token["access_token"]
    cfg = load_client()
    resp = requests.post(
        TOKEN_URL,
        data={
            "client_id": cfg["client_id"],
            "client_secret": cfg["client_secret"],
            "refresh_token": token["refresh_token"],
            "grant_type": "refresh_token",
        },
        timeout=30,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"刷新 Gmail 令牌失败：{resp.text[:300]}")
    fresh = resp.json()
    token["access_token"] = fresh.get("access_token", "")
    token["expires_at"] = _now() + int(fresh.get("expires_in", 3000)) - 60
    _save_token(token)
    return token["access_token"]


def _now() -> int:
    import time

    return int(time.time())


def status() -> Dict[str, Any]:
    client = load_client()
    token = load_token()
    return {
        "client_id": client["client_id"],
        "client_configured": bool(client["client_id"] and client["client_secret"]),
        "authorized": bool(token.get("refresh_token")),
        "email": str(token.get("email") or ""),
    }


def build_raw_message(
    subject: str,
    html_body: str,
    to_email: str,
    from_email: str = "",
    pdf_attachments: Optional[List[str]] = None,
    max_attachment_mb: float = 100.0,
) -> Tuple[str, List[str]]:
    """Return (base64url raw MIME, notes)."""
    msg = MIMEMultipart("mixed")
    msg["Subject"] = subject
    msg["From"] = from_email or "me"
    msg["To"] = to_email or "me"
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid()
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    attached, notes = _prepare_attachments(pdf_attachments, max_attachment_mb)
    for pdf_path in attached:
        with open(pdf_path, "rb") as f:
            part = MIMEApplication(f.read(), _subtype="pdf")
        part.add_header("Content-Disposition", "attachment", filename=os.path.basename(pdf_path))
        msg.attach(part)

    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
    return raw, notes


def push(
    subject: str,
    html_body: str,
    to_email: str = "",
    pdf_attachments: Optional[List[str]] = None,
    max_attachment_mb: float = 100.0,
    deliver_to_inbox: bool = True,
) -> Dict[str, Any]:
    """Send through the Gmail API.

    deliver_to_inbox=True inserts the mail straight into the user's own INBOX (so it shows up
    in the Gmail app immediately); otherwise it is sent normally and lands in Sent.
    """
    token = _access_token()
    raw, notes = build_raw_message(subject, html_body, to_email, "me", pdf_attachments, max_attachment_mb)
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    if deliver_to_inbox:
        resp = requests.post(
            INSERT_URL,
            headers=headers,
            json={"raw": raw, "labelIds": ["INBOX", "UNREAD"]},
            timeout=120,
        )
    else:
        resp = requests.post(SEND_URL, headers=headers, json={"raw": raw}, timeout=120)
    if resp.status_code not in (200, 201):
        raise RuntimeError(f"Gmail API 拒绝了这次推送：{resp.text[:400]}")
    data = resp.json()
    return {
        "id": data.get("id", ""),
        "threadId": data.get("threadId", ""),
        "delivered_to": "INBOX" if deliver_to_inbox else "SENT",
        "notes": notes,
    }
