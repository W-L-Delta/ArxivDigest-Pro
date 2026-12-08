"""
Hexagon Math (https://hexagonmath.org/) preprint crawler.

Primary source is the official read-only JSON API (https://hexagonmath.org/api/v1/works),
which is cursor-paginated and therefore supports unlimited paging. The RSS feed and the
homepage HTML parser are kept as fallbacks for when the API is unreachable.
"""
import datetime
import json
import logging
import os
import re
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Set

import pytz
import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

HEXAGON_BASE = "https://hexagonmath.org"
HEXAGON_API_WORKS = f"{HEXAGON_BASE}/api/v1/works"
HEXAGON_RSS_ALL = f"{HEXAGON_BASE}/rss/all"
DEFAULT_HEADERS = {
    "User-Agent": "ArxivDigest-Pro-Math/3.0 (+https://hexagonmath.org/)"
}

HEXAGON_ID_RE = re.compile(r"hexagon:(\d{4}\.\d+(?:v\d+)?)", re.I)
BARE_ID_RE = re.compile(r"\b(\d{4}\.\d{4,5}(?:v\d+)?)\b")
SUBJECT_CODE_RE = re.compile(r"\b((?:math|cs|stat)\.[A-Z]{2}|math-ph|quant-ph)\b")

AUTHORSHIP_LABELS = {
    "human": "Primarily human-written text",
    "mixed": "A mix of human-written and AI-generated text",
    "ai": "Primarily AI-generated text",
}


def parse_hexagon_html(html_text: str) -> List[Dict[str, str]]:
    """Parse Hexagon Math homepage/listing HTML into unified paper dicts."""
    soup = BeautifulSoup(html_text, "html.parser")
    papers: List[Dict[str, str]] = []
    seen_ids: Set[str] = set()

    # Strategy 1: locate containers mentioning hexagon:YYMM.NNNNN
    candidates = soup.find_all(["article", "li", "div", "section"])
    matched_containers = []
    for el in candidates:
        txt = el.get_text(" ", strip=True)
        ids = HEXAGON_ID_RE.findall(txt)
        # Pick tightest containers that hold exactly 1 hexagon ID
        if len(set(ids)) == 1 and 80 <= len(txt) <= 12000:
            matched_containers.append((ids[0], el))

    for hid, el in matched_containers:
        base_hid = re.sub(r"v\d+$", "", hid)
        canonical_id = f"hexagon:{base_hid}"
        if canonical_id in seen_ids:
            continue
        seen_ids.add(canonical_id)

        full_text = el.get_text("\n", strip=True)
        lines = [ln.strip() for ln in full_text.splitlines() if ln.strip()]

        # Extract subject code
        subj_matches = SUBJECT_CODE_RE.findall(full_text)
        subjects = "; ".join(dict.fromkeys(subj_matches)) if subj_matches else "math.GM"

        # Extract links (PDF, work page, GitHub/Zenodo)
        pdf_url = ""
        work_url = ""
        extra_links: List[str] = []
        for a in el.find_all("a", href=True):
            href = str(a["href"]).strip()
            a_text = a.get_text(" ", strip=True).lower()
            abs_href = href if href.startswith("http") else f"{HEXAGON_BASE}/{href.lstrip('/')}"
            if "pdf" in a_text or href.lower().endswith(".pdf"):
                if not pdf_url:
                    pdf_url = abs_href
            elif "view work" in a_text or hid in href:
                if not work_url:
                    work_url = abs_href
            elif href.startswith("http") and "hexagonmath.org" not in href:
                extra_links.append(href)

        if not work_url:
            work_url = f"{HEXAGON_BASE}/works/{hid}"
        if not pdf_url:
            pdf_url = f"{HEXAGON_BASE}/works/{hid}/pdf"

        # Extract title (prefer heading tag, else first substantive line after subject)
        title = ""
        h_el = el.find(["h2", "h3", "h4"])
        if h_el:
            title = re.sub(r"\s+", " ", h_el.get_text(" ", strip=True))
        if not title:
            for ln in lines:
                if HEXAGON_ID_RE.search(ln) or ln.startswith("Contributed by"):
                    continue
                if SUBJECT_CODE_RE.match(ln) and "—" in ln:
                    continue
                if len(ln) >= 12:
                    title = ln
                    break

        # Extract authors / contributor
        authors = ""
        m_auth = re.search(r"Contributed by\s+([^\n]+)", full_text)
        if m_auth:
            authors = m_auth.group(1).strip()

        # Extract author comments
        comments = ""
        m_comm = re.search(r"Author comments:\s*(.+)", full_text)
        if m_comm:
            comments = m_comm.group(1).strip()
        if extra_links:
            comments = (comments + " " + " ".join(extra_links)).strip()

        # Extract AI/human provenance badge if present
        provenance = ""
        for prov_kw in (
            "Primarily human-written text",
            "A mix of human-written and AI-generated text",
            "Primarily AI-generated text",
        ):
            if prov_kw in full_text:
                provenance = prov_kw
                break

        # Extract abstract (longest paragraph or text between authors and comments)
        abstract = ""
        p_tags = [re.sub(r"\s+", " ", p.get_text(" ", strip=True)) for p in el.find_all("p")]
        p_tags = [p for p in p_tags if len(p) > 40 and not p.startswith("Author comments:")]
        if p_tags:
            abstract = max(p_tags, key=len)
        else:
            # Fallback: longest line that isn't title or comments
            body_lines = [
                ln for ln in lines
                if ln != title and not ln.startswith("Author comments:") and not ln.startswith("Contributed by")
            ]
            if body_lines:
                abstract = max(body_lines, key=len)

        if not title:
            continue

        papers.append(
            {
                "paper_id": canonical_id,
                "source": "hexagon",
                "main_page": work_url,
                "pdf": pdf_url,
                "html_url": work_url,
                "title": title,
                "authors": authors or "Hexagon Contributor",
                "comments": comments,
                "subjects": subjects,
                "abstract": abstract,
                "provenance": provenance,
            }
        )

    return papers


