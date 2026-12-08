"""
Idea Novelty Checker (新点子查重实验室):
1. Translates a rough Chinese/English research idea into targeted arXiv & Semantic Scholar queries.
2. Fetches closest existing papers from arXiv Atom API + Semantic Scholar Graph API.
3. Uses LLM to produce a structured novelty & overlap report (撞车度评分 + 已有工作对比表 + 差异化建议).
4. Provides direct links to arXiv Xplorer, Connected Papers, and Elicit.
"""
import logging
import re
import xml.etree.ElementTree as ET
from typing import Any, Dict, List

import requests

from llm_client import LLMClient

logger = logging.getLogger(__name__)

DEFAULT_HEADERS = {
    "User-Agent": "ArxivDigest-Pro/3.1 (+https://github.com/AutoLLM/ArxivDigest)"
}

QUERY_GEN_PROMPT = """请把下面这个研究点子/假设拆解成 2 条最精准的英文学术检索短语（适合 arXiv 与 Semantic Scholar 检索，每条 3~6 个核心英文关键词），输出合法 JSON：
{
  "queries": ["query one", "query two"]
}

【用户的新点子】
{idea}
"""

COMPARE_PROMPT = """你是一位顶会/顶刊资深审稿人，正在帮研究者做【新点子查重（查别人有没有做过）】。
请把用户的新点子与下方检索到的最接近已有论文逐一比对，严格输出合法 JSON：
{
  "overlap_risk_score": 45,
  "verdict": "一句话结论：是否已经撞车、撞车程度如何（低/中/高）",
  "closest_papers": [
    {
      "paper_id": "原样复制输入中的 paper_id",
      "title": "论文标题",
      "url": "论文链接",
      "their_approach": "这篇已有论文的做法与核心结论（1-2句话）",
      "overlap_with_idea": "与用户点子的重叠点是什么",
      "key_difference": "用户点子相对它的差异/尚未被覆盖之处"
    }
  ],
  "differentiation_advice": [
    "差异化切入建议 1",
    "差异化切入建议 2"
  ]
}

【用户的新点子】
{idea}

【检索到的候选已有论文】
{candidates_block}
"""


def _build_arxiv_search_query(query: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9\-\s]+", " ", str(query or "")).strip()
    terms = [t for t in cleaned.split() if len(t) >= 2]
    if not terms:
        return f"all:{str(query or '').strip()}"
    return " AND ".join(f"all:{t}" for t in terms[:8])


def search_arxiv_candidates(
    query: str, max_results: int = 5, timeout: int = 15, status_out: Dict[str, Any] = None
) -> List[Dict[str, str]]:
    """Search arXiv Atom API by relevance for a keyword query."""
    try:
        resp = requests.get(
            "https://export.arxiv.org/api/query",
            params={
                "search_query": _build_arxiv_search_query(query),
                "start": 0,
                "max_results": max_results,
                "sortBy": "relevance",
                "sortOrder": "descending",
            },
            headers=DEFAULT_HEADERS,
            timeout=timeout,
        )
        if resp.status_code != 200:
            if status_out is not None:
                status_out["error"] = f"HTTP {resp.status_code}"
            return []
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        root = ET.fromstring(resp.text)
        out: List[Dict[str, str]] = []
        for entry in root.findall("atom:entry", ns):
            id_text = entry.findtext("atom:id", default="", namespaces=ns)
            pid = re.sub(r"v\d+$", "", id_text.split("/abs/")[-1].strip())
            title = re.sub(r"\s+", " ", entry.findtext("atom:title", default="", namespaces=ns)).strip()
            abstract = re.sub(r"\s+", " ", entry.findtext("atom:summary", default="", namespaces=ns)).strip()
            year = (entry.findtext("atom:published", default="", namespaces=ns) or "")[:4]
            if not title:
                continue
            out.append(
                {
                    "paper_id": pid,
                    "title": title,
                    "year": year,
                    "url": f"https://arxiv.org/abs/{pid}",
                    "connected_papers_url": f"https://www.connectedpapers.com/main/{pid}",
                    "abstract": abstract[:600],
                }
            )
        if status_out is not None:
            status_out["ok"] = True
            status_out["count"] = status_out.get("count", 0) + len(out)
        return out
    except Exception as err:
        logger.debug("arXiv idea search failed for %r: %s", query, err)
        if status_out is not None:
            status_out["error"] = str(err)[:160]
        return []


