"""
Social buzz tracker (Hugging Face Daily Papers + hf-mirror fallback + Emergent Mind + arXiv fallback)
and full ecosystem links.
"""
import logging
import re
import xml.etree.ElementTree as ET
from typing import Any, Dict, List

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
}

ECOSYSTEM_TOOLS = {
    "video_poster": [
        {"name": "vidxiv (开源)", "url": "https://github.com/gauravfs-14/vidxiv", "desc": "论文转竖屏快节奏 2x 解说短视频"},
        {"name": "Paper2Video (开源)", "url": "https://github.com/showlab/Paper2Video", "desc": "自动写分镜、抠原论文图表并配音加字幕渲染解说视频"},
        {"name": "Paper2Poster (开源)", "url": "https://github.com/Paper2Poster/Paper2Poster", "desc": "NeurIPS 2025 多智能体，将长 PDF 浓缩为学术海报"},
    ],
    "swipe_tok": [
        {"name": "PaperSwipe (学术探探)", "url": "https://paperswipe.co/", "desc": "右滑喜欢入 24h 待精读、左滑跳过，手机通勤速筛"},
        {"name": "ArxivTok (网页版)", "url": "https://arxivtok.vercel.app/", "desc": "学术版抖音：竖屏无限刷、双击点赞、支持 LaTeX 渲染"},
        {"name": "ArxivTok (GitHub)", "url": "https://github.com/Miguel07Alm/arxivtok", "desc": "ArxivTok 开源仓库"},
    ],
    "notes_comments": [
        {"name": "alphaXiv", "url": "https://www.alphaxiv.org/", "desc": "论文段落旁实时看全球研究者评论与记笔记"},
        {"name": "Hugging Face Daily Papers", "url": "https://huggingface.co/papers", "desc": "AI 圈每日热榜，带点赞与社区短评"},
        {"name": "ReadPaper", "url": "https://readpaper.com/", "desc": "边读 PDF 边实时记笔记、划词翻译与导图"},
    ],
    "cards_buzz": [
        {"name": "Cool Papers", "url": "https://papers.cool/", "desc": "极简卡片式信息流与快捷键速刷"},
        {"name": "Emergent Mind", "url": "https://www.emergentmind.com/", "desc": "追踪全网/X 上大佬热议的 arXiv 论文亮点与争议点"},
    ],
    "idea_check": [
        {"name": "arXiv Xplorer", "url": "https://www.arxivxplorer.com/", "desc": "大白话语义搜索，查模糊点子最接近的论文"},
        {"name": "Connected Papers", "url": "https://www.connectedpapers.com/", "desc": "输入接近论文画出相关工作关系星图，防漏查"},
        {"name": "Elicit", "url": "https://elicit.com/", "desc": "自然语言提问研究假设，自动整理各家做法对比表"},
    ],
}


def build_paper_ecosystem_links(paper_id: str, source: str = "arxiv") -> Dict[str, str]:
    clean_id = re.sub(r"v\d+$", "", paper_id.replace("arXiv:", "").strip())
    src_low = (source or "arxiv").strip().lower()
    is_arxiv = src_low in ("arxiv", "huggingface") and not clean_id.lower().startswith("hexagon:") and bool(clean_id)
    if is_arxiv:
        return {
            "alphaxiv": f"https://www.alphaxiv.org/abs/{clean_id}",
            "hf_papers": f"https://huggingface.co/papers/{clean_id}",
            "cool_papers": f"https://papers.cool/arxiv/{clean_id}",
            "emergent_mind": f"https://www.emergentmind.com/papers/{clean_id}",
            "connected_papers": f"https://www.connectedpapers.com/main/{clean_id}",
            "notebooklm": "https://notebooklm.google.com/",
            "readpaper": "https://readpaper.com/",
            "paperswipe": "https://paperswipe.co/",
            "arxivtok": "https://arxivtok.vercel.app/",
            "vidxiv": "https://github.com/gauravfs-14/vidxiv",
            "paper2video": "https://github.com/showlab/Paper2Video",
            "paper2poster": "https://github.com/Paper2Poster/Paper2Poster",
        }
    return {
        "alphaxiv": "https://www.alphaxiv.org/",
        "hf_papers": "https://huggingface.co/papers",
        "cool_papers": "https://papers.cool/",
        "emergent_mind": "https://www.emergentmind.com/",
        "connected_papers": "https://www.connectedpapers.com/",
        "notebooklm": "https://notebooklm.google.com/",
        "readpaper": "https://readpaper.com/",
        "paperswipe": "https://paperswipe.co/",
        "arxivtok": "https://arxivtok.vercel.app/",
        "vidxiv": "https://github.com/gauravfs-14/vidxiv",
        "paper2video": "https://github.com/showlab/Paper2Video",
        "paper2poster": "https://github.com/Paper2Poster/Paper2Poster",
    }