def parse_hexagon_rss(xml_text: str) -> List[Dict[str, str]]:
    """Parse Hexagon RSS/Atom feed if available."""
    root = ET.fromstring(xml_text)
    papers: List[Dict[str, str]] = []
    # Support RSS <item>
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        desc = (item.findtext("description") or "").strip()
        author = (item.findtext("author") or item.findtext("{http://purl.org/dc/elements/1.1/}creator") or "").strip()
        m_id = HEXAGON_ID_RE.search(title + " " + link + " " + desc) or BARE_ID_RE.search(link or title)
        pid = ("hexagon:" + m_id.group(1)) if m_id else f"hexagon:{abs(hash(link or title)) % 10**8}"
        subj_matches = SUBJECT_CODE_RE.findall(title + " " + desc)
        subjects = "; ".join(dict.fromkeys(subj_matches)) if subj_matches else "math.GM"
        if not title:
            continue
        papers.append(
            {
                "paper_id": pid,
                "source": "hexagon",
                "main_page": link or HEXAGON_BASE,
                "pdf": f"{link.rstrip('/')}/pdf" if link else "",
                "html_url": link or HEXAGON_BASE,
                "title": title,
                "authors": author or "Hexagon Contributor",
                "comments": "",
                "subjects": subjects,
                "abstract": re.sub(r"<[^>]+>", " ", desc).strip(),
                "provenance": "",
            }
        )
    return papers


def work_to_paper(work: Dict[str, Any]) -> Optional[Dict[str, str]]:
    """Map one `/api/v1/works` record onto the unified paper dict used by the whole app."""
    identifier = str(work.get("identifier") or "").strip()
    title = re.sub(r"\s+", " ", str(work.get("title") or "")).strip()
    if not identifier or not title:
        return None

    version = work.get("versionNumber")
    versioned = f"{identifier}v{version}" if version else identifier
    links = work.get("links") or {}
    record_url = str(links.get("record") or f"{HEXAGON_BASE}/abs/{versioned}")
    pdf_url = str(links.get("pdf") or f"{HEXAGON_BASE}/pdf/{versioned}")

    author_names = [
        str(a.get("name")).strip()
        for a in (work.get("authors") or [])
        if isinstance(a, dict) and str(a.get("name") or "").strip()
    ]
    authors = ", ".join(author_names) or str(work.get("sponsorName") or "Hexagon Contributor")

    subjects = [str(work.get("subject") or "").strip()]
    subjects += [str(s).strip() for s in (work.get("crossListSubjects") or [])]
    subjects = [s for s in dict.fromkeys(subjects) if s]

    comments_parts = [str(work.get("comments") or "").strip()]
    if work.get("doi"):
        comments_parts.append(f"DOI: {work['doi']}")
    if work.get("arxivId"):
        comments_parts.append(f"arXiv: {work['arxivId']}")
    if work.get("mscCodes"):
        comments_parts.append("MSC: " + ", ".join(str(c) for c in work["mscCodes"]))
    if work.get("tags"):
        comments_parts.append("Tags: " + ", ".join(str(t) for t in work["tags"]))
    if work.get("license"):
        comments_parts.append(f"License: {work['license']}")
    tools = [str(t.get("provider") or "").strip() for t in (work.get("tools") or []) if isinstance(t, dict)]
    tools = [t for t in dict.fromkeys(tools) if t]
    if tools:
        comments_parts.append("Tools: " + ", ".join(tools))
    if work.get("pageCount"):
        comments_parts.append(f"{work['pageCount']} pages")
    comments = " ".join(p for p in comments_parts if p).strip()

    provenance = AUTHORSHIP_LABELS.get(str(work.get("authorshipMode") or "").lower(), "")
    understanding = str(work.get("humanUnderstanding") or "").strip()
    if understanding:
        provenance = (provenance + f" · Human understanding: {understanding}").strip(" ·")

    return {
        "paper_id": f"hexagon:{versioned}",
        "source": "hexagon",
        "main_page": record_url,
        "pdf": pdf_url,
        "html_url": record_url,
        "title": title,
        "authors": authors,
        "comments": comments,
        "subjects": "; ".join(subjects) or "math.GM",
        "abstract": str(work.get("abstract") or "").strip(),
        "provenance": provenance,
        "published_at": str(work.get("publishedAt") or work.get("createdAt") or ""),
        "source_url": str(links.get("source") or ""),
    }


