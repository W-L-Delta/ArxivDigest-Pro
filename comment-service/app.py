"""ArxivDigest-Pro 共享评论区服务（FastAPI + SQLite，单文件、可 Docker 部署）

启动：uvicorn app:app --host 0.0.0.0 --port 8100
环境变量见 .env.example
"""
from __future__ import annotations

import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

DB_PATH = os.getenv("COMMENT_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "comments.db"))
ADMIN_TOKEN = os.getenv("COMMENT_ADMIN_TOKEN", "change-me-please")
CST = timezone(timedelta(hours=8))

# 每个设备 60 秒内最多发 3 条；每条 1~500 字
RATE_WINDOW_SEC = 60
RATE_MAX_POSTS = 3
MAX_LEN = 500
MIN_LEN = 1

# 简易敏感词（部署后请自行扩充，或用系统环境变量 COMMENT_BLOCK_WORDS="词1,词2" 覆盖）
BLOCK_WORDS = [w.strip() for w in (os.getenv("COMMENT_BLOCK_WORDS") or "").split(",") if w.strip()]

URL_RE = re.compile(r"https?://\S+", re.I)

TOPICS: Dict[str, List[Dict[str, str]]] = {
    "ai": [
        {"slug": "llm", "name": "大语言模型"},
        {"slug": "embodied", "name": "具身智能"},
        {"slug": "world-model", "name": "世界模型"},
        {"slug": "multimodal", "name": "多模态"},
        {"slug": "rl", "name": "强化学习"},
        {"slug": "diffusion", "name": "扩散与生成"},
        {"slug": "agent", "name": "Agent"},
        {"slug": "reasoning", "name": "推理与思维链"},
        {"slug": "safety", "name": "AI 安全"},
        {"slug": "code", "name": "代码智能"},
    ],
    "math": [
        {"slug": "ag", "name": "代数几何"},
        {"slug": "nt", "name": "数论"},
        {"slug": "analysis", "name": "分析·PDE"},
        {"slug": "prob", "name": "概率统计"},
        {"slug": "opt", "name": "优化"},
        {"slug": "numeric", "name": "数值计算"},
        {"slug": "combin", "name": "组合数学"},
        {"slug": "topology", "name": "拓扑"},
        {"slug": "mathphys", "name": "数学物理"},
        {"slug": "mltheory", "name": "ML 理论"},
    ],
}

INGEST_HOURS = float(os.getenv("COMMENT_INGEST_HOURS", "6") or 6)
_last_ingest: Dict[str, Any] = {"at": "", "edition": "", "fetched": 0, "error": ""}

try:
    import ingest as _ingest
except Exception:  # pragma: no cover
    _ingest = None  # type: ignore

app = FastAPI(title="ArxivDigest-Pro Comments", version="1.2.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def now_str() -> str:
    return datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S")


@contextmanager
def db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    with db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS comments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                paper_id TEXT NOT NULL,
                paper_title TEXT NOT NULL DEFAULT '',
                edition TEXT NOT NULL DEFAULT 'ai',
                topic TEXT NOT NULL DEFAULT '',
                nickname TEXT NOT NULL DEFAULT '匿名',
                device_id TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL,
                likes INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'normal',
                parent_id INTEGER NOT NULL DEFAULT 0,
                ip TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_comments_paper ON comments(paper_id, status);
            CREATE INDEX IF NOT EXISTS idx_comments_topic ON comments(topic, status);
            CREATE TABLE IF NOT EXISTS likes (
                comment_id INTEGER NOT NULL,
                device_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (comment_id, device_id)
            );
            CREATE TABLE IF NOT EXISTS papers (
                id TEXT NOT NULL,
                edition TEXT NOT NULL DEFAULT 'ai',
                title TEXT NOT NULL DEFAULT '',
                summary TEXT NOT NULL DEFAULT '',
                published TEXT NOT NULL DEFAULT '',
                topics TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (id, edition)
            );
            CREATE INDEX IF NOT EXISTS idx_papers_topics ON papers(edition, topics);
            CREATE TABLE IF NOT EXISTS reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                comment_id INTEGER NOT NULL,
                reason TEXT NOT NULL DEFAULT '',
                device_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            """
        )


init_db()


def _migrate() -> None:
    """老库补列 + 索引。"""
    with db() as conn:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(comments)").fetchall()}
        if "parent_id" not in cols:
            conn.execute("ALTER TABLE comments ADD COLUMN parent_id INTEGER NOT NULL DEFAULT 0")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_comments_parent ON comments(parent_id)")


_migrate()


def _ingest_once(edition: str) -> Dict[str, Any]:
    if _ingest is None:
        return {"error": "ingest 模块不可用"}
    try:
        r = _ingest.refresh(edition, max_results=int(os.getenv("COMMENT_INGEST_MAX", "120")))
        _last_ingest.update({"at": r.get("at", now_str()), "edition": edition,
                             "fetched": r.get("fetched", 0), "error": ""})
        return r
    except Exception as err:  # noqa: BLE001
        _last_ingest.update({"at": now_str(), "edition": edition, "fetched": 0, "error": str(err)[:200]})
        return {"error": str(err)[:300]}


def _ingest_loop() -> None:
    """启动即抓一次，之后每 INGEST_HOURS 小时抓一次（ai / math 都抓）。"""
    import threading
    def run():
        for ed in ("ai", "math"):
            _ingest_once(ed)
        while True:
            time.sleep(max(1.0, INGEST_HOURS) * 3600)
            for ed in ("ai", "math"):
                _ingest_once(ed)
    threading.Thread(target=run, daemon=True).start()


if os.getenv("COMMENT_AUTO_INGEST", "1").lower() not in ("0", "false", "no"):
    _ingest_loop()


# ---------------- 模型 ----------------
class CommentIn(BaseModel):
    paper_id: str
    paper_title: str = ""
    edition: str = "ai"
    topic: str = ""
    nickname: str = "匿名"
    content: str
    device_id: str = ""
    parent_id: int = 0


class PaperIn(BaseModel):
    id: str
    title: str = ""
    summary: str = ""
    published: str = ""
    topics: List[str] = []


class PaperSyncIn(BaseModel):
    edition: str = "ai"
    papers: List[PaperIn] = []


class LikeIn(BaseModel):
    device_id: str = ""


class ReportIn(BaseModel):
    reason: str = ""
    device_id: str = ""


# ---------------- 工具 ----------------
def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    return (fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "")) or ""


def sanitize(text: str) -> str:
    text = (text or "").strip()
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    return text[:MAX_LEN]


def check_content(content: str) -> Optional[str]:
    if len(content) < MIN_LEN:
        return "内容太短"
    if len(content) > MAX_LEN:
        return f"最多 {MAX_LEN} 字"
    for w in BLOCK_WORDS:
        if w and w in content:
            return "包含不允许的词汇"
    if len(URL_RE.findall(content)) > 2:
        return "链接过多，疑似广告"
    return None


def require_admin(request: Request) -> None:
    token = request.headers.get("x-admin-token", "") or request.query_params.get("token", "")
    if token != ADMIN_TOKEN:
        raise HTTPException(status_code=403, detail="管理员令牌不正确")


# ---------------- 接口 ----------------
@app.get("/api/v1/health")
def health() -> Dict[str, Any]:
    with db() as conn:
        n = conn.execute("SELECT COUNT(*) c FROM comments WHERE status='normal'").fetchone()["c"]
    with db() as conn:
        papers = conn.execute("SELECT COUNT(*) c FROM papers").fetchone()["c"]
    return {"ok": True, "comments": n, "papers": papers, "time": now_str(),
            "last_ingest": _last_ingest, "ingest_every_hours": INGEST_HOURS}


@app.get("/api/v1/topics")
def list_topics(edition: str = "ai") -> Dict[str, Any]:
    return {"edition": edition, "topics": TOPICS.get(edition, TOPICS["ai"])}


@app.post("/api/v1/papers/sync")
def sync_papers(req: PaperSyncIn) -> Dict[str, Any]:
    """App 把本地论文流同步上来（按方向标签归类），所有人共享同一份论文库。"""
    edition = req.edition if req.edition in ("ai", "math") else "ai"
    now = now_str()
    n = 0
    with db() as conn:
        for it in req.papers[:500]:
            pid = sanitize(it.id)[:64]
            if not pid:
                continue
            topics = ",".join(sorted({sanitize(x)[:40] for x in (it.topics or []) if sanitize(x)}))
            conn.execute(
                "INSERT INTO papers(id,edition,title,summary,published,topics,updated_at) VALUES(?,?,?,?,?,?,?)"
                " ON CONFLICT(id,edition) DO UPDATE SET title=excluded.title, summary=excluded.summary,"
                " published=excluded.published, topics=excluded.topics, updated_at=excluded.updated_at",
                (pid, edition, sanitize(it.title)[:300], sanitize(it.summary)[:2000], sanitize(it.published)[:40], topics, now),
            )
            n += 1
    return {"ok": True, "synced": n}


_refresh_lock = threading.Lock()
_last_refresh_at = {"t": 0.0}


@app.post("/api/v1/papers/refresh")
def public_refresh(edition: str = "ai") -> Dict[str, Any]:
    """前端「刷新论文库」：最多 10 分钟触发一次，避免被刷。"""
    now = time.time()
    with _refresh_lock:
        if now - _last_refresh_at["t"] < 600:
            return {"ok": True, "skipped": True,
                    "next_allowed_in": int(600 - (now - _last_refresh_at["t"])),
                    "last_ingest": _last_ingest}
        _last_refresh_at["t"] = now
    result = _ingest_once(edition if edition in ("ai", "math") else "ai")
    return {"ok": True, "skipped": False, "result": result, "last_ingest": _last_ingest}


@app.get("/api/v1/papers")
def list_papers(topic: str = "", edition: str = "ai", page: int = 1, page_size: int = 20) -> Dict[str, Any]:
    """按方向标签浏览论文，附带每篇的评论数。"""
    edition = edition if edition in ("ai", "math") else "ai"
    page = max(1, page)
    page_size = min(max(1, page_size), 50)
    where = ["p.edition=?"]
    args: List[Any] = [edition]
    if topic:
        where.append("(',' || p.topics || ',') LIKE ?")
        args.append(f"%,{topic},%")
    cond = " AND ".join(where)
    with db() as conn:
        rows = conn.execute(
            f"""SELECT p.id, p.title, p.published, p.topics,
                       (SELECT COUNT(*) FROM comments c WHERE c.paper_id=p.id AND c.status='normal') AS comment_count
                FROM papers p WHERE {cond}
                ORDER BY p.published DESC, p.id DESC LIMIT ? OFFSET ?""",
            args + [page_size, (page - 1) * page_size],
        ).fetchall()
        total = conn.execute(f"SELECT COUNT(*) c FROM papers p WHERE {cond}", args).fetchone()["c"]
    items = []
    for r in rows:
        d = dict(r)
        d["topics"] = [x for x in (d.get("topics") or "").split(",") if x]
        items.append(d)
    return {"total": total, "page": page, "page_size": page_size, "items": items}


@app.get("/api/v1/topics/stats")
def topic_stats(edition: str = "ai") -> Dict[str, Any]:
    """每个方向下有多少论文、多少评论（用于标签上的角标）。"""
    edition = edition if edition in ("ai", "math") else "ai"
    out = []
    with db() as conn:
        for t in TOPICS.get(edition, []):
            slug = t["slug"]
            papers = conn.execute(
                "SELECT COUNT(*) c FROM papers WHERE edition=? AND (',' || topics || ',') LIKE ?",
                (edition, f"%,{slug},%"),
            ).fetchone()["c"]
            comments = conn.execute(
                "SELECT COUNT(*) c FROM comments c JOIN papers p ON p.id=c.paper_id "
                "WHERE c.status='normal' AND p.edition=? AND (',' || p.topics || ',') LIKE ?",
                (edition, f"%,{slug},%"),
            ).fetchone()["c"]
            out.append({"slug": slug, "name": t["name"], "papers": papers, "comments": comments})
    return {"edition": edition, "topics": out}


@app.get("/api/v1/comments")
def list_comments(
    paper_id: str = "",
    topic: str = "",
    edition: str = "",
    sort: str = "new",
    page: int = 1,
    page_size: int = 30,
) -> Dict[str, Any]:
    page = max(1, page)
    page_size = min(max(1, page_size), 100)
    where = ["status='normal'"]
    args: List[Any] = []
    if paper_id:
        where.append("paper_id=?")
        args.append(paper_id)
    if topic:
        where.append("topic=?")
        args.append(topic)
    if edition:
        where.append("edition=?")
        args.append(edition)
    order = "likes DESC, id DESC" if sort == "hot" else "id DESC"
    sql = f"SELECT id,paper_id,paper_title,edition,topic,nickname,content,likes,created_at,parent_id FROM comments WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ? OFFSET ?"
    args += [page_size, (page - 1) * page_size]
    with db() as conn:
        rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
        total = conn.execute(
            f"SELECT COUNT(*) c FROM comments WHERE {' AND '.join(where)}", args[:-2]
        ).fetchone()["c"]
    return {"total": total, "page": page, "page_size": page_size, "items": rows}


@app.post("/api/v1/comments")
def create_comment(req: CommentIn, request: Request) -> Dict[str, Any]:
    content = sanitize(req.content)
    err = check_content(content)
    if err:
        raise HTTPException(status_code=400, detail=err)

    ip = client_ip(request)
    device = (req.device_id or ip or "unknown")[:80]
    since = (datetime.now(CST) - timedelta(seconds=RATE_WINDOW_SEC)).strftime("%Y-%m-%d %H:%M:%S")
    with db() as conn:
        recent = conn.execute(
            "SELECT COUNT(*) c FROM comments WHERE device_id=? AND created_at>=?", (device, since)
        ).fetchone()["c"]
        if recent >= RATE_MAX_POSTS:
            raise HTTPException(status_code=429, detail=f"太频繁了，{RATE_WINDOW_SEC} 秒内最多发 {RATE_MAX_POSTS} 条")

        nickname = sanitize(req.nickname) or "匿名"
        parent_id = 0
        if req.parent_id:
            ok = conn.execute("SELECT id FROM comments WHERE id=? AND status='normal'", (req.parent_id,)).fetchone()
            if ok:
                parent_id = int(req.parent_id)
        cur = conn.execute(
            "INSERT INTO comments(paper_id,paper_title,edition,topic,nickname,device_id,content,created_at,ip,parent_id)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                sanitize(req.paper_id)[:64],
                sanitize(req.paper_title)[:200],
                req.edition if req.edition in ("ai", "math") else "ai",
                sanitize(req.topic)[:40],
                nickname[:20],
                device,
                content,
                now_str(),
                ip,
                parent_id,
            ),
        )
        cid = cur.lastrowid
        row = conn.execute(
            "SELECT id,paper_id,paper_title,edition,topic,nickname,content,likes,created_at,parent_id FROM comments WHERE id=?",
            (cid,),
        ).fetchone()
    return {"ok": True, "comment": dict(row)}


@app.post("/api/v1/comments/{comment_id}/like")
def like_comment(comment_id: int, req: LikeIn) -> Dict[str, Any]:
    device = (req.device_id or "unknown")[:80]
    with db() as conn:
        exists = conn.execute("SELECT id FROM comments WHERE id=? AND status='normal'", (comment_id,)).fetchone()
        if not exists:
            raise HTTPException(status_code=404, detail="评论不存在")
        try:
            conn.execute("INSERT INTO likes(comment_id,device_id,created_at) VALUES(?,?,?)", (comment_id, device, now_str()))
            conn.execute("UPDATE comments SET likes=likes+1 WHERE id=?", (comment_id,))
            liked = True
        except sqlite3.IntegrityError:
            conn.execute("DELETE FROM likes WHERE comment_id=? AND device_id=?", (comment_id, device))
            conn.execute("UPDATE comments SET likes=MAX(likes-1,0) WHERE id=?", (comment_id,))
            liked = False
        likes = conn.execute("SELECT likes FROM comments WHERE id=?", (comment_id,)).fetchone()["likes"]
    return {"ok": True, "liked": liked, "likes": likes}


@app.post("/api/v1/comments/{comment_id}/report")
def report_comment(comment_id: int, req: ReportIn) -> Dict[str, Any]:
    with db() as conn:
        conn.execute(
            "INSERT INTO reports(comment_id,reason,device_id,created_at) VALUES(?,?,?,?)",
            (comment_id, sanitize(req.reason)[:200], (req.device_id or "")[:80], now_str()),
        )
        n = conn.execute("SELECT COUNT(*) c FROM reports WHERE comment_id=?", (comment_id,)).fetchone()["c"]
        if n >= 3:  # 3 次举报自动隐藏待人工处理
            conn.execute("UPDATE comments SET status='pending' WHERE id=? AND status='normal'", (comment_id,))
    return {"ok": True, "reports": n, "hidden": n >= 3}


# ---------------- 管理 ----------------
@app.post("/api/v1/admin/refresh")
def admin_refresh(request: Request, edition: str = "ai") -> Dict[str, Any]:
    """手动触发一次 arXiv 入库（管理令牌）。"""
    require_admin(request)
    return {"ok": True, "result": _ingest_once(edition if edition in ("ai", "math") else "ai")}


@app.get("/api/v1/admin/pending")
def admin_pending(request: Request) -> Dict[str, Any]:
    require_admin(request)
    with db() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT id,paper_id,nickname,content,likes,status,created_at FROM comments WHERE status!='normal' ORDER BY id DESC LIMIT 200"
        ).fetchall()]
    return {"items": rows}


@app.post("/api/v1/admin/comments/{comment_id}/status")
def admin_set_status(comment_id: int, status: str, request: Request) -> Dict[str, Any]:
    require_admin(request)
    if status not in ("normal", "hidden", "deleted"):
        raise HTTPException(status_code=400, detail="status 只能是 normal/hidden/deleted")
    with db() as conn:
        conn.execute("UPDATE comments SET status=? WHERE id=?", (status, comment_id))
    return {"ok": True, "id": comment_id, "status": status}


@app.delete("/api/v1/admin/comments/{comment_id}")
def admin_delete(comment_id: int, request: Request) -> Dict[str, Any]:
    require_admin(request)
    with db() as conn:
        conn.execute("UPDATE comments SET status='deleted' WHERE id=?", (comment_id,))
    return {"ok": True}


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    """手机端网页（可直接添加到主屏幕当 App 用）。"""
    ui = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui.html")
    if os.path.isfile(ui):
        with open(ui, "r", encoding="utf-8") as fh:
            return HTMLResponse(fh.read())
    return HTMLResponse("<h3>评论服务已启动</h3><p>健康检查：/api/v1/health</p>")


@app.get("/manifest.json")
def manifest() -> Dict[str, Any]:
    return {
        "name": "论文评论 · ArxivDigest",
        "short_name": "论文评论",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#0b1220",
        "theme_color": "#0b1220",
        "icons": [],
    }
