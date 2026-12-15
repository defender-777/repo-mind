"""Small, backend-only client for Google's Gemini GenerateContent REST API."""
from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv

logger = logging.getLogger(__name__)

# Load optional local development files without overriding variables injected by
# the process or deployment environment. No real credential belongs in either file.
_BACKEND_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _BACKEND_DIR.parent
load_dotenv(_REPO_ROOT / ".env", override=False)
load_dotenv(_BACKEND_DIR / ".env", override=False)

API_BASE_URL = "https://generativelanguage.googleapis.com"
DEFAULT_MODEL = "gemini-3.5-flash-lite"
DEFAULT_TIMEOUT_SECONDS = 30
MAX_TIMEOUT_SECONDS = 120
DEFAULT_MAX_OUTPUT_TOKENS = 1024
MAX_OUTPUT_TOKENS = 4096
_MODEL_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$")
_SENSITIVE_KEY_NAME = r"(?:api[_-]?key|client[_-]?secret|secret|access[_-]?token|refresh[_-]?token|auth(?:orization)?[_-]?token|password|passwd|private[_-]?key)"
_QUOTED_CREDENTIAL_RE = re.compile(
    rf'''(?i)((?:\b|_){_SENSITIVE_KEY_NAME}\b["']?\s*[:=]\s*)(["'])([^"']{{6,}})\2'''
)
_UNQUOTED_CREDENTIAL_RE = re.compile(
    rf"(?im)((?:\b|_){_SENSITIVE_KEY_NAME}\b[\"']?\s*[:=]\s*)([^\s\"'`,;#]{{6,}})"
)
_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.DOTALL,
)
_TOKEN_RE = re.compile(
    r"(?i)(?:AIza[0-9a-z_-]{20,}|AQ\.[0-9a-z_-]{20,}|sk-[0-9a-z_-]{20,}|"
    r"gh[pousr]_[0-9a-z]{20,}|github_pat_[0-9a-z_]{20,}|xox[baprs]-[0-9a-z-]{10,})"
)


def configured_model() -> str:
    """Return the selected model name, never including a credential."""
    return os.getenv("GEMINI_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL


def is_configured() -> bool:
    """Return whether a non-empty backend Gemini key is available."""
    return bool(os.getenv("GEMINI_API_KEY", "").strip())


def _timeout_seconds() -> float:
    raw = os.getenv("GEMINI_API_TIMEOUT_SECONDS", str(DEFAULT_TIMEOUT_SECONDS))
    try:
        seconds = int(raw)
    except (TypeError, ValueError):
        seconds = DEFAULT_TIMEOUT_SECONDS
    return float(max(5, min(seconds, MAX_TIMEOUT_SECONDS)))


def _output_token_limit(value: int) -> int:
    try:
        requested = int(value)
    except (TypeError, ValueError):
        requested = DEFAULT_MAX_OUTPUT_TOKENS
    return max(128, min(requested, MAX_OUTPUT_TOKENS))


def redact_sensitive_content(text: str) -> str:
    """Best-effort redaction of common credentials before sending source to Gemini."""
    text = _PRIVATE_KEY_RE.sub("[REDACTED PRIVATE KEY]", text)
    text = _QUOTED_CREDENTIAL_RE.sub(r"\1\2[REDACTED]\2", text)
    text = _UNQUOTED_CREDENTIAL_RE.sub(r"\1[REDACTED]", text)
    return _TOKEN_RE.sub("[REDACTED TOKEN]", text)


def generate_text(
    prompt: str,
    *,
    system_instruction: str | None = None,
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
) -> str | None:
    """Generate text with Gemini, returning ``None`` on missing config or failure.

    Credentials are read at call time from ``GEMINI_API_KEY`` and are sent only
    in the ``x-goog-api-key`` request header. The key is never put in a URL,
    logged, or returned to callers.
    """
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        logger.info("Gemini is not configured; natural-language explanation is unavailable.")
        return None
    if not isinstance(prompt, str) or not prompt.strip():
        return None

    model = configured_model()
    if not _MODEL_RE.fullmatch(model):
        logger.warning("Gemini request skipped because GEMINI_MODEL is invalid.")
        return None

    url = f"{API_BASE_URL}/v1beta/models/{model}:generateContent"
    headers = {
        "x-goog-api-key": api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    payload: dict[str, Any] = {
        "contents": [{"parts": [{"text": redact_sensitive_content(prompt)}]}],
        "generationConfig": {"maxOutputTokens": _output_token_limit(max_output_tokens)},
    }
    if system_instruction and system_instruction.strip():
        payload["systemInstruction"] = {
            "parts": [{"text": redact_sensitive_content(system_instruction.strip())}]
        }

    try:
        with httpx.Client(timeout=_timeout_seconds()) as client:
            response = client.post(url, headers=headers, json=payload)
        response.raise_for_status()
        result = response.json()
    except httpx.HTTPStatusError as exc:
        logger.warning("Gemini request failed with HTTP status %s.", exc.response.status_code)
        return None
    except (httpx.RequestError, ValueError, TypeError):
        logger.warning("Gemini request failed due to a network or response-format error.")
        return None
    except Exception:
        # Avoid exception details: client or upstream messages may contain sensitive data.
        logger.warning("Gemini request failed unexpectedly.")
        return None

    if not isinstance(result, dict):
        logger.warning("Gemini response was not a JSON object.")
        return None
    candidates = result.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        logger.info("Gemini returned no text candidates.")
        return None

    text_parts: list[str] = []
    for candidate in candidates:
        content = candidate.get("content") if isinstance(candidate, dict) else None
        parts = content.get("parts") if isinstance(content, dict) else None
        if not isinstance(parts, list):
            continue
        for part in parts:
            text = part.get("text") if isinstance(part, dict) else None
            if isinstance(text, str) and text.strip():
                text_parts.append(text.strip())
    return "\n".join(text_parts).strip() or None