def search_semantic_scholar_candidates(
    query: str, limit: int = 5, timeout: int = 12, status_out: Dict[str, Any] = None
) -> List[Dict[str, str]]:
    """Search Semantic Scholar public Graph API (best-effort, no API key required)."""
    try:
        resp = requests.get(
            "https://api.semanticscholar.org/graph/v1/paper/search",
            params={
                "query": query,
                "limit": limit,
                "fields": "title,year,abstract,url,externalIds",
            },
            headers=DEFAULT_HEADERS,
            timeout=timeout,
        )
        if resp.status_code != 200:
            if status_out is not None:
                status_out["error"] = f"HTTP {resp.status_code}"
            return []
        items = resp.json().get("data") or []
        out: List[Dict[str, str]] = []
        for item in items:
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            ext = item.get("externalIds") or {}
            arxiv_id = str(ext.get("ArXiv") or "").strip()
            pid = arxiv_id or str(item.get("paperId") or "")[:12]
            url = f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else str(item.get("url") or "")
            cp_url = (
                f"https://www.connectedpapers.com/main/{arxiv_id}"
                if arxiv_id
                else "https://www.connectedpapers.com/"
            )
            out.append(
                {
                    "paper_id": pid,
                    "title": title,
                    "year": str(item.get("year") or ""),
                    "url": url,
                    "connected_papers_url": cp_url,
                    "abstract": str(item.get("abstract") or "")[:600],
                }
            )
        if status_out is not None:
            status_out["ok"] = True
            status_out["count"] = status_out.get("count", 0) + len(out)
        return out
    except Exception as err:
        logger.debug("Semantic Scholar idea search failed for %r: %s", query, err)
        if status_out is not None:
            status_out["error"] = str(err)[:160]
        return []


_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "using", "use", "based",
    "of", "to", "in", "on", "a", "an", "is", "are", "we", "our", "can", "how", "via",
    "研究", "方法", "模型", "论文", "一个", "一种", "我们", "如何", "基于", "的", "了", "和",
}

# Offline zh->en lexicon, only used when the LLM is unavailable: arXiv / Semantic Scholar
# index English, so a pure-Chinese idea would otherwise retrieve nothing.
_ZH_EN = {
    "扩散模型": "diffusion model", "大模型": "large language model", "大语言模型": "large language model",
    "语言模型": "language model", "多模态": "multimodal", "视觉": "vision", "图像": "image",
    "视频": "video", "语音": "speech", "文本": "text", "检索": "retrieval", "强化学习": "reinforcement learning",
    "机器人": "robot", "抓取": "grasping", "策略": "policy", "控制": "control", "规划": "planning",
    "导航": "navigation", "智能体": "agent", "智能": "intelligent", "推理": "reasoning",
    "微调": "fine-tuning", "预训练": "pretraining", "蒸馏": "distillation", "量化": "quantization",
    "剪枝": "pruning", "注意力": "attention", "Transformer": "transformer", "图神经网络": "graph neural network",
    "图": "graph", "知识图谱": "knowledge graph", "推荐": "recommendation", "搜索": "search",
    "生成": "generation", "生成式": "generative", "对抗": "adversarial", "自监督": "self-supervised",
    "半监督": "semi-supervised", "无监督": "unsupervised", "迁移学习": "transfer learning",
    "元学习": "meta learning", "持续学习": "continual learning", "联邦学习": "federated learning",
    "在线": "online", "离线": "offline", "实时": "real-time", "高效": "efficient", "加速": "acceleration",
    "压缩": "compression", "鲁棒": "robust", "鲁棒性": "robustness", "安全": "safety", "对齐": "alignment",
    "幻觉": "hallucination", "可解释": "interpretable", "可解释性": "interpretability",
    "因果": "causal", "时间序列": "time series", "预测": "prediction", "分类": "classification",
    "检测": "detection", "分割": "segmentation", "目标检测": "object detection", "跟踪": "tracking",
    "三维": "3D", "点云": "point cloud", "神经渲染": "neural rendering", "渲染": "rendering",
    "蛋白质": "protein", "分子": "molecule", "药物": "drug", "医疗": "medical", "医学": "medical",
    "金融": "finance", "数学": "mathematics", "定理": "theorem", "证明": "proof", "代码": "code",
    "代码生成": "code generation", "智能体": "agent", "记忆": "memory", "长上下文": "long context",
    "上下文": "context", "基准": "benchmark", "评测": "evaluation", "数据集": "dataset",
    "少样本": "few-shot", "零样本": "zero-shot", "提示": "prompt", "思维链": "chain of thought",
}


