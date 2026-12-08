"""
Zero-cost static-manifest announcement & update checker for ArxivDigest-Pro.

How it works:
  - Team hosts a static `announcements.json` on Cloudflare Pages / GitHub Pages / Gitee.
  - Client polls configured primary/fallback URLs with short timeouts and caches results,
    falling back gracefully to the bundled `announcements.json` when offline.
  - Strictly validates download URLs against an HTTPS host allowlist and never trusts
    remote HTML, keeping the update channel safe from XSS or malicious redirect hijacking.
"""
import json
import logging
import os
import re
import threading
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import requests

logger = logging.getLogger(__name__)

APP_VERSION = "4.3.0"

DEFAULT_ALLOWED_DOWNLOAD_HOSTS = (
    "github.com",
    "gitee.com",
    "pages.dev",
    "github.io",
)


def parse_version(ver: str) -> Tuple[int, ...]:
    nums = re.findall(r"\d+", str(ver or "0"))
    return tuple(int(n) for n in nums[:4]) if nums else (0,)


def is_newer_version(candidate: str, current: str = APP_VERSION) -> bool:
    c = parse_version(candidate)
    cur = parse_version(current)
    max_len = max(len(c), len(cur))
    c_pad = c + (0,) * (max_len - len(c))
    cur_pad = cur + (0,) * (max_len - len(cur))
    return c_pad > cur_pad


def is_version_in_range(current: str, min_ver: str = "", max_ver: str = "") -> bool:
    cur = parse_version(current)
    if min_ver:
        lo = parse_version(min_ver)
        n = max(len(cur), len(lo))
        if cur + (0,) * (n - len(cur)) < lo + (0,) * (n - len(lo)):
            return False
    if max_ver:
        hi = parse_version(max_ver)
        n = max(len(cur), len(hi))
        if cur + (0,) * (n - len(cur)) > hi + (0,) * (n - len(hi)):
            return False
    return True


