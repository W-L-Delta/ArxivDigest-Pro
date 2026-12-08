"""arXiv paper crawler with multi-category support, Atom API fallback, and method extraction."""
import datetime
import io
import json
import logging
import os
import re
import time
import xml.etree.ElementTree as ET
from typing import Dict, List, Optional, Set

import pytz
import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

DEFAULT_HEADERS = {
    "User-Agent": "ArxivDigest-Pro/2.1 (+https://github.com/AutoLLM/ArxivDigest)"
}


def clean_arxiv_id(raw_id: str) -> str:
    """Normalize an arXiv identifier by stripping URL/path/version prefixes."""
    text = raw_id.strip()
    text = re.sub(r"^(?:https?://arxiv\.org)?/?(abs|pdf|html)/", "", text)
    text = text.replace("arXiv:", "").strip()
    text = re.sub(r"v\d+$", "", text)
    return text


def parse_arxiv_new_html(html_text: str) -> List[Dict[str, str]]:
    """Parse https://arxiv.org/list/<cat>/new HTML into a list of paper dicts."""
    soup = BeautifulSoup(html_text, "html.parser")
    content = soup.find("div", {"id": "content"})
    if not content:
        return []

    papers: List[Dict[str, str]] = []
    dl_elements = content.find_all("dl")
    if not dl_elements:
        return []

    first_dl = dl_elements[0]
    dt_list = first_dl.find_all("dt")
    dd_list = first_dl.find_all("dd")

    for dt, dd in zip(dt_list, dd_list):
        abs_link = dt.find("a", title="Abstract") or dt.find("a", href=re.compile(r"/abs/"))
        if not abs_link or not abs_link.get("href"):
            continue
        paper_id = clean_arxiv_id(abs_link["href"])

        title_el = dd.find("div", class_=re.compile(r"list-title"))
        authors_el = dd.find("div", class_=re.compile(r"list-authors"))
        comments_el = dd.find("div", class_=re.compile(r"list-comments"))
        subjects_el = dd.find("div", class_=re.compile(r"list-subjects"))
        abstract_el = dd.find("p", class_="mathjax")

        title = title_el.get_text(" ", strip=True) if title_el else ""
        title = re.sub(r"^Title:\s*", "", title).strip()

        authors = authors_el.get_text(" ", strip=True) if authors_el else ""
        authors = re.sub(r"^Authors:\s*", "", authors).strip()

        comments = comments_el.get_text(" ", strip=True) if comments_el else ""
        comments = re.sub(r"^Comments:\s*", "", comments).strip()

        subjects = subjects_el.get_text(" ", strip=True) if subjects_el else ""
        subjects = re.sub(r"^Subjects:\s*", "", subjects).strip()

        abstract = abstract_el.get_text(" ", strip=True) if abstract_el else ""
        abstract = re.sub(r"\s+", " ", abstract).strip()

        if not title or not paper_id:
            continue

        papers.append(
            {
                "paper_id": paper_id,
                "main_page": f"https://arxiv.org/abs/{paper_id}",
                "pdf": f"https://arxiv.org/pdf/{paper_id}.pdf",
                "html_url": f"https://arxiv.org/html/{paper_id}",
                "title": title,
                "authors": authors,
                "comments": comments,
                "subjects": subjects,
                "abstract": abstract,
            }
        )
    return papers


def fetch_new_papers_by_category(
    category: str, timeout: int = 30
) -> List[Dict[str, str]]:
    """Fetch today's new submissions page for a single arXiv category."""
    url = f"https://arxiv.org/list/{category}/new"
    logger.info("Fetching %s ...", url)
    resp = requests.get(url, headers=DEFAULT_HEADERS, timeout=timeout)
    resp.raise_for_status()
    return parse_arxiv_new_html(resp.text)


def fetch_recent_papers_via_api(
    categories: List[str],
    days_back: int = 2,
    max_results: int = 120,
    timeout: int = 30,
) -> List[Dict[str, str]]:
    """Fallback & backfill query using official arXiv Atom API sorted by submittedDate."""
    cat_query = " OR ".join(f"cat:{c}" for c in categories)
    params = {
        "search_query": cat_query,
        "start": 0,
        "max_results": max_results,
        "sortBy": "submittedDate",
        "sortOrder": "descending",
    }
    url = "https://export.arxiv.org/api/query"
    logger.info("Querying arXiv Atom API for %s (max_results=%d)...", categories, max_results)
    resp = requests.get(url, params=params, headers=DEFAULT_HEADERS, timeout=timeout)
    resp.raise_for_status()

    ns = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
    root = ET.fromstring(resp.text)
    cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=max(days_back, 1) + 2)

    papers: List[Dict[str, str]] = []
    for entry in root.findall("atom:entry", ns):
        id_text = entry.findtext("atom:id", default="", namespaces=ns)
        paper_id = clean_arxiv_id(id_text)
        if not paper_id:
            continue

        published_str = entry.findtext("atom:published", default="", namespaces=ns)
        if published_str:
            try:
                pub_dt = datetime.datetime.fromisoformat(published_str.replace("Z", "+00:00"))
                if pub_dt < cutoff:
                    continue
            except ValueError:
                pass

        title = re.sub(r"\s+", " ", entry.findtext("atom:title", default="", namespaces=ns)).strip()
        abstract = re.sub(r"\s+", " ", entry.findtext("atom:summary", default="", namespaces=ns)).strip()
        comments = re.sub(r"\s+", " ", entry.findtext("arxiv:comment", default="", namespaces=ns)).strip()
        authors = ", ".join(
            a.findtext("atom:name", default="", namespaces=ns).strip()
            for a in entry.findall("atom:author", ns)
        )
        cats = [c.attrib.get("term", "") for c in entry.findall("atom:category", ns) if c.attrib.get("term")]
        subjects = "; ".join(cats)

        papers.append(
            {
                "paper_id": paper_id,
                "main_page": f"https://arxiv.org/abs/{paper_id}",
                "pdf": f"https://arxiv.org/pdf/{paper_id}.pdf",
                "html_url": f"https://arxiv.org/html/{paper_id}",
                "title": title,
                "authors": authors,
                "comments": comments,
                "subjects": subjects,
                "abstract": abstract,
            }
        )
    return papers