def keyword_queries(idea: str) -> List[str]:
    """Derive 2 English-ish search phrases from a raw idea without any LLM (offline fallback)."""
    text = re.sub(r"[^\w一-鿿 ]+", " ", idea.strip())
    english = re.findall(r"[A-Za-z][A-Za-z0-9\-]{2,}", text)
    words = [w for w in english if w.lower() not in _STOPWORDS]
    # Map Chinese terms through the offline lexicon (longest match first).
    mapped: List[str] = []
    for zh in sorted(_ZH_EN, key=len, reverse=True):
        while zh in text:
            mapped.append(_ZH_EN[zh])
            text = text.replace(zh, " ", 1)
    words += [w for w in mapped if w.lower() not in _STOPWORDS]
    if not words:
        return [idea.strip()[:80]]
    words = words[:8]
    return [" ".join(words[:4]), " ".join(words[-4:]) if len(words) > 4 else " ".join(words[:4])]


def _lexical_overlap(idea: str, abstract: str) -> float:
    """Crude 0..1 token overlap used only when the LLM is unavailable."""
    toks = lambda s: {t for t in re.findall(r"[a-z0-9一-鿿]{2,}", s.lower()) if t not in _STOPWORDS}
    a, b = toks(idea), toks(abstract)
    if not a or not b:
        return 0.0
    return len(a & b) / float(len(a))


def collect_candidates(
    idea: str, queries: List[str], sources_status: Dict[str, Any] = None
) -> List[Dict[str, str]]:
    """Search arXiv + Semantic Scholar for the closest existing papers and de-duplicate by title."""
    seen_titles = set()
    candidates: List[Dict[str, str]] = []
    arx_st: Dict[str, Any] = {"ok": False, "count": 0, "error": ""}
    s2_st: Dict[str, Any] = {"ok": False, "count": 0, "error": ""}
    for q in queries:
        for item in (
            search_arxiv_candidates(q, max_results=4, status_out=arx_st)
            + search_semantic_scholar_candidates(q, limit=4, status_out=s2_st)
        ):
            key = item["title"].lower()
            if key not in seen_titles:
                seen_titles.add(key)
                candidates.append(item)
    if sources_status is not None:
        sources_status["arxiv"] = arx_st
        sources_status["semantic_scholar"] = s2_st
    return candidates[:8]


def check_idea_novelty_offline(idea: str, reason: str = "") -> Dict[str, Any]:
    """LLM-free novelty check: real literature retrieval + lexical overlap scoring."""
    queries = keyword_queries(idea)
    sources_status: Dict[str, Any] = {}
    candidates = collect_candidates(idea, queries, sources_status=sources_status)
    all_failed = (
        not candidates
        and not sources_status.get("arxiv", {}).get("ok")
        and not sources_status.get("semantic_scholar", {}).get("ok")
    )
    probe = " ".join(queries)

    scored = sorted(
        candidates,
        key=lambda c: _lexical_overlap(probe, f"{c.get('title', '')} {c.get('abstract', '')}"),
        reverse=True,
    )
    top = scored[:5]
    raw = [_lexical_overlap(probe, f"{c.get('title', '')} {c.get('abstract', '')}") for c in top]
    risk: Any = None if all_failed else (int(round(100 * (sum(raw) / len(raw)) * 1.6)) if raw else 0)
    if risk is not None:
        risk = max(0, min(100, risk))
        level = "高" if risk >= 60 else ("中" if risk >= 30 else "低")
    else:
        level = "无法评估"

    closest = []
    for c in top:
        ov = _lexical_overlap(probe, f"{c.get('title', '')} {c.get('abstract', '')}")
        closest.append(
            {
                "paper_id": c["paper_id"],
                "title": c["title"],
                "url": c.get("url", ""),
                "their_approach": (c.get("abstract", "") or "")[:160] or "（无摘要）",
                "overlap_with_idea": f"关键词重合度约 {ov * 100:.0f}%",
                "key_difference": "需人工确认（当前未启用 LLM 深度比对）",
                "connected_papers_url": c.get("connected_papers_url", "https://www.connectedpapers.com/"),
            }
        )

    if all_failed:
        verdict = (
            "上游文献检索服务（arXiv 与 Semantic Scholar）均暂时不可用，无法判断撞车风险。"
            "请检查网络连接或代理配置后重试，切勿将此结果视为“低风险”。"
        )
    elif closest:
        verdict = (
            f"仅基于关键词重合的粗略评估：撞车风险{level}（{risk}/100）。"
            "未调用大模型，逐篇语义差异请查看下方链接或配置 LLM 后重试。"
        )
    else:
        verdict = (
            "未检索到高度相似的已有论文（也可能因为点子描述过于宽泛或非英文）。"
            "当前为离线降级模式，未调用大模型；建议补充具体英文关键词后重试。"
        )

    return {
        "idea": idea.strip(),
        "queries": queries,
        "overlap_risk_score": risk,
        "upstream_unavailable": all_failed,
        "sources_status": sources_status,
        "verdict": verdict,
        "closest_papers": closest,
        "differentiation_advice": (
            ["上游检索均失败，请检查代理或网络后重试。"]
            if all_failed
            else [
                "当前为离线降级模式，仅完成文献检索与关键词重合度打分。",
                "在设置页配置可用的 LLM API Key 后重新查重，可获得逐篇语义差异与差异化建议。",
            ]
        ),
        "degraded": True,
        "degraded_reason": reason or "LLM 不可用",
        "external_tools": [
            {"name": "arXiv Xplorer（大白话语义查重）", "url": "https://www.arxivxplorer.com/"},
            {"name": "Connected Papers（引文关系星图）", "url": "https://www.connectedpapers.com/"},
            {"name": "Elicit（研究假设自动对比表）", "url": "https://elicit.com/"},
        ],
    }


