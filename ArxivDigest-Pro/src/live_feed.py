"""
Real-time, UNLIMITED paper feed for every in-app mode (抖音 / 探探 / 星河 / 卡片 / 精读).

Design goals (from the user's requirements):
  * The App must never be capped to N papers. It streams papers from arXiv + Hugging Face
    (and Hexagon for the Math edition) with real pagination, so the feed grows as the
    upstream sites update.
  * Only the *email* push is capped by `pipeline.top_k`.
  * Papers that already went through the 2-stage review are merged back in (they carry the
    full anti-stitching review, score, code/weight links, ...).
  * Papers that were never reviewed can be reviewed on demand via `paper_analyzer`.

Pagination follows the ArxivTok approach (https://github.com/Miguel07Alm/arxivtok):
`export.arxiv.org/api/query?search_query=...&start=<offset>&max_results=<n>&sortBy=submittedDate`.
"""
import datetime
import hashlib
import json
import logging
import os
import re
import time
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple

import requests

from resource_finder import classify_resource_urls, extract_urls_from_text

logger = logging.getLogger(__name__)

DEFAULT_HEADERS = {
    "User-Agent": "ArxivDigest-Pro/4.0 (+https://arxiv.org; research feed client)"
}

ARXIV_API = "https://export.arxiv.org/api/query"
ARXIV_PAGE_MAX = 200          # arXiv API hard-limits max_results per call
FEED_CACHE_TTL = 600          # seconds; short so the feed stays "real time"

ATOM_NS = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}


# --------------------------------------------------------------------------- helpers
def clean_arxiv_id(raw_id: str) -> str:
    text = (raw_id or "").strip()
    text = re.sub(r"^(?:https?://arxiv\.org)?/?(abs|pdf|html)/", "", text)
    text = text.replace("arXiv:", "").strip()
    text = re.sub(r"v\d+$", "", text)
    return text


def _cache_path(data_dir: str, key: str) -> str:
    os.makedirs(data_dir, exist_ok=True)
    safe = re.sub(r"[^a-zA-Z0-9._\-]", "_", key)[:120]
    return os.path.join(data_dir, f"feedcache_{safe}.json")


def _read_cache(path: str, ttl: int) -> Optional[List[Dict[str, Any]]]:
    try:
        if not os.path.isfile(path):
            return None
        if time.time() - os.path.getmtime(path) > ttl:
            return None
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else None
    except Exception:
        return None


def _write_cache(path: str, items: List[Dict[str, Any]]) -> None:
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False)
    except Exception as err:  # pragma: no cover - cache is best effort
        logger.debug("feed cache write failed: %s", err)


def _parse_atom_entries(xml_text: str) -> List[Dict[str, Any]]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as err:
        logger.warning("arXiv Atom parse error: %s", err)
        return []

    papers: List[Dict[str, Any]] = []
    for entry in root.findall("atom:entry", ATOM_NS):
        id_text = entry.findtext("atom:id", default="", namespaces=ATOM_NS)
        pid = clean_arxiv_id(id_text)
        if not pid:
            continue

        title = re.sub(r"\s+", " ", entry.findtext("atom:title", default="", namespaces=ATOM_NS)).strip()
        abstract = re.sub(r"\s+", " ", entry.findtext("atom:summary", default="", namespaces=ATOM_NS)).strip()
        comments = re.sub(r"\s+", " ", entry.findtext("arxiv:comment", default="", namespaces=ATOM_NS)).strip()
        authors = ", ".join(
            (a.findtext("atom:name", default="", namespaces=ATOM_NS) or "").strip()
            for a in entry.findall("atom:author", ATOM_NS)
        )
        cats = [c.attrib.get("term", "") for c in entry.findall("atom:category", ATOM_NS) if c.attrib.get("term")]
        published = entry.findtext("atom:published", default="", namespaces=ATOM_NS)
        updated = entry.findtext("atom:updated", default="", namespaces=ATOM_NS)

        papers.append(
            {
                "paper_id": pid,
                "source": "arxiv",
                "main_page": f"https://arxiv.org/abs/{pid}",
                "pdf": f"https://arxiv.org/pdf/{pid}.pdf",
                "html_url": f"https://arxiv.org/html/{pid}",
                "title": title,
                "authors": authors,
                "comments": comments,
                "subjects": "; ".join(cats),
                "abstract": abstract,
                "published": published,
                "updated": updated,
                "upvotes": 0,
                "num_comments": 0,
            }
        )
    return papers


