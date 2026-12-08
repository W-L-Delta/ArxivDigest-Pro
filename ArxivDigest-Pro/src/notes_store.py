"""Persistent per-paper real-time notes, comments, likes, and 24-hour PaperSwipe reading list."""
import datetime
import json
import logging
import os
import shutil
import threading
import time
import uuid
from typing import Any, Dict, List

import pytz

logger = logging.getLogger(__name__)


class NotesStore:
    """Thread-safe JSON persistence for paper notes, comments, stars/likes, and 24h reading list."""

    def __init__(self, store_path: str) -> None:
        self.store_path = store_path
        self._lock = threading.Lock()
        os.makedirs(os.path.dirname(store_path) or ".", exist_ok=True)
        if not os.path.exists(store_path):
            self._write({"papers": {}, "reading_list_24h": {}})

    def _read(self) -> Dict[str, Any]:
        if not os.path.exists(self.store_path):
            return {"papers": {}, "reading_list_24h": {}}
        try:
            with open(self.store_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                data.setdefault("papers", {})
                data.setdefault("reading_list_24h", {})
                return data
        except Exception as err:
            logger.warning("Corrupt notes store %s (%s); backing up.", self.store_path, err)
            try:
                if os.path.getsize(self.store_path) > 0:
                    shutil.copy2(self.store_path, f"{self.store_path}.corrupt.{int(time.time())}")
            except OSError:
                pass
        return {"papers": {}, "reading_list_24h": {}}

    def _write(self, data: Dict[str, Any]) -> None:
        tmp = f"{self.store_path}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.store_path)

    def _now_str(self) -> str:
        return datetime.datetime.now(pytz.timezone("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S")

    def get_paper_record(self, paper_id: str) -> Dict[str, Any]:
        with self._lock:
            data = self._read()
            rec = data["papers"].get(paper_id) or {}
            return {
                "paper_id": paper_id,
                "starred": bool(rec.get("starred", False)),
                "note": str(rec.get("note", "")),
                "updated_at": str(rec.get("updated_at", "")),
                "comments": list(rec.get("comments", [])),
            }

    def get_all_records(self) -> Dict[str, Any]:
        with self._lock:
            return self._read().get("papers", {})

    def save_note(self, paper_id: str, note: str) -> Dict[str, Any]:
        with self._lock:
            data = self._read()
            rec = data["papers"].setdefault(paper_id, {"starred": False, "note": "", "comments": []})
            rec["note"] = note
            rec["updated_at"] = self._now_str()
            self._write(data)
            return dict(rec, paper_id=paper_id)

    def toggle_star(self, paper_id: str) -> Dict[str, Any]:
        with self._lock:
            data = self._read()
            rec = data["papers"].setdefault(paper_id, {"starred": False, "note": "", "comments": []})
            rec["starred"] = not bool(rec.get("starred", False))
            rec["updated_at"] = self._now_str()
            self._write(data)
            return dict(rec, paper_id=paper_id)

    def set_star(self, paper_id: str, starred: bool = True) -> Dict[str, Any]:
        with self._lock:
            data = self._read()
            rec = data["papers"].setdefault(paper_id, {"starred": False, "note": "", "comments": []})
            rec["starred"] = bool(starred)
            rec["updated_at"] = self._now_str()
            self._write(data)
            return dict(rec, paper_id=paper_id)

    def add_comment(self, paper_id: str, author: str, content: str) -> Dict[str, Any]:
        text = content.strip()
        if not text:
            raise ValueError("评论内容不能为空")
        with self._lock:
            data = self._read()
            rec = data["papers"].setdefault(paper_id, {"starred": False, "note": "", "comments": []})
            comment = {
                "id": uuid.uuid4().hex[:8],
                "author": (author or "我").strip(),
                "content": text,
                "created_at": self._now_str(),
            }
            rec.setdefault("comments", []).append(comment)
            rec["updated_at"] = self._now_str()
            self._write(data)
            return comment

    def delete_comment(self, paper_id: str, comment_id: str) -> bool:
        with self._lock:
            data = self._read()
            rec = data["papers"].get(paper_id)
            if not rec:
                return False
            before = len(rec.get("comments", []))
            rec["comments"] = [c for c in rec.get("comments", []) if c.get("id") != comment_id]
            if len(rec["comments"]) != before:
                self._write(data)
                return True
            return False

    # -------------------- PaperSwipe 24-Hour Reading List --------------------
    def add_to_reading_list_24h(
        self,
        paper_id: str,
        title: str,
        url: str = "",
        score: float = 0.0,
        ttl_hours: float = 24.0,
        source_mode: str = "swipe",
        summary: str = "",
        review_content: str = "",
        emailed: bool = False,
    ) -> Dict[str, Any]:
        with self._lock:
            data = self._read()
            now_ts = time.time()
            expires_ts = now_ts + ttl_hours * 3600.0
            entry = {
                "paper_id": paper_id,
                "title": title,
                "url": url,
                "score": score,
                "source_mode": source_mode,
                "summary": summary,
                "review_content": review_content,
                "emailed": emailed,
                "added_at": self._now_str(),
                "expires_at": expires_ts,
            }
            data["reading_list_24h"][paper_id] = entry
            self._write(data)
            return entry

    def remove_from_reading_list_24h(self, paper_id: str) -> bool:
        with self._lock:
            data = self._read()
            if paper_id in data["reading_list_24h"]:
                del data["reading_list_24h"][paper_id]
                self._write(data)
                return True
            return False

    def get_active_reading_list_24h(self) -> List[Dict[str, Any]]:
        """Return unexpired 24h reading list items with remaining hours."""
        with self._lock:
            data = self._read()
            now_ts = time.time()
            active: List[Dict[str, Any]] = []
            expired_keys: List[str] = []
            for pid, item in data["reading_list_24h"].items():
                exp = float(item.get("expires_at", 0))
                if exp <= now_ts:
                    expired_keys.append(pid)
                else:
                    enriched = dict(item)
                    enriched["remaining_hours"] = round((exp - now_ts) / 3600.0, 1)
                    active.append(enriched)
            if expired_keys:
                for k in expired_keys:
                    del data["reading_list_24h"][k]
                self._write(data)
            active.sort(key=lambda x: x.get("expires_at", 0), reverse=True)
            return active

    # -------------------- Liked papers (auto delivery source) --------------------
    def remember_like(
        self,
        paper_id: str,
        title: str = "",
        url: str = "",
        score: float = 0.0,
        summary: str = "",
        review_content: str = "",
        source_mode: str = "tok",
    ) -> Dict[str, Any]:
        """Persist the fact that the user liked this paper, so it can be delivered later.

        The 24h reading list expires, but auto delivery must never forget a liked paper.
        """
        with self._lock:
            data = self._read()
            rec = data["papers"].setdefault(paper_id, {"starred": False, "note": "", "comments": []})
            like = rec.get("like") if isinstance(rec.get("like"), dict) else {}
            like.update(
                {
                    "paper_id": paper_id,
                    "title": title or like.get("title", ""),
                    "url": url or like.get("url", ""),
                    "score": float(score or like.get("score", 0.0) or 0.0),
                    "summary": summary or like.get("summary", ""),
                    "review_content": review_content or like.get("review_content", ""),
                    "source_mode": source_mode or like.get("source_mode", "tok"),
                    "liked_at": like.get("liked_at") or self._now_str(),
                }
            )
            rec["like"] = like
            rec["liked"] = True
            rec["updated_at"] = self._now_str()
            self._write(data)
            return dict(like)

    def forget_like(self, paper_id: str) -> bool:
        with self._lock:
            data = self._read()
            rec = data["papers"].get(paper_id)
            if not rec or not rec.get("liked"):
                return False
            rec["liked"] = False
            rec["updated_at"] = self._now_str()
            self._write(data)
            return True

    def _liked_entries(self, data: Dict[str, Any]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for pid, rec in (data.get("papers") or {}).items():
            if not isinstance(rec, dict) or not rec.get("liked"):
                continue
            like = rec.get("like") if isinstance(rec.get("like"), dict) else {}
            entry = dict(like)
            entry.setdefault("paper_id", pid)
            pushed = rec.get("auto_pushed")
            entry["auto_pushed"] = bool(pushed and pushed.get("ok"))
            entry["auto_pushed_at"] = str((pushed or {}).get("at", ""))
            entry["auto_pushed_channel"] = str((pushed or {}).get("channel", ""))
            entry["auto_push_error"] = str((pushed or {}).get("error", ""))
            out.append(entry)
        out.sort(key=lambda x: x.get("liked_at", ""), reverse=True)
        return out

    def list_liked(self, limit: int = 200) -> List[Dict[str, Any]]:
        with self._lock:
            return self._liked_entries(self._read())[:limit]

    def list_favorites(self, limit: int = 500) -> List[Dict[str, Any]]:
        """Return permanent favorites (starred OR liked), never expiring after 24h."""
        with self._lock:
            data = self._read()
            out: List[Dict[str, Any]] = []
            for pid, rec in (data.get("papers") or {}).items():
                if not isinstance(rec, dict):
                    continue
                if not (rec.get("liked") or rec.get("starred")):
                    continue
                like = rec.get("like") if isinstance(rec.get("like"), dict) else {}
                pushed = rec.get("auto_pushed")
                out.append(
                    {
                        "paper_id": pid,
                        "title": str(like.get("title") or pid),
                        "url": str(like.get("url") or ""),
                        "score": float(like.get("score") or 0.0),
                        "summary": str(like.get("summary") or ""),
                        "review_content": str(like.get("review_content") or ""),
                        "source_mode": str(like.get("source_mode") or ("star" if rec.get("starred") else "tok")),
                        "liked_at": str(like.get("liked_at") or rec.get("updated_at") or ""),
                        "starred": bool(rec.get("starred", False)),
                        "emailed": bool(pushed and pushed.get("ok")),
                        "auto_pushed_channel": str((pushed or {}).get("channel", "")),
                    }
                )
            out.sort(key=lambda x: x.get("liked_at", ""), reverse=True)
            return out[:limit]

    def remove_favorite(self, paper_id: str) -> bool:
        with self._lock:
            data = self._read()
            rec = data["papers"].get(paper_id)
            if not isinstance(rec, dict):
                return False
            changed = bool(rec.get("liked") or rec.get("starred"))
            rec["liked"] = False
            rec["starred"] = False
            if changed:
                rec["updated_at"] = self._now_str()
                self._write(data)
            return changed

    def list_liked_unpushed(self, limit: int = 200) -> List[Dict[str, Any]]:
        with self._lock:
            return [e for e in self._liked_entries(self._read()) if not e["auto_pushed"]][:limit]

    def mark_auto_pushed(self, paper_id: str, channel: str = "", ok: bool = True, error: str = "") -> Dict[str, Any]:
        with self._lock:
            data = self._read()
            rec = data["papers"].setdefault(paper_id, {"starred": False, "note": "", "comments": []})
            rec["auto_pushed"] = {
                "ok": bool(ok),
                "channel": channel,
                "error": error,
                "at": self._now_str(),
            }
            rl = data["reading_list_24h"].get(paper_id)
            if isinstance(rl, dict):
                rl["emailed"] = bool(ok)
            self._write(data)
            return dict(rec["auto_pushed"])