def fetch_hexagon_api(max_papers: int = 80, timeout: int = 25) -> List[Dict[str, str]]:
    """Page through the official JSON API until `max_papers` works are collected."""
    papers: List[Dict[str, str]] = []
    seen: Set[str] = set()
    cursor = ""
    while len(papers) < max_papers:
        params: Dict[str, Any] = {"limit": min(100, max(1, max_papers - len(papers)))}
        if cursor:
            params["cursor"] = cursor
        resp = requests.get(HEXAGON_API_WORKS, params=params, headers=DEFAULT_HEADERS, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
        works = payload.get("works") or []
        if not works:
            break
        for work in works:
            paper = work_to_paper(work)
            if paper and paper["paper_id"] not in seen:
                seen.add(paper["paper_id"])
                papers.append(paper)
        page = payload.get("page") or {}
        cursor = str(page.get("next_cursor") or "")
        if not cursor or not page.get("has_more"):
            break
    return papers[:max_papers]


def fetch_hexagon_work(paper_id: str, timeout: int = 25) -> Optional[Dict[str, str]]:
    """Look a single Hexagon work up by id (accepts `hexagon:2612.00020v1` or `2612.00020`)."""
    identifier = str(paper_id or "").strip()
    if identifier.lower().startswith("hexagon:"):
        identifier = identifier.split(":", 1)[1]
    if not identifier:
        return None
    try:
        resp = requests.get(
            f"{HEXAGON_API_WORKS}/{identifier}", headers=DEFAULT_HEADERS, timeout=timeout
        )
        resp.raise_for_status()
        payload = resp.json()
    except Exception as err:
        logger.warning("Hexagon work lookup failed for %s: %s", paper_id, err)
        return None
    work = payload.get("work") if isinstance(payload, dict) else None
    return work_to_paper(work) if isinstance(work, dict) else None


def get_hexagon_papers(
    categories: Optional[List[str]] = None,
    data_dir: str = "./data",
    max_papers: int = 80,
    exclude_ids: Optional[Set[str]] = None,
    timeout: int = 25,
) -> List[Dict[str, str]]:
    """Fetch recent math preprints from Hexagon Math (https://hexagonmath.org/) with daily cache."""
    os.makedirs(data_dir, exist_ok=True)
    beijing_now = datetime.datetime.now(pytz.timezone("Asia/Shanghai"))
    date_tag = beijing_now.strftime("%Y-%m-%d")
    cache_path = os.path.join(data_dir, f"hexagon_{date_tag}.jsonl")

    if os.path.exists(cache_path):
        logger.info("Loading cached Hexagon papers from %s", cache_path)
        with open(cache_path, "r", encoding="utf-8") as f:
            papers = [json.loads(line) for line in f if line.strip()]
    else:
        papers = []
        # 1) official JSON API - the only source that supports real cursor pagination
        try:
            logger.info("Fetching latest preprints from %s ...", HEXAGON_API_WORKS)
            papers = fetch_hexagon_api(max_papers=max_papers, timeout=timeout)
        except Exception as err:
            logger.warning("Hexagon API failed, falling back to RSS/HTML: %s", err)

        # 2) RSS feed
        if not papers:
            try:
                resp = requests.get(HEXAGON_RSS_ALL, headers=DEFAULT_HEADERS, timeout=timeout)
                if resp.status_code == 200:
                    papers = parse_hexagon_rss(resp.text)
            except Exception as err:
                logger.warning("Hexagon RSS failed: %s", err)

        # 3) homepage HTML (last resort; the site is a client-rendered app so this rarely hits)
        if not papers:
            try:
                resp = requests.get(HEXAGON_BASE, headers=DEFAULT_HEADERS, timeout=timeout)
                resp.raise_for_status()
                papers = parse_hexagon_html(resp.text)
            except Exception as err:
                logger.warning("Failed to fetch Hexagon Math preprints: %s", err)

        papers = papers[:max_papers]
        if papers:
            with open(cache_path, "w", encoding="utf-8") as f:
                for p in papers:
                    f.write(json.dumps(p, ensure_ascii=False) + "\n")

    if categories:
        allowed = {c.strip().lower() for c in categories if c.strip()}
        filtered = []
        for p in papers:
            p_subjs = {s.strip().lower() for s in p.get("subjects", "").split(";") if s.strip()}
            if not p_subjs or (p_subjs & allowed):
                filtered.append(p)
        papers = filtered

    if exclude_ids:
        papers = [p for p in papers if p["paper_id"] not in exclude_ids]
    return papers
