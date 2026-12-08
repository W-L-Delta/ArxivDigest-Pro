"""
On-demand single-paper deep review (used by every in-app mode for papers that have not
been through the daily pipeline yet).

The output always contains the fields the user explicitly asked to see in the App and in
the email push:
  * innovation_core_points   -> 创新的核心点在哪
  * is_solid / solidity_note -> 是否 solid（理论/实验是否扎实可信）
  * is_engineering_stitching / stitching_note -> 是不是工程拼接
  * scoring_rubric           -> 评分机制（每个维度怎么打分、权重多少、为什么给这个分）
  * method_modules / proof_highlights -> 模块溯源 / 证明亮点
  * resources                -> PDF、论文/项目主页、开源代码、模型权重

Results are cached in data/analysis_cache.json so the same paper is never re-billed.
"""
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from download_new_papers import extract_method_excerpt
from llm_client import LLMClient
from relevancy import enforce_anti_stitching_and_scoring, enforce_math_scoring
from resource_finder import enrich_paper_resources

logger = logging.getLogger(__name__)

SCORE_WEIGHTS_STANDARD = {
    "novelty": 0.40,
    "authenticity_rigor": 0.25,
    "relevance": 0.20,
    "impact_clarity": 0.15,
}

SCORE_WEIGHTS_MATH = {
    "core_idea_depth": 0.35,
    "proof_brilliance": 0.35,
    "rigor_credibility": 0.20,
    "relevance": 0.10,
}

SCORING_RUBRIC_STANDARD = (
    "5 分制小数评分：创新与实质改动 novelty ×0.40 + 真实性与严谨度 authenticity_rigor ×0.25 "
    "+ 兴趣匹配 relevance ×0.20 + 影响力与清晰度 impact_clarity ×0.15；"
    "最终分 = (加权分 + 模型总评) / 2。凡判定为纯模块拼接（所有模块均为已有技术复用/微调）"
    "代码层强制封顶 ≤2.8 并直接 Pass；< 及格线（默认 3.0）一律 Pass。"
)

SCORING_RUBRIC_MATH = (
    "5 分制小数评分：核心思想深度 core_idea_depth ×0.35 + 证明亮点 proof_brilliance ×0.35 "
    "+ 严谨可信度 rigor_credibility ×0.20 + 兴趣匹配 relevance ×0.10；"
    "最终分 = (加权分 + 模型总评) / 2。存在致命逻辑硬伤（民科/明显错误）强制封顶 ≤2.2 并直接 Pass。"
)

STANDARD_PROMPT = """你是一位极其严格、擅长识破“缝合怪/工程拼接水文”的顶会 Area Chair。
请对下方这篇论文做深度评审，并且**必须**回答用户关心的 4 个问题：创新的核心点在哪、是否 solid、是不是工程拼接、评分机制如何落到这个分数。

【用户研究兴趣】
{interest}

【用户额外评审要求】
{extra_requirements}

【硬性规则】
1. 拆解方法模块并溯源：每个模块标注源自哪篇已有论文/经典技术；只有确认含非平凡原创推导、全新架构原语或核心机理革新时，才可标 `substantive_innovation`。
2. 反拼接一票否决：若所有模块本质上都是已有技术组合或常规微调，必须 `is_pure_stitching=true` 且 `is_engineering_stitching=true`，最终分 < 3.0。
3. 严禁编造论文未给出的数字、定理或结论。
4. `innovation_core_points` 必须是 2~4 条可核验的具体创新点（写清“相对哪篇前作、机制上改了什么”）。
5. `is_solid` 判断理论/实验是否扎实：有无充分消融、基线是否公平、结论是否被数据支撑、是否可复现。
6. `scoring_rubric` 用 2~4 句话说明你如何按权重给出这个分数（每个维度给分理由）。

【待评审论文】
- ID: {paper_id}
- Title: {title}
- Authors: {authors}
- Subjects: {subjects}
- Abstract:
{abstract}

- Method / Introduction Excerpt (if available):
{method_excerpt}

【输出格式】严格输出合法 JSON，不要任何额外文字：
{{
  "title_zh": "中文标题（保留专业术语）",
  "abstract_zh": "忠实原文的中文摘要（100-180字）",
  "summary": "核心总结（2-4句）",
  "method_modules": [
    {{"module_name": "", "source_paper": "", "modification_level": "verbatim_reuse | minor_adaptation | substantive_innovation", "analysis": ""}}
  ],
  "innovation_core_points": ["创新核心点1", "创新核心点2"],
  "is_pure_stitching": false,
  "is_engineering_stitching": false,
  "stitching_note": "是不是工程拼接：明确回答，并给出判断依据（哪些模块是现成的、拼接在哪）",
  "is_solid": true,
  "solidity_note": "是否 solid：明确回答，实验/证明是否扎实、消融是否充分、结论是否可信、复现难度",
  "substantive_change_verdict": "【有实质改动】或【纯模块拼接/PASS】的判定结论",
  "scoring_rubric": "评分机制说明：各维度给分理由与加权过程",
  "score_breakdown": {{"novelty": 3.8, "authenticity_rigor": 4.0, "relevance": 4.2, "impact_clarity": 3.6}},
  "final_score": 3.9
}}
"""