def fetch_hf_daily_buzz(limit: int = 15, timeout: int = 8) -> List[Dict[str, Any]]:
    endpoints = [
        ("https://huggingface.co/api/daily_papers", "Hugging Face Daily Papers"),
        ("https://hf-mirror.com/api/daily_papers", "Hugging Face Daily Papers (Mirror)"),
    ]
    for api_url, src_label in endpoints:
        try:
            resp = requests.get(api_url, params={"limit": limit}, headers=DEFAULT_HEADERS, timeout=timeout)
            if resp.status_code != 200:
                continue
            raw = resp.json()
            if not isinstance(raw, list):
                continue
            items: List[Dict[str, Any]] = []
            for entry in raw[:limit]:
                if not isinstance(entry, dict):
                    continue
                paper = entry.get("paper") or entry
                pid = str(paper.get("id", "")).strip()
                if not pid:
                    continue
                items.append(
                    {
                        "paper_id": pid,
                        "title": str(paper.get("title", "")).strip() or pid,
                        "url": f"https://huggingface.co/papers/{pid}",
                        "summary": str(entry.get("summary") or paper.get("summary") or "").strip()[:360],
                        "upvotes": int(paper.get("upvotes") or 0),
                        "num_comments": int(entry.get("numComments") or 0),
                        "source": src_label,
                        "links": build_paper_ecosystem_links(pid, "arxiv"),
                        "pdf_url": f"https://arxiv.org/pdf/{pid}.pdf",
                    }
                )
            if items:
                items.sort(key=lambda x: x["upvotes"], reverse=True)
                return items
        except Exception as err:
            logger.debug("HF daily papers fetch failed (%s): %s", api_url, err)
    return []


def fetch_emergent_mind_buzz(limit: int = 10, timeout: int = 8) -> List[Dict[str, Any]]:
    try:
        resp = requests.get("https://www.emergentmind.com/", headers=DEFAULT_HEADERS, timeout=timeout)
        if resp.status_code != 200:
            return []
        soup = BeautifulSoup(resp.text, "html.parser")
        seen = set()
        items: List[Dict[str, Any]] = []
        for a in soup.find_all("a", href=re.compile(r"/papers/\d{4}\.\d+")):
            m = re.search(r"/papers/(\d{4}\.\d+)", str(a["href"]))
            if not m:
                continue
            pid = m.group(1)
            if pid in seen:
                continue
            seen.add(pid)
            title = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
            if len(title) < 10:
                continue
            parent = a.find_parent(["article", "div", "li"])
            snippet = ""
            if parent:
                p_el = parent.find("p")
                if p_el:
                    snippet = re.sub(r"\s+", " ", p_el.get_text(" ", strip=True))[:320]
            items.append(
                {
                    "paper_id": pid,
                    "title": title,
                    "url": f"https://www.emergentmind.com/papers/{pid}",
                    "summary": snippet or "正在 X / Twitter 与学术社区热议，点击直达 Emergent Mind 查看讨论亮点。",
                    "upvotes": 0,
                    "num_comments": 0,
                    "source": "Emergent Mind (X/社交热议)",
                    "links": build_paper_ecosystem_links(pid, "arxiv"),
                    "pdf_url": f"https://arxiv.org/pdf/{pid}.pdf",
                }
            )
            if len(items) >= limit:
                break
        return items
    except Exception as err:
        logger.debug("Emergent Mind fetch failed: %s", err)
        return []


