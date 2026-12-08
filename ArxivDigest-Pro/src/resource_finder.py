"""Extract and enrich PDF, open-source code repos, and model weight links for arXiv papers."""
import logging
import os
import re
from typing import Any, Dict, List, Set

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

DEFAULT_HEADERS = {
    "User-Agent": "ArxivDigest-Pro/2.1 (+https://github.com/AutoLLM/ArxivDigest)"
}

URL_PATTERN = re.compile(r"https?://[^\s<>\"'\]\)\}，。；、]+")

CODE_HOST_PATTERNS = (
    re.compile(r"https?://(?:www\.)?github\.com/[\w\-.]+/[\w\-.]+", re.I),
    re.compile(r"https?://(?:www\.)?gitlab\.com/[\w\-.]+/[\w\-.]+", re.I),
    re.compile(r"https?://codeberg\.org/[\w\-.]+/[\w\-.]+", re.I),
)

WEIGHT_HOST_PATTERNS = (
    re.compile(r"https?://(?:www\.)?huggingface\.co/(?!papers/|docs/|blog/)[\w\-.]+/[\w\-.]+", re.I),
    re.compile(r"https?://(?:www\.)?modelscope\.cn/models/[\w\-.]+/[\w\-.]+", re.I),
    re.compile(r"https?://(?:www\.)?civitai\.com/models/\d+", re.I),
)

PROJECT_HOST_PATTERNS = (
    re.compile(r"https?://[\w\-.]+\.github\.io(?:/[\w\-./]*)?", re.I),
    re.compile(r"https?://(?:www\.)?huggingface\.co/spaces/[\w\-.]+/[\w\-.]+", re.I),
)

IGNORED_URLS_SUBSTRINGS = (
    "github.com/AutoLLM/ArxivDigest",
    "arxiv.org/abs/",
    "arxiv.org/pdf/",
    "arxiv.org/html/",
    "creativecommons.org",
    "orcid.org",
    "doi.org",
)


def _clean_url(url: str) -> str:
    return url.rstrip(".,;:!?)\"'`").strip()


def extract_urls_from_text(text: str) -> List[str]:
    """Extract and clean all HTTP(S) URLs from plain text."""
    if not text:
        return []
    found = [_clean_url(u) for u in URL_PATTERN.findall(text)]
    seen: Set[str] = set()
    result: List[str] = []
    for u in found:
        if any(bad in u for bad in IGNORED_URLS_SUBSTRINGS):
            continue
        if u not in seen:
            seen.add(u)
            result.append(u)
    return result


def classify_resource_urls(urls: List[str]) -> Dict[str, List[str]]:
    """Classify candidate URLs into code_urls, weight_urls, and project_urls."""
    code_urls: List[str] = []
    weight_urls: List[str] = []
    project_urls: List[str] = []

    seen_code: Set[str] = set()
    seen_weight: Set[str] = set()
    seen_project: Set[str] = set()

    for raw in urls:
        u = _clean_url(raw)
        if not u or any(bad in u for bad in IGNORED_URLS_SUBSTRINGS):
            continue

        matched_weight = False
        for pat in WEIGHT_HOST_PATTERNS:
            m = pat.match(u)
            if m:
                # Skip huggingface spaces (treat as project/demo) and datasets
                lower_u = u.lower()
                if "/spaces/" in lower_u:
                    break
                if "/datasets/" in lower_u:
                    matched_weight = True
                    break
                canonical = m.group(0).rstrip("/")
                if canonical not in seen_weight:
                    seen_weight.add(canonical)
                    weight_urls.append(canonical)
                matched_weight = True
                break
        if matched_weight:
            continue

        matched_code = False
        for pat in CODE_HOST_PATTERNS:
            m = pat.match(u)
            if m:
                canonical = m.group(0).rstrip("/")
                if canonical.endswith(".git"):
                    canonical = canonical[:-4]
                if canonical not in seen_code:
                    seen_code.add(canonical)
                    code_urls.append(canonical)
                matched_code = True
                break
        if matched_code:
            continue

        for pat in PROJECT_HOST_PATTERNS:
            m = pat.match(u)
            if m:
                canonical = m.group(0).rstrip("/")
                if canonical not in seen_project:
                    seen_project.add(canonical)
                    project_urls.append(canonical)
                break

    return {
        "code_urls": code_urls,
        "weight_urls": weight_urls,
        "project_urls": project_urls,
    }


