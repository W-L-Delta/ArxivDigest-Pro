"""Unified main daily pipeline entrypoint for ArxivDigest-Pro (supports both AI Standard & Math modes)."""
import argparse
import datetime
import json
import logging
import os
import sys
from typing import Any, Dict, List, Set

import pytz
import yaml
from dotenv import load_dotenv

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

from arxiv_taxonomy import normalize_categories
from download_hexagon_papers import get_hexagon_papers
from download_new_papers import get_papers
from live_feed import fetch_hf_page
from llm_client import LLMClient
from notifier import _select_attachments_within_budget, dispatch_notifications
from prompt_configurator import parse_user_prompt_to_config, save_config_with_backup
from relevancy import stage1_filter_papers, stage2_deep_review_papers
from renderer import render_html_digest, render_markdown_digest
from resource_finder import enrich_paper_resources
from social_buzz import build_paper_ecosystem_links

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("arxiv_digest_pro")


def load_pushed_history(history_path: str) -> Set[str]:
    if not os.path.exists(history_path):
        return set()
    try:
        with open(history_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return set(str(x) for x in data)
        if isinstance(data, dict):
            return set(str(x) for x in data.get("pushed_ids", []))
    except Exception as err:
        logger.warning("Failed to read pushed history %s: %s", history_path, err)
    return set()


def save_pushed_history(history_path: str, pushed_ids: Set[str], max_keep: int = 2000) -> None:
    os.makedirs(os.path.dirname(history_path) or ".", exist_ok=True)
    ordered = sorted(pushed_ids)[-max_keep:]
    with open(history_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "updated_at": datetime.datetime.now(pytz.timezone("Asia/Shanghai")).isoformat(),
                "pushed_ids": ordered,
            },
            f,
            ensure_ascii=False,
            indent=2,
        )


