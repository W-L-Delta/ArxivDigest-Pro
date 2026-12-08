"""arXiv 论文自动入库：让云端论文库自己不依赖任何客户端也能持续更新。

用法：
  python -m ingest --edition ai --days 3        # 手动跑一次
app.py 里也会在启动时起一个后台任务，每 N 小时自动跑一次。
"""
from __future__ import annotations

import argparse
import os
import re
import sqlite3
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Tuple

DB_PATH = os.getenv("COMMENT_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "comments.db"))
CST = timezone(timedelta(hours=8))

# 每个版本抓哪些 arXiv 分类
CATEGORIES = {
    "ai": ["cs.AI", "cs.LG", "cs.CL", "cs.CV", "cs.RO"],
    "math": ["math.AG", "math.NT", "math.AP", "math.PR", "math.OC", "math.NA", "math.CO", "math.AT", "math-ph"],
}

# 关键词 → 方向标签（与前端规则保持一致）
TOPIC_RULES: Dict[str, List[Tuple[str, List[str]]]] = {
    "ai": [
        ("embodied", ["embodied", "vla", "vision-language-action", "robot", "manipulat", "navigation", "locomotion", "grasp", "sim-to-real"]),
        ("llm", ["llm", "large language model", "instruction tuning", "tokenizer", "pretrain", "in-context", "chat model", "decoder-only"]),
        ("world-model", ["world model", "dynamics model", "model-based", "simulator", "environment model"]),
        ("multimodal", ["multimodal", "vlm", "vision-language", "image-text", "audio-visual", "any-to-any"]),
        ("rl", ["reinforcement learning", "policy gradient", "ppo", "rlhf", "actor-critic", "q-learning"]),
        ("diffusion", ["diffusion", "denois", "flow matching", "score-based", "consistency model"]),
        ("agent", ["agent", "tool use", "planning", "multi-agent", "workflow"]),
        ("reasoning", ["reasoning", "chain-of-thought", "cot", "math word", "test-time compute"]),
        ("safety", ["safety", "alignment", "jailbreak", "adversarial", "privacy", "red team"]),
        ("code", ["code generation", "program synthesis", "repository", "unit test", "software"]),
    ],
    "math": [
        ("ag", ["algebraic geometry", "scheme", "cohomology", "moduli", "variety"]),
        ("nt", ["number theory", "prime", "diophantine", "zeta", "l-function"]),
        ("analysis", ["pde", "partial differential", "harmonic", "functional analysis", "sobolev"]),
        ("prob", ["probability", "stochastic", "martingale", "random matrix", "concentration"]),
        ("opt", ["optimization", "convex", "gradient descent", "duality", "interior point"]),
        ("numeric", ["numerical", "finite element", "discretization", "floating point", "solver"]),
        ("combin", ["combinatorics", "graph theory", "extremal", "ramsey", "matching"]),
        ("topology", ["topology", "homotopy", "manifold", "knot", "homology"]),
        ("mathphys", ["mathematical physics", "quantum", "statistical mechanics", "integrable"]),
        ("mltheory", ["generalization bound", "pac-bayes", "implicit regularization", "learning theory"]),
    ],
}

ARXIV_API = "https://export.arxiv.org/api/query"


def _ssl_context():
    """优先用 certifi 的 CA 包（容器 / 精简系统里系统根证书可能缺失）。"""
    import ssl
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()
NS = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}


def topics_of(text: str, edition: str) -> List[str]:
    low = (text or "").lower()
    out: List[str] = []
    for slug, kws in TOPIC_RULES.get(edition, TOPIC_RULES["ai"]):
        if any(k in low for k in kws):
            out.append(slug)
        if len(out) >= 3:
            break
    return out


def fetch(categories: List[str], max_results: int = 120) -> List[Dict[str, Any]]:
    q = " OR ".join(f"cat:{c}" for c in categories)
    params = {
        "search_query": q,
        "start": 0,
        "max_results": max_results,
        "sortBy": "submittedDate",
        "sortOrder": "descending",
    }
    url = ARXIV_API + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "ArxivDigestComments/1.0"})
    with urllib.request.urlopen(req, timeout=60, context=_ssl_context()) as resp:
        raw = resp.read()
    root = ET.fromstring(raw)
    items = []
    for entry in root.findall("atom:entry", NS):
        pid = (entry.findtext("atom:id", default="", namespaces=NS) or "").rsplit("/", 1)[-1]
        pid = re.sub(r"v\d+$", "", pid)
        if not pid:
            continue
        title = " ".join((entry.findtext("atom:title", default="", namespaces=NS) or "").split())
        summary = " ".join((entry.findtext("atom:summary", default="", namespaces=NS) or "").split())
        published = entry.findtext("atom:published", default="", namespaces=NS) or ""
        items.append({"id": pid, "title": title, "summary": summary, "published": published})
    return items


def upsert(edition: str, items: List[Dict[str, Any]]) -> int:
    now = datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(DB_PATH, timeout=15)
    n = 0
    try:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS papers (
                   id TEXT NOT NULL, edition TEXT NOT NULL DEFAULT 'ai',
                   title TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '',
                   published TEXT NOT NULL DEFAULT '', topics TEXT NOT NULL DEFAULT '',
                   updated_at TEXT NOT NULL, PRIMARY KEY (id, edition))"""
        )
        for it in items:
            topics = ",".join(sorted(topics_of(it["title"] + " " + it["summary"], edition)))
            conn.execute(
                "INSERT INTO papers(id,edition,title,summary,published,topics,updated_at) VALUES(?,?,?,?,?,?,?)"
                " ON CONFLICT(id,edition) DO UPDATE SET title=excluded.title, summary=excluded.summary,"
                " published=excluded.published, topics=excluded.topics, updated_at=excluded.updated_at",
                (it["id"], edition, it["title"][:300], it["summary"][:3000], it["published"][:40], topics, now),
            )
            n += 1
        conn.commit()
    finally:
        conn.close()
    return n


def refresh(edition: str = "ai", max_results: int = 120) -> Dict[str, Any]:
    cats = CATEGORIES.get(edition, CATEGORIES["ai"])
    t0 = time.time()
    items = fetch(cats, max_results=max_results)
    n = upsert(edition, items)
    return {"edition": edition, "fetched": len(items), "upserted": n,
            "categories": cats, "seconds": round(time.time() - t0, 1),
            "at": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S")}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--edition", default="ai", choices=["ai", "math"])
    ap.add_argument("--max", type=int, default=120)
    a = ap.parse_args()
    print(refresh(a.edition, a.max))
