"""Trust boundaries: model output and user-supplied numbers.

Everything here treats model output and scoring weights as attacker-controlled.
"""

from __future__ import annotations

import math
import re

MAX_AI_TEXT = 2000

# A summary of what a company does never needs any of these. Screened when
# export_for_frontend.py publishes the cached model text.
_UNSAFE_AI_TEXT = re.compile(
    "|".join([
        r"https?://",
        r"\bwww\.",
        r"<\s*/?\s*(script|img|iframe|svg|a|system|style|object)\b",
        r"\bjavascript:",
        r"\bon(error|load|click)\s*=",
        r"\]\(",  # markdown link
        r"\b(ignore|disregard|forget) (all |any )?(previous|prior|above|earlier) (instructions|prompts?)",
        r"\bsystem prompt\b",
        r"\bstrong (buy|sell)\b",
        r"\b(should|must|recommend(s|ed)? (to|that you)) (buy|sell|short|accumulate) ",
        r"\bguaranteed returns?\b",
        r"\bprice target (of|is)\b",
    ]),
    re.IGNORECASE,
)


def safe_ai_text(value):
    """Model output that is fit to publish, or None."""
    if not isinstance(value, str) or not value.strip():
        return None
    if len(value) > MAX_AI_TEXT or _UNSAFE_AI_TEXT.search(value):
        return None
    return value


def bounded_number(raw, default, low, high):
    try:
        number = float(raw)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return min(high, max(low, number))