def run_pipeline(
    config_path: str = "config.yaml",
    custom_prompt: str = "",
    save_prompt_changes: bool = False,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Execute the full fetch -> Stage 1 -> Stage 2 -> resources -> render -> notify pipeline."""
    load_dotenv()
    with open(config_path, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f) or {}

    llm_cfg = config.get("llm", {})
    llm_client = LLMClient(
        temperature=float(llm_cfg.get("temperature", 0.2)),
        max_retries=int(llm_cfg.get("max_retries", 3)),
        request_timeout=int(llm_cfg.get("request_timeout", 90)),
    )

    if custom_prompt.strip():
        logger.info("Applying natural-language prompt override...")
        config, summary = parse_user_prompt_to_config(
            user_prompt=custom_prompt,
            current_config=config,
            llm_client=llm_client,
        )
        logger.info("Prompt update summary: %s", summary)
        if save_prompt_changes:
            backup = save_config_with_backup(config, config_path)
            logger.info("Saved updated config to %s (backup: %s)", config_path, backup)

    mode = str(config.get("mode", "standard")).strip().lower()
    is_math = mode == "math"
    default_cats = ["math.AG", "math.NT", "math.AP"] if is_math else ["cs.AI", "cs.LG"]
    default_sources = ["arxiv", "hexagon"] if is_math else ["arxiv"]
    categories = normalize_categories(config.get("categories", default_cats))
    sources = [str(s).strip().lower() for s in config.get("sources", default_sources)]
    interest = str(config.get("interest", "")).strip()
    extra_requirements = str(config.get("extra_requirements", "")).strip()

    pipe_cfg = config.get("pipeline", {})
    top_k = int(pipe_cfg.get("top_k", 10))
    pass_threshold = float(pipe_cfg.get("pass_threshold", 3.0))
    stage1_max_candidates = int(pipe_cfg.get("stage1_max_candidates", 25))
    stage1_batch_size = int(pipe_cfg.get("stage1_batch_size", 12))
    enable_fulltext = bool(pipe_cfg.get("enable_fulltext_method_check", True))
    fulltext_max_chars = int(pipe_cfg.get("fulltext_max_chars", 10000 if is_math else 9000))
    backfill_days = int(pipe_cfg.get("backfill_days", 2))
    max_papers = int(pipe_cfg.get("max_papers_per_fetch", 300))

    res_cfg = config.get("resources", {})
    fetch_code_and_weights = bool(res_cfg.get("fetch_code_and_weights", True))
    download_pdfs = bool(res_cfg.get("download_pdfs", True))
    attach_pdfs_to_email = bool(res_cfg.get("attach_pdfs_to_email", True))
    max_attachment_mb = float(res_cfg.get("max_email_attachment_mb", 100.0))

    out_cfg = config.get("output", {})
    cfg_dir = os.path.dirname(os.path.abspath(config_path))
    def _resolve_path(raw: str) -> str:
        return raw if os.path.isabs(raw) else os.path.normpath(os.path.join(cfg_dir, raw))

    output_dir = _resolve_path(out_cfg.get("dir", "./outputs"))
    data_dir = _resolve_path(out_cfg.get("data_dir", "./data"))
    history_file = _resolve_path(out_cfg.get("history_file", "./data/pushed_history.json"))
    save_rejected = bool(out_cfg.get("save_rejected_log", True))
    os.makedirs(output_dir, exist_ok=True)

    tz = pytz.timezone(config.get("schedule", {}).get("timezone", "Asia/Shanghai"))
    date_str = datetime.datetime.now(tz).strftime("%Y-%m-%d")
    pushed_ids = load_pushed_history(history_file)

    arxiv_papers: List[Dict[str, Any]] = []
    hexagon_papers: List[Dict[str, Any]] = []
    hf_papers: List[Dict[str, Any]] = []
    if "arxiv" in sources or not sources:
        arxiv_papers = get_papers(
            categories=categories,
            data_dir=data_dir,
            backfill_days=backfill_days,
            max_papers=max_papers,
            exclude_ids=pushed_ids,
        )
        for p in arxiv_papers:
            p.setdefault("source", "arxiv")
    if "huggingface" in sources and not is_math:
        try:
            raw_hf = fetch_hf_page(page=0, page_size=80, data_dir=data_dir, force_refresh=False)
            hf_papers = [p for p in raw_hf if p.get("paper_id") not in pushed_ids]
        except Exception as err:
            logger.warning("Failed to fetch Hugging Face daily papers in pipeline: %s", err)
    if "hexagon" in sources:
        hexagon_papers = get_hexagon_papers(
            categories=categories,
            data_dir=data_dir,
            max_papers=80,
            exclude_ids=pushed_ids,
        )

    papers: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()
    seen_titles: Set[str] = set()
    for p in hexagon_papers + hf_papers + arxiv_papers:
        pid = str(p.get("paper_id", "")).strip()
        t_key = p.get("title", "").strip().lower()
        if (pid and pid in seen_ids) or (t_key and t_key in seen_titles):
            continue
        if pid:
            seen_ids.add(pid)
        if t_key:
            seen_titles.add(t_key)
        papers.append(p)

    logger.info(
        "Fetched %d unseen papers (mode=%s, arXiv=%d, HF=%d, Hexagon=%d)",
        len(papers),
        mode,
        len(arxiv_papers),
        len(hf_papers),
        len(hexagon_papers),
    )

    candidates = stage1_filter_papers(
        papers=papers,
        interest=interest,
        llm_client=llm_client,
        model=llm_cfg.get("stage1_model", "gpt-4o-mini"),
        batch_size=stage1_batch_size,
        max_candidates=stage1_max_candidates,
    )
    logger.info("Stage 1 kept %d candidates for deep review", len(candidates))

    accepted, rejected = stage2_deep_review_papers(
        candidates=candidates,
        interest=interest,
        extra_requirements=extra_requirements,
        llm_client=llm_client,
        model=llm_cfg.get("stage2_model", "gpt-4o"),
        pass_threshold=pass_threshold,
        top_k=top_k,
        enable_fulltext=enable_fulltext,
        fulltext_max_chars=fulltext_max_chars,
        mode=mode,
    )

    pdf_dir = os.path.join(output_dir, f"pdfs_{date_str}")
    enriched_accepted: List[Dict[str, Any]] = []
    downloaded_pdf_paths: List[str] = []
    for p in accepted:
        p_src = str(p.get("source", "arxiv")).lower()
        enriched = enrich_paper_resources(
            p,
            enable_remote_lookup=fetch_code_and_weights and p_src in ("arxiv", "huggingface"),
            download_pdf=download_pdfs,
            pdf_dir=pdf_dir,
        )
        local_pdf = enriched["resources"].get("local_pdf_path", "")
        if local_pdf:
            downloaded_pdf_paths.append(local_pdf)
        enriched_accepted.append(enriched)
    accepted = enriched_accepted

    selected_email_pdfs = (
        _select_attachments_within_budget(downloaded_pdf_paths, max_attachment_mb)
        if attach_pdfs_to_email
        else []
    )
    selected_set = set(selected_email_pdfs)
    for p in accepted:
        p["resources"]["attached_in_email"] = (
            p["resources"].get("local_pdf_path", "") in selected_set
        )

    rejected_stitching = sum(1 for r in rejected if r.get("is_pure_stitching"))
    rejected_low_score = len(rejected) - rejected_stitching
    stats: Dict[str, Any] = {
        "fetched": len(papers),
        "fetched_arxiv": len(arxiv_papers),
        "fetched_hf": len(hf_papers),
        "fetched_hexagon": len(hexagon_papers),
        "stage1_kept": len(candidates),
        "accepted": len(accepted),
        "rejected_total": len(rejected),
        "rejected_stitching": rejected_stitching,
        "rejected_low_score": rejected_low_score,
    }
    logger.info("Pipeline stats: %s", stats)

    html_body = render_html_digest(
        papers=accepted,
        date_str=date_str,
        stats=stats,
        categories=categories,
        pass_threshold=pass_threshold,
        mode=mode,
    )
    md_body = render_markdown_digest(
        papers=accepted,
        date_str=date_str,
        stats=stats,
        categories=categories,
        pass_threshold=pass_threshold,
        mode=mode,
    )

    html_path = os.path.join(output_dir, f"digest_{date_str}.html")
    md_path = os.path.join(output_dir, f"digest_{date_str}.md")
    latest_html = os.path.join(output_dir, "digest_latest.html")
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html_body)
    with open(latest_html, "w", encoding="utf-8") as f:
        f.write(html_body)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(md_body)

    for p in accepted:
        p["ecosystem_links"] = build_paper_ecosystem_links(p["paper_id"], p.get("source", "arxiv"))
    json_path = os.path.join(output_dir, f"digest_{date_str}.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(
            {"date": date_str, "mode": mode, "categories": categories, "stats": stats, "papers": accepted},
            f,
            ensure_ascii=False,
            indent=2,
        )

    if save_rejected:
        rej_path = os.path.join(output_dir, f"rejected_{date_str}.json")
        with open(rej_path, "w", encoding="utf-8") as f:
            json.dump(rejected, f, ensure_ascii=False, indent=2)

    title_prefix = "MathDigest-Pro 每日数学精选" if is_math else "ArxivDigest-Pro 每日精选"
    subject = f"{title_prefix} Top {len(accepted)} ({date_str})"
    delivery = {"sent": [], "failed": [], "skipped": []}
    if not dry_run:
        delivery = dispatch_notifications(
            subject,
            html_body,
            md_body,
            pdf_attachments=selected_email_pdfs if attach_pdfs_to_email else None,
            max_attachment_mb=max_attachment_mb,
            local_outbox_dir=os.path.join(output_dir, "outbox"),
        )
        for item in delivery["failed"]:
            logger.error("Push failed via %s: %s", item["channel"], item["error"])
        # Do not burn deduplication history when every delivery channel failed
        if accepted and (delivery["sent"] or not delivery["failed"]):
            pushed_ids.update(p["paper_id"] for p in accepted)
            save_pushed_history(history_file, pushed_ids)
    else:
        logger.info("Dry-run mode enabled: skipped sending notifications and history update.")

    return {
        "date": date_str,
        "mode": mode,
        "stats": stats,
        "html_path": html_path,
        "md_path": md_path,
        "pdf_paths": downloaded_pdf_paths,
        "sent_channels": delivery["sent"],
        "delivery": delivery,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="ArxivDigest-Pro: Unified AI & Math daily paper crawler and digest."
    )
    parser.add_argument("--config", default="config.yaml", help="Path to YAML config file")
    parser.add_argument("--prompt", default="", help="Optional natural-language prompt override")
    parser.add_argument("--save-prompt", action="store_true", help="Persist --prompt changes into config.yaml")
    parser.add_argument("--dry-run", action="store_true", help="Generate digests locally without sending notifications")
    args = parser.parse_args()
    run_pipeline(
        config_path=args.config,
        custom_prompt=args.prompt,
        save_prompt_changes=args.save_prompt,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    main()
