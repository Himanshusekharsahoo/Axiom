"""Shared deterministic topic-label and long-prompt utilities for AXIOM Native engine.

Separates full user-submitted research topics (up to 100,000 characters) from
short display/template labels (<= 160 characters) and token-bounded LLM prompt
digests, while preserving complete original user objectives in persisted records.
"""

from __future__ import annotations

import re
from typing import List

MAX_RESEARCH_TOPIC_LENGTH = 100_000
MAX_SHORT_TOPIC_LABEL_LENGTH = 160
MAX_PROMPT_TOPIC_LENGTH = 4_000


def _truncate_at_word_boundary(text: str, max_chars: int, ellipsis: str = "...") -> str:
    """Truncate text cleanly at a word boundary without exceeding max_chars."""
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    if max_chars <= len(ellipsis):
        return text[:max_chars]

    cutoff = max_chars - len(ellipsis)
    window = text[:cutoff]
    last_space = window.rfind(" ")
    if last_space >= cutoff // 2:
        window = window[:last_space]
    trimmed = window.rstrip(" ,;:-")
    if not trimmed:
        trimmed = text[:cutoff]
    return f"{trimmed}{ellipsis}"


def summarize_topic_label(
    topic: str,
    max_chars: int = MAX_SHORT_TOPIC_LABEL_LENGTH,
    fallback: str = "Research Inquiry",
) -> str:
    """Derive a clean single-line short label (<= max_chars) from a research topic.

    Preserves topics already within max_chars (with whitespace collapsed) so
    short topics remain exact, and truncates longer or multiline topics cleanly
    at word boundaries.
    """
    if not isinstance(topic, str):
        return fallback
    normalized = re.sub(r"\s+", " ", topic).strip()
    if not normalized:
        return fallback
    return _truncate_at_word_boundary(normalized, max_chars=max_chars)


def derive_bounded_text(text: str, max_chars: int, fallback: str = "") -> str:
    """Safely bound an internal derived text field at word boundaries."""
    if not isinstance(text, str):
        return fallback
    cleaned = re.sub(r"\s+", " ", text).strip()
    if not cleaned:
        return fallback
    return _truncate_at_word_boundary(cleaned, max_chars=max_chars)


def build_prompt_topic_brief(
    topic: str,
    max_chars: int = MAX_PROMPT_TOPIC_LENGTH,
) -> str:
    """Return a token-safe topic representation for online LLM prompts.

    For topics within max_chars, returns the stripped original topic verbatim.
    For multi-paragraph briefs exceeding max_chars, extracts the opening context,
    representative intermediate lines/sections, and closing instructions within
    max_chars with an explicit traceability note referencing the full prompt.
    """
    if not isinstance(topic, str):
        return ""
    cleaned = topic.strip()
    if len(cleaned) <= max_chars:
        return cleaned

    short_label = summarize_topic_label(cleaned, max_chars=MAX_SHORT_TOPIC_LABEL_LENGTH)
    notice = (
        f"\n\n[Condensed from {len(cleaned):,} characters for LLM prompt budget; "
        f"focus label: '{short_label}'. Full objective preserved in job metadata.]"
    )
    budget = max(200, max_chars - len(notice))

    lines: List[str] = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
    if len(lines) <= 1:
        head_budget = int(budget * 0.70)
        tail_budget = max(80, budget - head_budget - 10)
        head = _truncate_at_word_boundary(cleaned, head_budget, ellipsis="")
        tail = cleaned[-tail_budget:].lstrip()
        condensed = f"{head}\n...\n{tail}"
        return f"{condensed[:budget]}{notice}"[:max_chars]

    # Preserve opening lines, evenly sampled middle lines, and closing lines
    head_lines: List[str] = []
    tail_lines: List[str] = []
    head_cap = int(budget * 0.55)
    tail_cap = int(budget * 0.25)

    used_head = 0
    head_idx = 0
    while head_idx < len(lines) and used_head + len(lines[head_idx]) + 1 <= head_cap:
        head_lines.append(lines[head_idx])
        used_head += len(lines[head_idx]) + 1
        head_idx += 1

    if not head_lines:
        head_lines.append(_truncate_at_word_boundary(lines[0], head_cap))
        head_idx = 1

    used_tail = 0
    tail_idx = len(lines) - 1
    while tail_idx >= head_idx and used_tail + len(lines[tail_idx]) + 1 <= tail_cap:
        tail_lines.insert(0, lines[tail_idx])
        used_tail += len(lines[tail_idx]) + 1
        tail_idx -= 1

    mid_budget = max(0, budget - sum(len(x) + 1 for x in head_lines) - sum(len(x) + 1 for x in tail_lines) - 12)
    mid_lines: List[str] = []
    middle_pool = lines[head_idx : tail_idx + 1]
    if middle_pool and mid_budget > 40:
        step = max(1, len(middle_pool) // 6)
        used_mid = 0
        for idx in range(0, len(middle_pool), step):
            candidate = _truncate_at_word_boundary(middle_pool[idx], min(240, mid_budget - used_mid))
            if not candidate or used_mid + len(candidate) + 1 > mid_budget:
                break
            mid_lines.append(candidate)
            used_mid += len(candidate) + 1

    parts = list(head_lines)
    if mid_lines:
        parts.append("...")
        parts.extend(mid_lines)
    if tail_lines:
        parts.append("...")
        parts.extend(tail_lines)

    body = "\n".join(parts)
    if len(body) > budget:
        body = _truncate_at_word_boundary(body, budget)
    return f"{body}{notice}"[:max_chars]