MATH_PROMPT = """你是一位顶尖数学期刊（Annals / Inventiones / JAMS）的资深审稿人。
请对下方这篇数学预印本做深度评审，并且**必须**回答用户关心的 4 个问题：创新的核心点在哪、是否 solid、是不是工程拼接（此处指是否只是把已有定理/技巧机械拼装而无新思想）、评分机制如何落到这个分数。

【用户数学研究兴趣】
{interest}

【用户额外评审要求】
{extra_requirements}

【硬性规则】
1. 提炼核心思想 core_idea 与证明亮点 proof_highlights（2~5 条），严禁编造论文未证明的定理。
2. 若存在致命逻辑硬伤或明显民科结论，必须 `has_fatal_flaw=true` 且最终分 < 3.0。
3. `innovation_core_points` 必须是 2~4 条具体的数学新意（新方法/新构造/新不变量/新反例等）。
4. `is_solid` 判断证明是否严谨、关键步骤是否完整、是否依赖未证明的强假设。
5. `is_engineering_stitching` 判断是否只是把已知引理机械组合而缺乏新的数学思想。
6. `scoring_rubric` 用 2~4 句话说明各维度给分理由与加权过程。

【待评审数学论文】
- Source: {source}
- ID: {paper_id}
- Title: {title}
- Authors: {authors}
- Subjects: {subjects}
- Abstract:
{abstract}

- Introduction / Proof Strategy Excerpt (if available):
{method_excerpt}

【输出格式】严格输出合法 JSON，不要任何额外文字：
{{
  "title_zh": "中文标题（保留标准数学术语）",
  "abstract_zh": "忠实原文的中文摘要（100-180字）",
  "core_idea": "【核心思想】解决的核心问题、主定理/反例结论与核心数学直觉",
  "proof_highlights": [{{"step_or_lemma": "", "insight": ""}}],
  "proof_summary": "【证明思路总结】2-3 句串联证明主线",
  "innovation_core_points": ["数学创新核心点1", "数学创新核心点2"],
  "is_solid": true,
  "solidity_note": "是否 solid：证明是否严谨、关键步骤是否完整、依赖的假设是否合理",
  "is_engineering_stitching": false,
  "stitching_note": "是不是工程拼接：是否只是已知引理/技巧的机械组合",
  "has_fatal_flaw": false,
  "rigor_note": "严谨度与可信度评估（含是否含 Lean 4 形式化、需谨慎核验之处）",
  "scoring_rubric": "评分机制说明：各维度给分理由与加权过程",
  "score_breakdown": {{"core_idea_depth": 4.2, "proof_brilliance": 4.4, "rigor_credibility": 4.0, "relevance": 4.1}},
  "final_score": 4.2
}}
"""


def _clamp(value: Any, low: float = 0.0, high: float = 5.0) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return 0.0
    return round(max(low, min(high, num)), 1)