def sanitize_download_url(url: str, allowed_hosts: Optional[Tuple[str, ...]] = None) -> str:
    """Allow only HTTPS URLs pointing to explicitly allowlisted release hosts."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
    except Exception:
        return ""
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        return ""
    host = parsed.hostname.lower()
    hosts = allowed_hosts or DEFAULT_ALLOWED_DOWNLOAD_HOSTS
    extra = [h.strip().lower() for h in os.getenv("ANNOUNCEMENT_ALLOWED_HOSTS", "").split(",") if h.strip()]
    all_allowed = tuple(hosts) + tuple(extra)
    for allowed in all_allowed:
        if host == allowed or host.endswith("." + allowed):
            return raw
    logger.warning("Blocked non-allowlisted announcement download URL host: %s", host)
    return ""


class AnnouncementStore:
    """Manages remote/local announcement manifests and per-user read/dismissed state."""

    def __init__(
        self,
        state_file: str,
        local_manifest_path: str,
        current_version: str = APP_VERSION,
        remote_urls: Optional[List[str]] = None,
        cache_ttl_seconds: float = 600.0,
    ) -> None:
        self.state_file = state_file
        self.local_manifest_path = local_manifest_path
        self.current_version = current_version
        self.cache_ttl_seconds = cache_ttl_seconds
        if remote_urls is not None:
            self.remote_urls = [u.strip() for u in remote_urls if u.strip()]
        else:
            env_urls = os.getenv("ANNOUNCEMENT_URLS", "").strip()
            self.remote_urls = [u.strip() for u in env_urls.split(",") if u.strip()]
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._cached_at: float = 0.0
        self._cached_manifest: Optional[Dict[str, Any]] = None
        self._cached_source: str = "local"

    def _load_state(self) -> Dict[str, Any]:
        try:
            with open(self.state_file, "r", encoding="utf-8") as f:
                data = json.load(f) or {}
            return {
                "read_ids": [str(x) for x in (data.get("read_ids") or [])],
                "dismissed_versions": [str(x) for x in (data.get("dismissed_versions") or [])],
            }
        except Exception:
            return {"read_ids": [], "dismissed_versions": []}

    def _save_state(self, st: Dict[str, Any]) -> None:
        directory = os.path.dirname(self.state_file) or "."
        os.makedirs(directory, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as f:
            staged = f.name
            try:
                json.dump(st, f, ensure_ascii=False, indent=2)
                f.close()
                os.replace(staged, self.state_file)
            finally:
                f.close()
                if os.path.exists(staged):
                    os.unlink(staged)

    def _load_local_manifest(self) -> Dict[str, Any]:
        try:
            with open(self.local_manifest_path, "r", encoding="utf-8") as f:
                return json.load(f) or {}
        except Exception:
            return {"latest_version": self.current_version, "announcements": []}

    def _fetch_manifest(self, force: bool = False) -> Tuple[Dict[str, Any], str]:
        now = time.monotonic()
        with self._lock:
            if not force and self._cached_manifest is not None and (now - self._cached_at) < self.cache_ttl_seconds:
                return self._cached_manifest, self._cached_source

        manifest: Optional[Dict[str, Any]] = None
        source = "local"
        for url in self.remote_urls:
            if not url.lower().startswith("https://"):
                continue
            try:
                resp = requests.get(url, timeout=5, headers={"User-Agent": f"ArxivDigest-Pro/{self.current_version}"})
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, dict) and isinstance(data.get("announcements", []), list):
                        manifest = data
                        source = url
                        break
            except Exception as err:  # noqa: BLE001
                logger.debug("Announcement manifest fetch failed (%s): %s", url, err)

        if manifest is None:
            manifest = self._load_local_manifest()
            source = "local"

        with self._lock:
            self._cached_manifest = manifest
            self._cached_source = source
            self._cached_at = time.monotonic()
        return manifest, source

    def get_feed(self, force: bool = False) -> Dict[str, Any]:
        manifest, source = self._fetch_manifest(force=force)
        st = self._load_state()
        read_set = set(st["read_ids"])
        dismissed_vers = set(st["dismissed_versions"])

        latest_ver = str(manifest.get("latest_version") or self.current_version).strip()
        has_update = is_newer_version(latest_ver, self.current_version)
        update_dismissed = latest_ver in dismissed_vers
        global_dl = sanitize_download_url(str(manifest.get("download_url") or ""))

        items: List[Dict[str, Any]] = []
        unread_count = 0
        for raw in manifest.get("announcements") or []:
            if not isinstance(raw, dict):
                continue
            ann_id = str(raw.get("id") or "").strip()
            title = str(raw.get("title") or "").strip()
            if not ann_id or not title:
                continue
            if not is_version_in_range(
                self.current_version,
                str(raw.get("min_version") or ""),
                str(raw.get("max_version") or ""),
            ):
                continue
            is_read = ann_id in read_set
            if not is_read:
                unread_count += 1
            items.append(
                {
                    "id": ann_id,
                    "level": str(raw.get("level") or "notice").strip().lower(),
                    "pinned": bool(raw.get("pinned", False)),
                    "date": str(raw.get("date") or "").strip(),
                    "title": title,
                    "summary": str(raw.get("summary") or "").strip(),
                    "highlights": [str(h).strip() for h in (raw.get("highlights") or []) if str(h).strip()][:8],
                    "download_url": sanitize_download_url(str(raw.get("download_url") or "")) or global_dl,
                    "read": is_read,
                }
            )

        items.sort(key=lambda x: (not x["pinned"], x["read"], x["date"]), reverse=False)
        return {
            "current_version": self.current_version,
            "latest_version": latest_ver,
            "has_update": has_update and not update_dismissed,
            "update_available": has_update,
            "download_url": global_dl,
            "source": source,
            "unread_count": unread_count,
            "announcements": items,
        }

    def mark_read(self, ann_id: str = "", mark_all: bool = False) -> Dict[str, Any]:
        feed = self.get_feed()
        valid_ids = {item["id"] for item in feed["announcements"]}
        ids = valid_ids if mark_all else valid_ids.intersection({ann_id.strip()})
        if ids:
            with self._state_lock:
                state = self._load_state()
                state["read_ids"] = list(dict.fromkeys(state["read_ids"] + sorted(ids)))
                self._save_state(state)
        return self.get_feed()
