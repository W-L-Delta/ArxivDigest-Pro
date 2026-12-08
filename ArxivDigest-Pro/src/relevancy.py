"""
Unified two-stage paper screening & deep review engine (supports both AI Standard & Math modes):
  - Stage 1: Fast batch relevance filtering on Title + Abstract.
  - Stage 2 (AI Standard): Per-paper method decomposition, source-paper attribution,
    hard anti-stitching guardrail (pure stitching -> score <= 2.8 & PASS), 5-point decimal scoring.
  - Stage 2 (Math Edition): Core mathematical idea, proof highlights, fatal-flaw guardrail
    (fatal flaw -> score <= 2.2 & PASS), 5-point decimal scoring.
"""
import logging
import math
import os
import re
import sys
from typing import Any, Callable, Dict, List, Optional, Tuple

from tqdm import tqdm

from download_new_papers import extract_method_excerpt
from llm_client import LLMClient

logger = logging.getLogger(__name__)

_BUNDLE_DIR = getattr(sys, "_MEIPASS", "")
PROMPTS_DIR = os.path.join(
    _BUNDLE_DIR or os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "prompts"
)

SCORE_WEIGHTS = {
    "novelty": 0.40,
    "authenticity_rigor": 0.25,
    "relevance": 0.20,
    "impact_clarity": 0.15,
}

SCORING_RUBRIC = (
    "5 分制小数评分：创新与实质改动 novelty ×0.40 + 真实性与严谨度 authenticity_rigor ×0.25 "
    "+ 兴趣匹配 relevance ×0.20 + 影响力与清晰度 impact_clarity ×0.15；"
    "最终分 = (加权分 + 模型总评) / 2。凡判定为纯模块拼接（所有模块均为已有技术复用/微调）"
    "代码层强制封顶 ≤2.8 并直接 Pass；低于及格线一律 Pass。"
)

MATH_SCORE_WEIGHTS = {
    "core_idea_depth": 0.35,
    "proof_brilliance": 0.35,
    "rigor_credibility": 0.20,
    "relevance": 0.10,
}

MATH_SCORING_RUBRIC = (
    "5 分制小数评分：核心思想深度 core_idea_depth ×0.35 + 证明亮点 proof_brilliance ×0.35 "
    "+ 严谨可信度 rigor_credibility ×0.20 + 兴趣匹配 relevance ×0.10；"
    "最终分 = (加权分 + 模型总评) / 2。存在致命逻辑硬伤（民科/明显错误）强制封顶 ≤2.2 并直接 Pass；"
    "低于及格线一律 Pass。"
)


def _clamp_score(value: Any, low: float = 0.0, high: float = 5.0) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(num):
        # min(high, nan) returns high, so a NaN would otherwise clamp to 5.0 --
        # the best possible score. json.loads() accepts the NaN literal, so a
        # model can actually produce one.
        return 0.0
    return round(max(low, min(high, num)), 1)


_TRUTHY_STRINGS = ("true", "yes", "y", "1")
_FALSEY_STRINGS = ("false", "no", "n", "0")