def get_papers(
    categories: List[str],
    data_dir: str = "./data",
    backfill_days: int = 2,
    max_papers: int = 300,
    exclude_ids: Optional[Set[str]] = None,
) -> List[Dict[str, str]]:
    """Fetch deduplicated papers across multiple arXiv categories with local daily caching."""
    os.makedirs(data_dir, exist_ok=True)
    beijing_now = datetime.datetime.now(pytz.timezone("Asia/Shanghai"))
    date_tag = beijing_now.strftime("%Y-%m-%d")
    cat_slug = "_".join(c.replace(".", "-") for c in sorted(categories))[:80]
    cache_path = os.path.join(data_dir, f"papers_{date_tag}_{cat_slug}.jsonl")

    if os.path.exists(cache_path):
        logger.info("Loading cached papers from %s", cache_path)
        with open(cache_path, "r", encoding="utf-8") as f:
            papers = [json.loads(line) for line in f if line.strip()]
    else:
        seen_ids: Set[str] = set()
        papers = []
        for cat in categories:
            try:
                batch = fetch_new_papers_by_category(cat)
                for p in batch:
                    if p["paper_id"] not in seen_ids:
                        seen_ids.add(p["paper_id"])
                        papers.append(p)
                time.sleep(0.6)
            except Exception as err:
                logger.warning("Failed to scrape /list/%s/new: %s", cat, err)

        if len(papers) < 20 and backfill_days > 0:
            try:
                api_papers = fetch_recent_papers_via_api(
                    categories=categories,
                    days_back=backfill_days,
                    max_results=min(max_papers, 150),
                )
                for p in api_papers:
                    if p["paper_id"] not in seen_ids:
                        seen_ids.add(p["paper_id"])
                        papers.append(p)
            except Exception as err:
                logger.warning("Atom API fallback failed: %s", err)

        papers = papers[:max_papers]
        with open(cache_path, "w", encoding="utf-8") as f:
            for p in papers:
                f.write(json.dumps(p, ensure_ascii=False) + "\n")

    if exclude_ids:
        papers = [p for p in papers if p["paper_id"] not in exclude_ids]
    return papers


def extract_method_excerpt(paper: Dict[str, str], max_chars: int = 9000) -> str:
    """
    Attempt to fetch Introduction + Method sections from arXiv HTML (fast, clean),
    falling back to PDF first pages if HTML is unavailable, and finally empty string.
    """
    paper_id = paper["paper_id"]

    html_url = f"https://arxiv.org/html/{paper_id}"
    try:
        resp = requests.get(html_url, headers=DEFAULT_HEADERS, timeout=20)
        if resp.status_code == 200 and "ltx_document" in resp.text:
            soup = BeautifulSoup(resp.text, "html.parser")
            sections = soup.find_all("section", class_=re.compile(r"ltx_section"))
            collected: List[str] = []
            for sec in sections:
                heading = sec.find(["h1", "h2", "h3"])
                h_text = heading.get_text(" ", strip=True).lower() if heading else ""
                if any(
                    kw in h_text
                    for kw in [
                        "intro",
                        "method",
                        "approach",
                        "model",
                        "architect",
                        "framework",
                        "preliminar",
                        "formulat",
                        "algorithm",
                        "mechanism",
                        "design",
                    ]
                ):
                    text = re.sub(r"\s+", " ", sec.get_text(" ", strip=True))
                    collected.append(text)
            if not collected and sections:
                for sec in sections[:3]:
                    collected.append(re.sub(r"\s+", " ", sec.get_text(" ", strip=True)))
            merged = "\n\n".join(collected).strip()
            if merged:
                return merged[:max_chars]
    except Exception as err:
        logger.debug("HTML extraction failed for %s: %s", paper_id, err)

    try:
        from pypdf import PdfReader

        pdf_url = f"https://arxiv.org/pdf/{paper_id}.pdf"
        resp = requests.get(pdf_url, headers=DEFAULT_HEADERS, timeout=25)
        if resp.status_code == 200 and resp.content[:4] == b"%PDF":
            reader = PdfReader(io.BytesIO(resp.content))
            chunks = []
            for page in reader.pages[:5]:
                txt = page.extract_text() or ""
                chunks.append(re.sub(r"\s+", " ", txt).strip())
                if sum(len(c) for c in chunks) >= max_chars:
                    break
            merged = "\n\n".join(chunks).strip()
            if merged:
                return merged[:max_chars]
    except Exception as err:
        logger.debug("PDF extraction failed for %s: %s", paper_id, err)

    return ""