def _query_huggingface_for_paper(paper_id: str, timeout: int = 12) -> Dict[str, List[str]]:
    """Query Hugging Face Papers & Models public APIs by arXiv ID for official code & weights."""
    candidate_urls: List[str] = []

    # 1. Hugging Face Papers API (often includes githubRepo & projectPage)
    try:
        resp = requests.get(
            f"https://huggingface.co/api/papers/{paper_id}",
            headers=DEFAULT_HEADERS,
            timeout=timeout,
        )
        if resp.status_code == 200:
            data = resp.json()
            for key in ("githubRepo", "projectPage"):
                val = data.get(key)
                if isinstance(val, str) and val.startswith("http"):
                    candidate_urls.append(val)
    except Exception as err:
        logger.debug("HF Papers API lookup failed for %s: %s", paper_id, err)

    # 2. Hugging Face Models API filtered by exact arxiv:<paper_id> tag
    weight_urls: List[str] = []
    try:
        resp = requests.get(
            "https://huggingface.co/api/models",
            params={"filter": f"arxiv:{paper_id}", "limit": 5},
            headers=DEFAULT_HEADERS,
            timeout=timeout,
        )
        if resp.status_code == 200:
            models = resp.json()
            if isinstance(models, list):
                for m in models:
                    mid = m.get("id") or m.get("modelId")
                    if mid:
                        weight_urls.append(f"https://huggingface.co/{mid}")
    except Exception as err:
        logger.debug("HF Models API lookup failed for %s: %s", paper_id, err)

    classified = classify_resource_urls(candidate_urls + weight_urls)
    return classified


def _extract_links_from_arxiv_html(paper_id: str, timeout: int = 15) -> List[str]:
    """Scan hyperlinks in the arXiv HTML version (title/abstract/intro) for code & weights."""
    try:
        resp = requests.get(
            f"https://arxiv.org/html/{paper_id}",
            headers=DEFAULT_HEADERS,
            timeout=timeout,
        )
        if resp.status_code != 200:
            return []
        soup = BeautifulSoup(resp.text, "html.parser")
        hrefs: List[str] = []
        for a in soup.find_all("a", href=True):
            href = str(a["href"]).strip()
            if href.startswith("http"):
                hrefs.append(href)
        return hrefs
    except Exception as err:
        logger.debug("arXiv HTML link scan failed for %s: %s", paper_id, err)
        return []


def download_paper_pdf(
    paper: Dict[str, Any], pdf_dir: str, timeout: int = 35
) -> str:
    """Download arXiv/Hexagon PDF to local directory; returns saved path or empty string on failure."""
    os.makedirs(pdf_dir, exist_ok=True)
    raw_pid = str(paper["paper_id"])
    safe_pid = re.sub(r"[^a-zA-Z0-9._\-]", "_", raw_pid)
    pdf_url = paper.get("pdf") or f"https://arxiv.org/pdf/{raw_pid}.pdf"
    dest_path = os.path.join(pdf_dir, f"{safe_pid}.pdf")

    if os.path.exists(dest_path) and os.path.getsize(dest_path) > 1024:
        return dest_path

    try:
        resp = requests.get(pdf_url, headers=DEFAULT_HEADERS, timeout=timeout, stream=True)
        resp.raise_for_status()
        with open(dest_path, "wb") as f:
            for chunk in resp.iter_content(chunk_size=16384):
                if chunk:
                    f.write(chunk)
        # Sanity check PDF header
        with open(dest_path, "rb") as f:
            if f.read(4) != b"%PDF":
                os.remove(dest_path)
                return ""
        return dest_path
    except Exception as err:
        logger.warning("Failed to download PDF for %s: %s", raw_pid, err)
        if os.path.exists(dest_path):
            try:
                os.remove(dest_path)
            except OSError:
                pass
        return ""


def enrich_paper_resources(
    paper: Dict[str, Any],
    enable_remote_lookup: bool = True,
    download_pdf: bool = False,
    pdf_dir: str = "./outputs/pdfs",
) -> Dict[str, Any]:
    """
    Populate `resources` dict on a paper with:
      - pdf_url, local_pdf_path
      - code_urls (GitHub / GitLab / Codeberg)
      - weight_urls (Hugging Face / ModelScope / Civitai)
      - project_urls (github.io / HF Spaces)
    """
    paper_id = paper["paper_id"]
    raw_urls: List[str] = []

    # 1. Extract from abstract, comments, and any cached method excerpt
    for field in ("abstract", "comments", "method_excerpt"):
        raw_urls.extend(extract_urls_from_text(str(paper.get(field, ""))))

    # 2. Remote lookup: arXiv HTML links + Hugging Face Papers/Models API
    if enable_remote_lookup:
        raw_urls.extend(_extract_links_from_arxiv_html(paper_id))
        hf_res = _query_huggingface_for_paper(paper_id)
        raw_urls.extend(hf_res["code_urls"])
        raw_urls.extend(hf_res["weight_urls"])
        raw_urls.extend(hf_res["project_urls"])

    classified = classify_resource_urls(raw_urls)

    local_pdf_path = ""
    if download_pdf:
        local_pdf_path = download_paper_pdf(paper, pdf_dir=pdf_dir)

    resources = {
        "pdf_url": paper.get("pdf") or f"https://arxiv.org/pdf/{paper_id}.pdf",
        "local_pdf_path": local_pdf_path,
        "code_urls": classified["code_urls"][:3],
        "weight_urls": classified["weight_urls"][:3],
        "project_urls": classified["project_urls"][:2],
    }
    enriched = dict(paper)
    enriched["resources"] = resources
    return enriched
