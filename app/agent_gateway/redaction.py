from __future__ import annotations

import json
import re
from typing import Any


SECRET_FIELD = re.compile(
    r"^(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|password|secret|authorization|(?:set[_-]?)?cookie|credential)$",
    re.IGNORECASE,
)
SECRET_PATTERNS = tuple(re.compile(pattern) for pattern in (
    r"(?i)\b(?:Bearer|Basic)\s+[^\s\"',;]+",
    r"(?i)\b(?:Set-Cookie|Cookie)\s*:\s*[^\r\n]+",
    r"\b(?:sk-[\w-]{6,}|gh[pousr]_[\w]{16,}|AKIA[A-Z0-9]{16})\b",
    r"\beyJ[\w-]+\.[\w-]+\.[\w-]+\b",
))
PII_PATTERNS = tuple(re.compile(pattern) for pattern in (
    r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b",
    r"(?<!\w)(?:\+\d{1,3}[ .-]?)?\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}(?!\w)",
))
ASSIGNED_SECRET = re.compile(
    r"""(?i)(\b(?:api[_ -]?key|password|secret|(?:access|refresh)[_ -]?token)["']?\s*[:=]\s*["']?)[^\s"',;&{}]+"""
)


def redact_text(value: str, *, mask_pii: bool = True) -> str:
    value = value.replace("\x00", "")
    for pattern in SECRET_PATTERNS:
        value = pattern.sub("[REDACTED]", value)
    value = ASSIGNED_SECRET.sub(r"\1[REDACTED]", value)
    if mask_pii:
        for pattern in PII_PATTERNS:
            value = pattern.sub("[REDACTED]", value)
    return value


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: "[REDACTED]" if SECRET_FIELD.fullmatch(key) else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def redact_tool_call(call: dict) -> dict:
    function = call["function"]
    arguments = function.get("arguments", "{}")
    try:
        safe_arguments = json.dumps(redact(json.loads(arguments)), ensure_ascii=False)
    except (ValueError, TypeError, RecursionError):
        safe_arguments = redact_text(str(arguments))
    return {**call, "function": {**function, "arguments": safe_arguments}}