def fetch_arxiv_hot_fallback(limit: int = 8, timeout: int = 8) -> List[Dict[str, Any]]:
    """Fallback when Hugging Face / Emergent Mind are blocked by local firewall."""
    try:
        resp = requests.get(
            "https://export.arxiv.org/api/query",
            params={"search_query": "cat:cs.AI OR cat:cs.LG", "sortBy": "submittedDate", "sortOrder": "descending", "max_results": limit},
            headers=DEFAULT_HEADERS,
            timeout=timeout,
        )
        if resp.status_code != 200:
            return []
        root = ET.fromstring(resp.text)
        ns = {"a": "http://www.w3.org/2005/Atom"}
        items: List[Dict[str, Any]] = []
        for entry in root.findall("a:entry", ns):
            raw_id = (entry.findtext("a:id", "", ns) or "").strip()
            pid = raw_id.rsplit("/", 1)[-1]
            clean_id = re.sub(r"v\d+$", "", pid)
            title = re.sub(r"\s+", " ", (entry.findtext("a:title", "", ns) or "")).strip()
            summary = re.sub(r"\s+", " ", (entry.findtext("a:summary", "", ns) or "")).strip()[:300]
            if not clean_id or not title:
                continue
            items.append(
                {
                    "paper_id": clean_id,
                    "title": title,
                    "url": f"https://arxiv.org/abs/{clean_id}",
                    "summary": summary,
                    "upvotes": 0,
                    "num_comments": 0,
                    "source": "arXiv 最新热榜 (备用源)",
                    "links": build_paper_ecosystem_links(clean_id, "arxiv"),
                    "pdf_url": f"https://arxiv.org/pdf/{clean_id}.pdf",
                }
            )
        return items
    except Exception as err:
        logger.debug("arXiv fallback buzz failed: %s", err)
        return []


def get_social_buzz_feed(limit: int = 15) -> Dict[str, Any]:
    hf_items = fetch_hf_daily_buzz(limit=limit)
    em_items = fetch_emergent_mind_buzz(limit=max(8, limit // 2))
    sources_status = {
        "huggingface": {"ok": bool(hf_items), "count": len(hf_items)},
        "emergent_mind": {"ok": bool(em_items), "count": len(em_items)},
    }

    # Rank-interleaved fusion so Emergent Mind items (which have 0 HF upvotes) are not squeezed out
    merged: Dict[str, Dict[str, Any]] = {}
    ordered_ids: List[str] = []
    hf_sorted = sorted(hf_items, key=lambda x: x.get("upvotes", 0), reverse=True)
    max_len = max(len(hf_sorted), len(em_items))
    for i in range(max_len):
        for bucket in (hf_sorted, em_items):
            if i >= len(bucket):
                continue
            item = dict(bucket[i])
            pid = item["paper_id"]
            if pid in merged:
                if "Emergent Mind" not in merged[pid].get("source", "") and "Emergent Mind" in item.get("source", ""):
                    merged[pid]["source"] = "HF Daily Papers + Emergent Mind"
                if item.get("upvotes", 0) > merged[pid].get("upvotes", 0):
                    merged[pid]["upvotes"] = item["upvotes"]
            else:
                merged[pid] = item
                ordered_ids.append(pid)

    notice = ""
    if not merged:
        for item in fetch_arxiv_hot_fallback(limit=min(limit, 8)):
            merged[item["paper_id"]] = item
            ordered_ids.append(item["paper_id"])
        if merged:
            notice = "Hugging Face / Emergent Mind 当前网络受限，已自动切换为 arXiv 最新热榜。"
        else:
            notice = "当前网络无法直连外网热榜接口（请检查代理或网络），可直接点击下方社区入口访问。"
    elif not hf_items or not em_items:
        missing_src = "Hugging Face Daily Papers" if not hf_items else "Emergent Mind"
        notice = f"{missing_src} 暂时拉取为空，当前展示另一数据源的实时热榜。"

    feed = [merged[pid] for pid in ordered_ids][:limit]
    return {
        "items": feed,
        "notice": notice,
        "sources_status": sources_status,
        "tools": ECOSYSTEM_TOOLS,
    }