def _as_bool(value: Any, default: bool = False) -> bool:
    """Coerce a model-supplied flag to bool, honouring the "false" string.

    ``bool("false")`` is True, so a string flag coming back from an LLM would
    silently invert the verdict: a paper the model explicitly marked as *not*
    stitched together would be capped to 2.8 and rejected.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        text = value.strip().lower()
        if text in _TRUTHY_STRINGS:
            return True
        if text in _FALSEY_STRINGS:
            return False
    return default


# Wording an LLM actually uses when it judges a paper to be module stitching.
_STITCHING_TERMS = (
    "纯模块拼接",
    "纯拼接",
    "工程拼接",
    "模块拼装",
    "拼接怪",
    "缝合怪",
)
# Negation directly in front of one of the terms, e.g. "不是工程拼接".
_NEGATED_TERM_RE = re.compile(r"(?:不是|并非|绝非|不属于|而不是|而非|无|非)\s*$")


def _verdict_indicates_stitching(verdict: str) -> bool:
    """True when the verdict asserts stitching, ignoring negated mentions."""
    text = str(verdict or "")
    for term in _STITCHING_TERMS:
        for match in re.finditer(re.escape(term), text):
            prefix = text[max(0, match.start() - 4) : match.start()]
            if _NEGATED_TERM_RE.search(prefix):
                continue
            return True
    return False


_VALID_MODIFICATION_LEVELS = ("verbatim_reuse", "minor_adaptation", "substantive_innovation")
# Unambiguous synonyms an LLM reaches for instead of the three canonical labels.
_MODIFICATION_LEVEL_ALIASES = {
    "verbatim_reuse": "verbatim_reuse",
    "verbatim": "verbatim_reuse",
    "reuse": "verbatim_reuse",
    "direct_reuse": "verbatim_reuse",
    "minor_adaptation": "minor_adaptation",
    "minor": "minor_adaptation",
    "adaptation": "minor_adaptation",
    "minor_tweak": "minor_adaptation",
    "substantive_innovation": "substantive_innovation",
    "substantive": "substantive_innovation",
    "novel": "substantive_innovation",
    "original": "substantive_innovation",
    "original_work": "substantive_innovation",
    "new_primitive": "substantive_innovation",
}


def _normalize_level(raw: Any) -> str:
    """Map a model-supplied modification level onto the canonical three labels.

    Unknown labels still fall back to ``minor_adaptation`` (the historical,
    conservative behaviour) -- only unambiguous synonyms are promoted, so this
    cannot turn an unrecognised label into evidence of innovation.
    """
    text = str(raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    if text in _MODIFICATION_LEVEL_ALIASES:
        return _MODIFICATION_LEVEL_ALIASES[text]
    return text if text in _VALID_MODIFICATION_LEVELS else "minor_adaptation"


def enforce_anti_stitching_and_scoring(
    review: Dict[str, Any], pass_threshold: float = 3.0
) -> Tuple[Dict[str, Any], bool, str]:
    """AI Standard code-level hard guardrail enforcing strict anti-stitching & scoring rubric."""
    modules = review.get("method_modules")
    if not isinstance(modules, list):
        modules = []

    normalized_modules = []
    has_substantive_innovation = False
    for m in modules:
        if not isinstance(m, dict):
            continue
        level = _normalize_level(m.get("modification_level", "verbatim_reuse"))
        if level == "substantive_innovation":
            has_substantive_innovation = True
        normalized_modules.append(
            {
                "module_name": str(m.get("module_name", "未命名模块")).strip(),
                "source_paper": str(m.get("source_paper", "未知/未标注")).strip(),
                "modification_level": level,
                "analysis": str(m.get("analysis", "")).strip(),
            }
        )

    is_pure_stitching = _as_bool(review.get("is_pure_stitching", False))
    is_eng_flag = _as_bool(review.get("is_engineering_stitching", False))
    verdict = str(review.get("substantive_change_verdict", "")).strip()

    # Code-level strict anti-stitching guardrail:
    # 1) All decomposed modules are reuse/minor adaptation without substantive innovation
    # 2) Either is_pure_stitching or is_engineering_stitching is True
    # 3) Verdict explicitly marks pure stitching/PASS while lacking substantive innovation
    if normalized_modules and not has_substantive_innovation:
        is_pure_stitching = True
    if is_eng_flag:
        is_pure_stitching = True
    if not has_substantive_innovation and verdict and _verdict_indicates_stitching(verdict):
        is_pure_stitching = True

    raw_breakdown = review.get("score_breakdown")
    if not isinstance(raw_breakdown, dict):
        # A model occasionally returns prose here; .get() on a str would raise and
        # drop the paper from both the accepted and the rejected lists.
        raw_breakdown = {}
    breakdown = {
        k: _clamp_score(raw_breakdown.get(k, review.get("final_score", 0.0)))
        for k in SCORE_WEIGHTS
    }
    weighted_score = round(sum(breakdown[k] * w for k, w in SCORE_WEIGHTS.items()), 1)

    llm_final = review.get("final_score")
    if llm_final is not None:
        final_score = round((weighted_score + _clamp_score(llm_final)) / 2.0, 1)
    else:
        final_score = weighted_score

    if is_pure_stitching:
        cap = round(min(2.8, max(0.0, pass_threshold - 0.1)), 1)
        final_score = min(final_score, cap)
        breakdown["novelty"] = min(breakdown["novelty"], 2.5)
        if not verdict:
            verdict = "【纯模块拼接/PASS】所有拆解模块均源自已有技术组合或常规微调，未见实质性机理改动。"
        elif "PASS" not in verdict.upper() and "拼接" not in verdict:
            verdict = f"【纯模块拼接/PASS】{verdict}"

    core_points = [
        str(x).strip() for x in (review.get("innovation_core_points") or []) if str(x).strip()
    ][:4]
    is_engineering_stitching = is_eng_flag or is_pure_stitching

    normalized = {
        "title_zh": str(review.get("title_zh", "")).strip(),
        "abstract_zh": str(review.get("abstract_zh", "")).strip(),
        "summary": str(review.get("summary", "")).strip(),
        "method_modules": normalized_modules,
        "innovation_core_points": core_points,
        "is_solid": _as_bool(review.get("is_solid", False)),
        "solidity_note": str(review.get("solidity_note", "")).strip() or "未给出 solid 判定依据。",
        "is_pure_stitching": is_pure_stitching,
        "is_engineering_stitching": is_engineering_stitching,
        "stitching_note": str(review.get("stitching_note", "")).strip()
        or (
            "是：所有模块均为已有技术组合/微调，没有机理级改动。"
            if is_engineering_stitching
            else "否：存在明确的实质机理改动。"
        ),
        "substantive_change_verdict": verdict,
        "scoring_rubric": str(review.get("scoring_rubric", "")).strip() or SCORING_RUBRIC,
        "score_breakdown": breakdown,
        "final_score": final_score,
    }

    if is_pure_stitching:
        return normalized, False, "pure_stitching"
    if final_score < pass_threshold:
        return normalized, False, f"below_threshold ({final_score:.1f} < {pass_threshold:.1f})"
    return normalized, True, ""


def enforce_math_scoring(
    review: Dict[str, Any], pass_threshold: float = 3.0
) -> Tuple[Dict[str, Any], bool, str]:
    """Validate Math Edition review JSON, enforce fatal-flaw guardrail, and apply pass threshold."""
    raw_highlights = review.get("proof_highlights")
    highlights: List[Dict[str, str]] = []
    if isinstance(raw_highlights, list):
        for item in raw_highlights:
            if isinstance(item, dict):
                highlights.append(
                    {
                        "step_or_lemma": str(item.get("step_or_lemma", "证明亮点")).strip(),
                        "insight": str(item.get("insight", "")).strip(),
                    }
                )
            elif isinstance(item, str) and item.strip():
                highlights.append({"step_or_lemma": "证明技巧", "insight": item.strip()})

    has_fatal_flaw = _as_bool(review.get("has_fatal_flaw", False))
    raw_bd = review.get("score_breakdown")
    if not isinstance(raw_bd, dict):
        raw_bd = {}
    breakdown = {
        k: _clamp_score(raw_bd.get(k, review.get("final_score", 0.0)))
        for k in MATH_SCORE_WEIGHTS
    }
    weighted = round(sum(breakdown[k] * w for k, w in MATH_SCORE_WEIGHTS.items()), 1)
    llm_final = review.get("final_score")
    final_score = (
        round((weighted + _clamp_score(llm_final)) / 2.0, 1)
        if llm_final is not None
        else weighted
    )

    if has_fatal_flaw:
        final_score = min(final_score, round(min(2.2, pass_threshold - 0.5), 1))
        breakdown["rigor_credibility"] = min(breakdown["rigor_credibility"], 1.5)

    normalized = {
        "title_zh": str(review.get("title_zh", "")).strip(),
        "abstract_zh": str(review.get("abstract_zh", "")).strip(),
        "core_idea": str(review.get("core_idea", "")).strip(),
        "proof_highlights": highlights,
        "proof_summary": str(review.get("proof_summary", "")).strip(),
        "innovation_core_points": [
            str(x).strip()
            for x in (review.get("innovation_core_points") or [])
            if str(x).strip()
        ][:4],
        "is_solid": _as_bool(review.get("is_solid", False)),
        "solidity_note": str(review.get("solidity_note", "")).strip() or "未给出 solid 判定依据。",
        "is_engineering_stitching": _as_bool(review.get("is_engineering_stitching", False)),
        "stitching_note": str(review.get("stitching_note", "")).strip() or "未给出拼接判定依据。",
        "has_fatal_flaw": has_fatal_flaw,
        "rigor_note": str(review.get("rigor_note", "")).strip(),
        "scoring_rubric": str(review.get("scoring_rubric", "")).strip() or MATH_SCORING_RUBRIC,
        "score_breakdown": breakdown,
        "final_score": final_score,
    }

    if has_fatal_flaw:
        return normalized, False, "fatal_flaw"
    if final_score < pass_threshold:
        return normalized, False, f"below_threshold ({final_score:.1f} < {pass_threshold:.1f})"
    return normalized, True, ""


def stage1_filter_papers(
    papers: List[Dict[str, Any]],
    interest: str,
    llm_client: LLMClient,
    model: str = "gpt-4o-mini",
    batch_size: int = 12,
    max_candidates: int = 25,
) -> List[Dict[str, Any]]:
    """Stage 1: Fast batch relevance filtering to select top candidates for deep review."""
    if not papers:
        return []

    prompt_path = os.path.join(PROMPTS_DIR, "stage1_filter_prompt.txt")
    with open(prompt_path, "r", encoding="utf-8") as f:
        template = f.read()

    paper_by_id = {p["paper_id"]: p for p in papers}
    scored_candidates: List[Dict[str, Any]] = []

    for idx in tqdm(range(0, len(papers), batch_size), desc="Stage 1 相关性粗筛"):
        batch = papers[idx : idx + batch_size]
        blocks = []
        for p in batch:
            blocks.append(
                f"---\n"
                f"paper_id: {p['paper_id']}\n"
                f"Source: {p.get('source', 'arxiv')}\n"
                f"Title: {p['title']}\n"
                f"Subjects: {p.get('subjects', '')}\n"
                f"Abstract: {p['abstract']}\n"
            )
        prompt = template.replace("{interest}", interest.strip()).replace(
            "{papers_block}", "\n".join(blocks)
        )

        try:
            resp = llm_client.complete_json(
                prompt=prompt,
                model=model,
                temperature=0.1,
                max_tokens=max(1200, 140 * len(batch)),
            )
            for item in resp.get("results", []):
                pid = str(item.get("paper_id", "")).strip()
                if pid not in paper_by_id:
                    continue
                s1_score = _clamp_score(item.get("stage1_score", 0.0))
                keep = _as_bool(item.get("keep"), s1_score >= 3.0)
                if keep and s1_score >= 2.8:
                    enriched = dict(paper_by_id[pid])
                    enriched["stage1_score"] = s1_score
                    enriched["stage1_reason"] = str(item.get("brief_reason", "")).strip()
                    scored_candidates.append(enriched)
        except Exception as err:
            logger.warning("Stage 1 batch starting at %d failed: %s", idx, err)

    scored_candidates.sort(key=lambda x: x.get("stage1_score", 0.0), reverse=True)
    return scored_candidates[:max_candidates]


def stage2_deep_review_papers(
    candidates: List[Dict[str, Any]],
    interest: str,
    extra_requirements: str,
    llm_client: LLMClient,
    model: str = "gpt-4o",
    pass_threshold: float = 3.0,
    top_k: int = 10,
    enable_fulltext: bool = True,
    fulltext_max_chars: int = 9000,
    method_extractor: Optional[Callable[[Dict[str, str], int], str]] = None,
    mode: str = "standard",
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Stage 2 deep review supporting both AI Standard (`mode="standard"`) and Math (`mode="math"`).
    Returns: (accepted_top_k_papers, rejected_papers)
    """
    is_math = str(mode or "standard").strip().lower() == "math"
    prompt_file = "math_stage2_review_prompt.txt" if is_math else "stage2_decompose_prompt.txt"
    with open(os.path.join(PROMPTS_DIR, prompt_file), "r", encoding="utf-8") as f:
        template = f.read()

    extractor = method_extractor or extract_method_excerpt
    accepted: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []

    desc = "Stage 2 数学核心思想与证明亮点精审" if is_math else "Stage 2 方法拆解与反拼接深审"
    for paper in tqdm(candidates, desc=desc):
        method_excerpt = ""
        if enable_fulltext and (not is_math or paper.get("source", "arxiv") == "arxiv"):
            method_excerpt = extractor(paper, fulltext_max_chars)
        excerpt_text = (
            method_excerpt
            if method_excerpt
            else (
                "(正文未单独抓取，请严格依据题目、摘要与作者附注提炼，勿编造定理)"
                if is_math
                else "(正文未抓取到，请严格依据标题与摘要分析，勿编造未提及细节)"
            )
        )

        if is_math:
            comments_info = " | ".join(
                x for x in [paper.get("provenance", ""), paper.get("comments", "")] if x
            )
            prompt = (
                template.replace("{source}", paper.get("source", "arxiv").upper())
                .replace("{interest}", interest.strip())
                .replace("{extra_requirements}", extra_requirements.strip())
                .replace("{paper_id}", paper["paper_id"])
                .replace("{title}", paper["title"])
                .replace("{authors}", paper.get("authors", ""))
                .replace("{subjects}", paper.get("subjects", ""))
                .replace("{comments}", comments_info or "无")
                .replace("{abstract}", paper["abstract"])
                .replace("{method_excerpt}", excerpt_text)
            )
        else:
            prompt = (
                template.replace("{interest}", interest.strip())
                .replace("{extra_requirements}", extra_requirements.strip())
                .replace("{paper_id}", paper["paper_id"])
                .replace("{title}", paper["title"])
                .replace("{authors}", paper.get("authors", ""))
                .replace("{subjects}", paper.get("subjects", ""))
                .replace("{abstract}", paper["abstract"])
                .replace("{method_excerpt}", excerpt_text)
            )

        try:
            raw_review = llm_client.complete_json(
                prompt=prompt,
                model=model,
                temperature=0.2,
                max_tokens=3200,
            )
            if is_math:
                normalized, passed, reject_reason = enforce_math_scoring(
                    raw_review, pass_threshold=pass_threshold
                )
            else:
                normalized, passed, reject_reason = enforce_anti_stitching_and_scoring(
                    raw_review, pass_threshold=pass_threshold
                )
            merged = dict(paper)
            merged.update(normalized)
            merged["used_fulltext"] = bool(method_excerpt)
            if passed:
                accepted.append(merged)
            else:
                merged["reject_reason"] = reject_reason
                rejected.append(merged)
        except Exception as err:
            logger.warning("Stage 2 failed for %s: %s", paper["paper_id"], err)

    secondary_key = "proof_brilliance" if is_math else "novelty"
    accepted.sort(
        key=lambda x: (x.get("final_score", 0.0), x.get("score_breakdown", {}).get(secondary_key, 0.0)),
        reverse=True,
    )
    return accepted[:top_k], rejected