def check_idea_novelty(
    idea: str,
    llm_client: LLMClient,
    model: str = "gpt-4o-mini",
    preloaded_candidates: List[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Run end-to-end idea novelty check and return structured comparison + external tool links."""
    q_resp = llm_client.complete_json(
        prompt=QUERY_GEN_PROMPT.replace("{idea}", idea.strip()),
        model=model,
        temperature=0.1,
        max_tokens=400,
    )
    queries = [str(q).strip() for q in (q_resp.get("queries") or []) if str(q).strip()][:2]
    if not queries:
        queries = [idea.strip()[:80]]

    sources_status: Dict[str, Any] = {}
    if preloaded_candidates is not None:
        candidates = list(preloaded_candidates)
        sources_status = {"preloaded": {"ok": True, "count": len(candidates), "error": ""}}
    else:
        candidates = collect_candidates(idea, queries, sources_status=sources_status)
        if (
            not candidates
            and not sources_status.get("arxiv", {}).get("ok")
            and not sources_status.get("semantic_scholar", {}).get("ok")
        ):
            return {
                "idea": idea.strip(),
                "queries": queries,
                "overlap_risk_score": None,
                "upstream_unavailable": True,
                "sources_status": sources_status,
                "verdict": "上游文献检索服务（arXiv 与 Semantic Scholar）均暂时不可用，无法评估撞车风险，请检查网络或代理后重试。",
                "closest_papers": [],
                "differentiation_advice": ["请检查代理或网络连通性后重试，或点击下方外部工具手动核查。"],
                "external_tools": [
                    {"name": "arXiv Xplorer（大白话语义查重）", "url": "https://www.arxivxplorer.com/"},
                    {"name": "Connected Papers（引文关系星图）", "url": "https://www.connectedpapers.com/"},
                    {"name": "Elicit（研究假设自动对比表）", "url": "https://elicit.com/"},
                ],
            }

    cand_blocks = "\n".join(
        f"- paper_id: {c['paper_id']} ({c.get('year', '')})\n"
        f"  Title: {c['title']}\n"
        f"  URL: {c.get('url', '')}\n"
        f"  Abstract: {c.get('abstract', '')}\n"
        for c in candidates
    ) or "(未检索到高度相似的已有论文)"

    report = llm_client.complete_json(
        prompt=COMPARE_PROMPT.replace("{idea}", idea.strip()).replace("{candidates_block}", cand_blocks),
        model=model,
        temperature=0.2,
        max_tokens=2000,
    )

    cp_map = {c["paper_id"]: c.get("connected_papers_url", "https://www.connectedpapers.com/") for c in candidates}
    for row in report.get("closest_papers") or []:
        pid = str(row.get("paper_id", ""))
        row["connected_papers_url"] = cp_map.get(pid, "https://www.connectedpapers.com/")

    return {
        "idea": idea.strip(),
        "queries": queries,
        "overlap_risk_score": int(max(0, min(100, int(report.get("overlap_risk_score", 0))))),
        "upstream_unavailable": False,
        "sources_status": sources_status,
        "verdict": str(report.get("verdict", "")),
        "closest_papers": report.get("closest_papers") or [],
        "differentiation_advice": report.get("differentiation_advice") or [],
        "external_tools": [
            {"name": "arXiv Xplorer（大白话语义查重）", "url": "https://www.arxivxplorer.com/"},
            {"name": "Connected Papers（引文关系星图）", "url": "https://www.connectedpapers.com/"},
            {"name": "Elicit（研究假设自动对比表）", "url": "https://elicit.com/"},
        ],
    }