# --------------------------------------------------------------------------- arXiv
def fetch_arxiv_page(
    categories: List[str],
    start: int = 0,
    page_size: int = 50,
    query: str = "",
    sort_by: str = "submittedDate",
    data_dir: str = "./data",
    force_refresh: bool = False,
    timeout: int = 30,
) -> List[Dict[str, Any]]:
    """Fetch one page of arXiv papers. `start` may grow without limit (true pagination)."""
    page_size = max(1, min(int(page_size), ARXIV_PAGE_MAX))
    start = max(0, int(start))

    if query.strip():
        terms = [t for t in re.split(r"\s+", query.strip()) if t]
        search_query = " AND ".join(f"all:{t}" for t in terms)
    else:
        cats = [c for c in categories if c] or ["cs.AI", "cs.LG"]
        search_query = " OR ".join(f"cat:{c}" for c in cats)

    q_hash = hashlib.md5(search_query.encode("utf-8")).hexdigest()[:12]
    cache_key = f"arxiv_{q_hash}_{sort_by}_{start}_{page_size}"
    cpath = _cache_path(data_dir, cache_key)
    if not force_refresh:
        cached = _read_cache(cpath, FEED_CACHE_TTL)
        if cached is not None:
            return cached

    params = {
        "search_query": search_query,
        "start": start,
        "max_results": page_size,
        "sortBy": sort_by,
        "sortOrder": "descending",
    }
    try:
        resp = requests.get(ARXIV_API, params=params, headers=DEFAULT_HEADERS, timeout=timeout)
        resp.raise_for_status()
        items = _parse_atom_entries(resp.text)
    except Exception as err:
        logger.warning("arXiv feed page failed (start=%s): %s", start, err)
        stale = _read_cache(cpath, ttl=86400 * 7)
        return stale or []

    _write_cache(cpath, items)
    return items


# --------------------------------------------------------------------------- Hugging Face
def fetch_hf_page(
    page: int = 0,
    page_size: int = 50,
    data_dir: str = "./data",
    force_refresh: bool = False,
    timeout: int = 12,
) -> List[Dict[str, Any]]:
    """Fetch Hugging Face Daily Papers. HF returns a big batch; we slice it by page."""
    cpath = _cache_path(data_dir, "hf_daily")
    raw: Optional[List[Dict[str, Any]]] = None
    if not force_refresh:
        raw = _read_cache(cpath, FEED_CACHE_TTL)
    if raw is None:
        raw = []
        for api_url in ("https://huggingface.co/api/daily_papers", "https://hf-mirror.com/api/daily_papers"):
            try:
                resp = requests.get(
                    api_url,
                    params={"limit": 200},
                    headers={"User-Agent": DEFAULT_HEADERS["User-Agent"]},
                    timeout=timeout,
                )
                if resp.status_code != 200:
                    continue
                payload = resp.json()
                if not isinstance(payload, list):
                    continue
                for entry in payload:
                    if not isinstance(entry, dict):
                        continue
                    paper = entry.get("paper") or entry
                    pid = clean_arxiv_id(str(paper.get("id", "")))
                    if not pid:
                        continue
                    raw.append(
                        {
                            "paper_id": pid,
                            "source": "huggingface",
                            "main_page": f"https://arxiv.org/abs/{pid}",
                            "pdf": f"https://arxiv.org/pdf/{pid}.pdf",
                            "html_url": f"https://arxiv.org/html/{pid}",
                            "hf_page": f"https://huggingface.co/papers/{pid}",
                            "title": str(paper.get("title", "")).strip() or pid,
                            "authors": ", ".join(
                                str(a.get("name", "")) for a in (paper.get("authors") or []) if isinstance(a, dict)
                            ),
                            "comments": "",
                            "subjects": "Hugging Face Daily Papers",
                            "abstract": str(paper.get("summary") or entry.get("summary") or "").strip(),
                            "published": str(entry.get("publishedAt") or paper.get("publishedAt") or ""),
                            "updated": str(entry.get("publishedAt") or ""),
                            "upvotes": int(paper.get("upvotes") or 0),
                            "num_comments": int(entry.get("numComments") or 0),
                        }
                    )
                if raw:
                    break
            except Exception as err:
                logger.debug("HF daily papers fetch failed (%s): %s", api_url, err)
        if raw:
            _write_cache(cpath, raw)

    start = max(0, int(page)) * max(1, int(page_size))
    return raw[start : start + max(1, int(page_size))]