class AnalysisCache:
    """Thread-safe, mode-isolated JSON cache of on-demand analyses with atomic writes & corrupt backup."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._lock = threading.Lock()
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)

    def _read(self) -> Dict[str, Any]:
        if not os.path.isfile(self.path):
            return {}
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception as err:
            logger.warning("Corrupt analysis cache %s (%s); backing up instead of silently wiping.", self.path, err)
            try:
                if os.path.getsize(self.path) > 0:
                    shutil.copy2(self.path, f"{self.path}.corrupt.{int(time.time())}")
            except OSError:
                pass
            return {}

    @staticmethod
    def _make_key(paper_id: str, mode: str = "standard") -> str:
        norm_mode = str(mode or "standard").strip().lower()
        return f"{norm_mode}:{paper_id}"

    def get(self, paper_id: str, mode: str = "standard") -> Optional[Dict[str, Any]]:
        with self._lock:
            data = self._read()
            key = self._make_key(paper_id, mode)
            if key in data:
                return data[key]
            # Legacy compatibility: only return unprefixed entry if its schema matches the requested mode
            legacy = data.get(paper_id)
            if isinstance(legacy, dict):
                is_math_rec = bool(legacy.get("core_idea") or legacy.get("proof_highlights"))
                if (mode == "math") == is_math_rec:
                    return legacy
            return None

    def put(self, paper_id: str, value: Dict[str, Any], mode: str = "standard") -> None:
        with self._lock:
            data = self._read()
            data[self._make_key(paper_id, mode)] = value
            tmp = f"{self.path}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)


def _normalize_standard(review: Dict[str, Any], pass_threshold: float) -> Dict[str, Any]:
    normalized, passed, reject_reason = enforce_anti_stitching_and_scoring(review, pass_threshold=pass_threshold)
    normalized["passed"] = passed
    if reject_reason:
        normalized["reject_reason"] = reject_reason
    return normalized


def _normalize_math(review: Dict[str, Any], pass_threshold: float) -> Dict[str, Any]:
    normalized, passed, reject_reason = enforce_math_scoring(review, pass_threshold=pass_threshold)
    normalized["passed"] = passed
    if reject_reason:
        normalized["reject_reason"] = reject_reason
    return normalized


def analyze_paper(
    paper: Dict[str, Any],
    mode: str = "standard",
    llm_client: Optional[LLMClient] = None,
    model: str = "gpt-4o-mini",
    interest: str = "",
    extra_requirements: str = "",
    pass_threshold: float = 3.0,
    enable_fulltext: bool = True,
    fulltext_max_chars: int = 9000,
    enrich_resources: bool = True,
    download_pdf: bool = False,
    pdf_dir: str = "./outputs/pdfs",
) -> Dict[str, Any]:
    """Run a full deep review for a single paper and return the merged paper dict."""
    llm_client = llm_client or LLMClient()

    excerpt = ""
    pid_str = str(paper.get("paper_id", "")).strip()
    src_str = str(paper.get("source", "arxiv")).lower()
    if enable_fulltext and src_str in ("arxiv", "huggingface") and not pid_str.lower().startswith("hexagon:"):
        try:
            excerpt = extract_method_excerpt(paper, fulltext_max_chars)
        except Exception as err:
            logger.debug("fulltext extraction failed: %s", err)
    excerpt_text = excerpt or "(正文未抓取到，请严格依据标题与摘要分析，勿编造未提及细节)"

    template = MATH_PROMPT if mode == "math" else STANDARD_PROMPT
    prompt = (
        template.replace("{interest}", interest.strip() or "（未指定，按通用顶会标准评审）")
        .replace("{extra_requirements}", extra_requirements.strip() or "（无额外要求）")
        .replace("{paper_id}", str(paper.get("paper_id", "")))
        .replace("{source}", str(paper.get("source", "arxiv")).upper())
        .replace("{title}", str(paper.get("title", "")))
        .replace("{authors}", str(paper.get("authors", "")))
        .replace("{subjects}", str(paper.get("subjects", "")))
        .replace("{abstract}", str(paper.get("abstract", "")))
        .replace("{method_excerpt}", excerpt_text)
    )

    raw = llm_client.complete_json(
        prompt=prompt,
        model=model,
        temperature=0.2,
        max_tokens=2600,
    )
    normalized = _normalize_math(raw, pass_threshold) if mode == "math" else _normalize_standard(raw, pass_threshold)

    merged = dict(paper)
    merged.update(normalized)
    merged["used_fulltext"] = bool(excerpt)
    merged["reviewed"] = True

    if enrich_resources:
        try:
            merged = enrich_paper_resources(
                merged,
                enable_remote_lookup=True,
                download_pdf=download_pdf,
                pdf_dir=pdf_dir,
            )
        except Exception as err:
            logger.warning("resource enrichment failed for %s: %s", paper.get("paper_id"), err)
            merged.setdefault("resources", {})
    return merged
