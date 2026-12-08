"""Modern OpenAI-compatible LLM client with structured JSON parsing and retries."""
import json
import logging
import os
import re
import time
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

_PLACEHOLDER_PATTERNS = (
    "your_api_key",
    "your-api-key",
    "your_key",
    "sk-your",
    "replace_me",
    "change-me",
    "changeme",
    "placeholder",
    "your_email@",
    "recipient_email@",
    "your_16_char_app_password",
    "example.com",
)


def is_placeholder_value(val: Optional[str]) -> bool:
    """Return True if a secret/config value is empty or an untouched .env.template placeholder."""
    text = str(val or "").strip()
    if not text:
        return True
    low = text.lower()
    if low in ("none", "null", "xxx", "xxxx", "todo"):
        return True
    if low.startswith(("your_", "your-", "replace_", "replace-", "changeme")):
        return True
    return any(pat in low for pat in _PLACEHOLDER_PATTERNS)


def extract_json_object(raw_text: str) -> Dict[str, Any]:
    """Robustly extract a JSON object from raw LLM text output."""
    text = raw_text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()

    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        candidate = text[start : end + 1]
        parsed = json.loads(candidate)
        if isinstance(parsed, dict):
            return parsed

    raise ValueError(f"Could not parse JSON object from LLM output: {raw_text[:300]!r}")


class LLMClient:
    """Thin wrapper over OpenAI SDK (>=1.x) supporting any OpenAI-compatible endpoint."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        temperature: float = 0.2,
        max_retries: int = 3,
        request_timeout: int = 90,
    ) -> None:
        from openai import OpenAI

        raw_key = api_key if api_key is not None else os.getenv("OPENAI_API_KEY", "")
        if is_placeholder_value(raw_key):
            raise RuntimeError("OPENAI_API_KEY 未配置（或仍为模板占位值）。")
        self.api_key = str(raw_key).strip()
        raw_base = base_url if base_url is not None else os.getenv("OPENAI_BASE_URL", "")
        self.base_url = str(raw_base).strip() or None
        self.temperature = temperature
        self.max_retries = max_retries
        self.request_timeout = request_timeout
        self._client = OpenAI(
            api_key=self.api_key,
            base_url=self.base_url,
            timeout=self.request_timeout,
        )

    def complete_json(
        self,
        prompt: str,
        model: str,
        system_prompt: str = "You are a rigorous top-tier AI conference reviewer. Always respond with valid JSON.",
        temperature: Optional[float] = None,
        max_tokens: int = 2400,
    ) -> Dict[str, Any]:
        """Call chat completions and return a parsed JSON dict with retry/backoff."""
        temp = self.temperature if temperature is None else temperature
        last_err: Optional[Exception] = None

        for attempt in range(1, self.max_retries + 1):
            try:
                kwargs: Dict[str, Any] = {
                    "model": model,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": prompt},
                    ],
                    "temperature": temp,
                    "max_tokens": max_tokens,
                }
                try:
                    resp = self._client.chat.completions.create(
                        response_format={"type": "json_object"},
                        **kwargs,
                    )
                except Exception as fmt_err:
                    err_low = str(fmt_err).lower()
                    if any(
                        tok in err_low
                        for tok in ("response_format", "json_object", "json mode", "structured output")
                    ):
                        resp = self._client.chat.completions.create(**kwargs)
                    else:
                        raise

                content = resp.choices[0].message.content or ""
                return extract_json_object(content)
            except Exception as err:
                last_err = err
                wait_sec = min(2 ** attempt, 12)
                logger.warning(
                    "LLM call failed (attempt %d/%d, model=%s): %s. Retrying in %ds...",
                    attempt,
                    self.max_retries,
                    model,
                    err,
                    wait_sec,
                )
                time.sleep(wait_sec)

        raise RuntimeError(f"LLM call failed after {self.max_retries} attempts: {last_err}")