# --------------------------------------------------------------------------- local reviewed papers
def load_reviewed_papers(output_dir: str, limit_days: int = 30) -> Dict[str, Dict[str, Any]]:
    """Read every digest_YYYY-MM-DD.json produced by the pipeline, newest first."""
    out: Dict[str, Dict[str, Any]] = {}
    if not os.path.isdir(output_dir):
        return out
    files = sorted(
        [f for f in os.listdir(output_dir) if re.fullmatch(r"digest_\d{4}-\d{2}-\d{2}\.json", f)],
        reverse=True,
    )[:limit_days]
    for fname in files:
        try:
            with open(os.path.join(output_dir, fname), "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            continue
        for p in data.get("papers", []):
            pid = str(p.get("paper_id", "")).strip()
            if pid and pid not in out:
                p = dict(p)
                p["reviewed"] = True
                p.setdefault("date", data.get("date", ""))
                out[pid] = p
    return out


def _merge_review(base: Dict[str, Any], review: Dict[str, Any]) -> Dict[str, Any]:
    merged = dict(base)
    for key in (
        "title_zh", "abstract_zh", "summary", "final_score", "score_breakdown",
        "method_modules", "is_pure_stitching", "substantive_change_verdict",
        "core_idea", "proof_highlights", "proof_summary", "rigor_note", "has_fatal_flaw",
        "innovation_core_points", "is_solid", "solidity_note", "is_engineering_stitching",
        "stitching_note", "scoring_rubric", "used_fulltext", "resources", "date",
    ):
        if review.get(key) not in (None, "", [], {}):
            merged[key] = review[key]
    merged["reviewed"] = True
    return merged


def seed_resources_from_text(item: Dict[str, Any]) -> None:
    """
    Papers usually announce their project page / code / weights in the abstract or the
    arXiv comment field. Surface those links immediately instead of showing "暂无" until
    the paper goes through the (paid) deep review.
    """
    res = item.get("resources")
    if not isinstance(res, dict):
        res = {}
    if res.get("code_urls") or res.get("project_urls") or res.get("weight_urls"):
        item["resources"] = res
        return

    text = " ".join(
        str(item.get(k, "") or "") for k in ("abstract", "comments", "title")
    )
    urls = extract_urls_from_text(text)
    if not urls:
        item["resources"] = res
        return

    classified = classify_resource_urls(urls)
    for key in ("code_urls", "weight_urls", "project_urls"):
        if classified.get(key) and not res.get(key):
            res[key] = classified[key]
    res.setdefault("pdf_url", item.get("pdf", ""))
    item["resources"] = res


def build_feed(
    mode: str = "standard",
    categories: Optional[List[str]] = None,
    sources: Optional[List[str]] = None,
    page: int = 0,
    page_size: int = 40,
    query: str = "",
    output_dir: str = "./outputs",
    data_dir: str = "./data",
    force_refresh: bool = False,
    hexagon_fetcher=None,
) -> Dict[str, Any]:
    """
    Build one page of the unified live feed.

    Returns {"items": [...], "page": n, "page_size": n, "has_more": bool, "sources": [...]}.
    There is NO cap on the total number of papers - keep paging and the feed keeps growing.
    """
    categories = categories or (["math.AG", "math.NT"] if mode == "math" else ["cs.AI", "cs.LG"])
    sources = [s.lower() for s in (sources or ["arxiv", "huggingface"])]
    page = max(0, int(page))
    page_size = max(1, min(int(page_size), 100))

    reviewed = load_reviewed_papers(output_dir)
    items: List[Dict[str, Any]] = []
    seen: set = set()

    def _push(raw: Dict[str, Any]) -> None:
        pid = str(raw.get("paper_id", "")).strip()
        if not pid or pid in seen:
            return
        seen.add(pid)
        item = dict(raw)
        item.setdefault("source", "arxiv")
        if pid in reviewed:
            item = _merge_review(item, reviewed[pid])
        else:
            item.setdefault("reviewed", False)
            seed_resources_from_text(item)
        items.append(item)

    # 1) Hexagon (Math edition only)
    hex_has_more = False
    if "hexagon" in sources and hexagon_fetcher is not None and not query.strip():
        try:
            hex_items = hexagon_fetcher(data_dir=data_dir)
            chunk = hex_items[page * page_size : page * page_size + page_size]
            hex_has_more = (page + 1) * page_size < len(hex_items)
            for it in chunk:
                _push(it)
        except Exception as err:
            logger.warning("Hexagon feed failed: %s", err)

    # 2) Hugging Face daily papers
    hf_has_more = False
    if "huggingface" in sources and not query.strip() and mode != "math":
        try:
            hf_items = fetch_hf_page(page=page, page_size=page_size, data_dir=data_dir, force_refresh=force_refresh)
            hf_has_more = len(hf_items) >= page_size
            for it in hf_items:
                _push(it)
        except Exception as err:
            logger.warning("HF feed failed: %s", err)

    # 3) arXiv (respect sources unless keyword search or empty sources)
    arxiv_items: List[Dict[str, Any]] = []
    arxiv_has_more = False
    if "arxiv" in sources or query.strip() or not sources:
        arxiv_items = fetch_arxiv_page(
            categories=categories,
            start=page * page_size,
            page_size=page_size,
            query=query,
            data_dir=data_dir,
            force_refresh=force_refresh,
        )
        # arXiv can occasionally return slightly fewer than page_size due to filtered entries;
        # keep paging as long as arXiv returned a substantial chunk (> 0 when querying or >= page_size // 2).
        arxiv_has_more = len(arxiv_items) >= max(1, page_size // 2)
        for it in arxiv_items:
            _push(it)

    # 4) Locally reviewed papers always surface on page 0 so the scored ones are never lost
    if page == 0 and not query.strip():
        for pid, review in list(reviewed.items())[:page_size]:
            if pid in seen:
                continue
            base = {
                "paper_id": pid,
                "source": review.get("source", "arxiv"),
                "main_page": review.get("main_page", f"https://arxiv.org/abs/{pid}"),
                "pdf": review.get("pdf", f"https://arxiv.org/pdf/{pid}.pdf"),
                "html_url": review.get("html_url", f"https://arxiv.org/html/{pid}"),
                "title": review.get("title", ""),
                "authors": review.get("authors", ""),
                "subjects": review.get("subjects", ""),
                "abstract": review.get("abstract", ""),
                "published": review.get("published", ""),
                "upvotes": 0,
                "num_comments": 0,
            }
            _push(base)

    has_more = arxiv_has_more or hf_has_more or hex_has_more
    return {
        "items": items,
        "page": page,
        "page_size": page_size,
        "has_more": bool(has_more),
        "sources": sources,
        "source_has_more": {"arxiv": arxiv_has_more, "huggingface": hf_has_more, "hexagon": hex_has_more},
        "mode": mode,
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }


def find_paper_anywhere(
    paper_id: str,
    output_dir: str = "./outputs",
    data_dir: str = "./data",
    categories: Optional[List[str]] = None,
) -> Optional[Dict[str, Any]]:
    """Locate a paper by id: local digests first, then a targeted arXiv API lookup."""
    raw = str(paper_id or "").strip()
    is_hex = raw.lower().startswith("hexagon:")
    pid = raw if is_hex else clean_arxiv_id(raw)
    reviewed = load_reviewed_papers(output_dir)
    if pid in reviewed:
        return reviewed[pid]
    if is_hex:
        return None

    try:
        resp = requests.get(
            ARXIV_API,
            params={"id_list": pid, "max_results": 1},
            headers=DEFAULT_HEADERS,
            timeout=25,
        )
        resp.raise_for_status()
        items = _parse_atom_entries(resp.text)
        if items:
            return items[0]
    except Exception as err:
        logger.warning("arXiv id lookup failed for %s: %s", pid, err)
    return None
