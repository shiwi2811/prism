"""Redact anything that looks like an API key or token before it is written anywhere."""
from __future__ import annotations

import json
import re
from typing import Any

from prism.config import get_settings

REDACTED = "[REDACTED]"

PATTERNS = [
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}"),  # Anthropic keys
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),  # GitHub fine-grained tokens
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),  # GitHub classic / OAuth tokens
    re.compile(r"(?i)\b(bearer|token)\s+[A-Za-z0-9_\-\.=]{16,}"),  # Authorization headers
    re.compile(r"(?i)(x-api-key|authorization)(['\"]?\s*[:=]\s*['\"]?)[^'\"\s,}]{8,}"),
]


def redact_text(text: str, extra_secrets: list[str] | None = None) -> str:
    if not text:
        return text
    secrets = list(extra_secrets or []) + get_settings().secrets()
    for secret in secrets:
        if secret and len(secret) >= 8:
            text = text.replace(secret, REDACTED)
    for pattern in PATTERNS:
        if pattern.groups >= 2:
            text = pattern.sub(lambda m: m.group(1) + m.group(2) + REDACTED, text)
        else:
            text = pattern.sub(REDACTED, text)
    return text


def redact(obj: Any) -> Any:
    """Redact strings anywhere inside a JSON-like structure."""
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, dict):
        return {k: redact(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact(v) for v in obj]
    return obj


def redact_json(obj: Any) -> str:
    return redact_text(json.dumps(obj, default=str))
