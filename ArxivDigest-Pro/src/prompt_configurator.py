"""Prompt-driven configuration updater: translate natural-language preferences into config.yaml."""
import copy
import os
import sys
import shutil
import uuid
from datetime import datetime
from typing import Any, Dict, Optional, Tuple

import yaml

from arxiv_taxonomy import format_categories_for_prompt, normalize_categories
from llm_client import LLMClient

_BUNDLE_DIR = getattr(sys, "_MEIPASS", "")
PROMPT_FILE = os.path.join(
    _BUNDLE_DIR or os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "prompts",
    "config_parser_prompt.txt",
)


def parse_user_prompt_to_config(
    user_prompt: str,
    current_config: Dict[str, Any],
    llm_client: LLMClient,
    model: Optional[str] = None,
) -> Tuple[Dict[str, Any], str]:
    """Use LLM to update categories, interest, extra_requirements, top_k, and threshold."""
    with open(PROMPT_FILE, "r", encoding="utf-8") as f:
        template = f.read()

    pipeline_cfg = current_config.get("pipeline", {})
    prompt = (
        template.replace("{available_categories}", format_categories_for_prompt())
        .replace("{current_categories}", str(current_config.get("categories", [])))
        .replace("{current_interest}", str(current_config.get("interest", "")).strip())
        .replace(
            "{current_extra_requirements}",
            str(current_config.get("extra_requirements", "")).strip(),
        )
        .replace("{current_top_k}", str(pipeline_cfg.get("top_k", 10)))
        .replace(
            "{current_pass_threshold}", str(pipeline_cfg.get("pass_threshold", 3.0))
        )
        .replace("{user_prompt}", user_prompt.strip())
    )

    llm_model = model or current_config.get("llm", {}).get("config_model", "gpt-4o-mini")
    parsed = llm_client.complete_json(
        prompt=prompt,
        model=llm_model,
        system_prompt="You are a precise configuration translator for an arXiv paper crawler. Return strictly valid JSON.",
        temperature=0.1,
        max_tokens=1500,
    )

    updated = copy.deepcopy(current_config)
    raw_cats = parsed.get("categories") or updated.get("categories", ["cs.AI", "cs.LG"])
    updated["categories"] = normalize_categories(raw_cats)

    if parsed.get("interest"):
        updated["interest"] = str(parsed["interest"]).strip()
    if parsed.get("extra_requirements"):
        updated["extra_requirements"] = str(parsed["extra_requirements"]).strip()

    updated.setdefault("pipeline", {})
    if "top_k" in parsed:
        updated["pipeline"]["top_k"] = max(1, min(int(parsed["top_k"]), 30))
    if "pass_threshold" in parsed:
        updated["pipeline"]["pass_threshold"] = round(
            max(0.0, min(float(parsed["pass_threshold"]), 5.0)), 1
        )

    change_summary = str(parsed.get("change_summary", "已根据提示词更新领域与兴趣配置。"))
    return updated, change_summary


def save_config_with_backup(config: Dict[str, Any], config_path: str) -> str:
    """Backup existing config.yaml and write updated YAML cleanly."""
    backup_path = ""
    if os.path.exists(config_path):
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = f"{config_path}.bak.{ts}"
        shutil.copy2(config_path, backup_path)

    tmp = f"{config_path}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        yaml.safe_dump(config, f, allow_unicode=True, sort_keys=False, width=100)
    os.replace(tmp, config_path)
    return backup_path
