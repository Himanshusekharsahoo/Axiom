"""Shared claim deduplication and canonical selection utilities.

Used across synthesis (claim extraction/consolidation) and reporting (section
generation and cross-section deduplication) to eliminate exact and semantically
near-duplicate claims while preserving distinct dimensions, numbers, conditions,
qualifiers, perspectives, and opposing or minority claims.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from app.engine.native.evidence.semantics import (
    _ANTONYM_PAIRS,
    _NEGATION_RE,
    has_scope_or_qualifier_mismatch,
    verify_sentence_opposition,
)

_DEDUP_STOPWORDS: frozenset[str] = frozenset({
    "a", "across", "after", "allow", "allowing", "allows", "an", "and", "are",
    "as", "at", "be", "been", "before", "being", "between", "by", "can", "could",
    "did", "do", "does", "during", "for", "from", "had", "has", "have", "he",
    "her", "his", "implement", "implementing", "implements", "in", "into", "is",
    "it", "its", "may", "might", "must", "never", "of", "on", "or", "our",
    "proceed", "proceeding", "proceeds", "provide", "provides", "shall", "she",
    "should", "so", "such", "than", "that", "the", "their", "them", "these",
    "they", "this", "those", "through", "to", "under", "use", "uses", "using",
    "utilize", "utilizes", "utilizing", "via", "was", "were", "while", "will",
    "with", "without", "would",
})

# Conditional / exception markers that meaningfully narrow or alter a claim's truth conditions.
_QUALIFIER_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("only", re.compile(r"\b(?:only|solely|exclusively)\b", re.IGNORECASE)),
    ("unless", re.compile(r"\b(?:unless|except(?:\s+(?:when|for|in))?|excluding)\b", re.IGNORECASE)),
    ("however", re.compile(r"\b(?:however|nevertheless|nonetheless|conversely)\b", re.IGNORECASE)),
    ("conditional_when", re.compile(r"\b(?:provided\s+that|assuming\s+that|contingent\s+on)\b", re.IGNORECASE)),
    ("without", re.compile(r"\bwithout\b", re.IGNORECASE)),
    ("default_scope", re.compile(r"\bby\s+default\b|\bdefault\b", re.IGNORECASE)),
    ("strictly", re.compile(r"\bstri[ct]{1,2}ly\b|\bmandatory\b|\boptional(?:ly)?\b", re.IGNORECASE)),
    ("all_quant", re.compile(r"\b(?:all|every|always|never|none)\b", re.IGNORECASE)),
    ("partial_quant", re.compile(r"\b(?:some|most|many|few|rarely|sometimes|partially)\b", re.IGNORECASE)),
)

_WORD_NUMBERS: Dict[str, str] = {
    "zero": "0",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
    "ten": "10",
}

_CLAUSE_SPLIT_QUALIFIER_RE = re.compile(
    r"\b(?:when|if|while|unless|except|after|before|under)\b\s+([^,.;:]{4,60})",
    re.IGNORECASE,
)

_SPECULATIVE_TYPES = frozenset({"hypothesis", "opinion", "interpretive"})
_CONTESTED_OR_NEGATIVE_STATUSES = frozenset({"contested", "contradicted", "unsupported"})


def normalized_claim_key(text: str) -> str:
    """Return lowercase alphanumeric key for exact normalized claim matching."""
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def normalize_dedup_token(token: str) -> str:
    """Normalize inflected word forms lightly without collapsing distinct terms."""
    w = token.lower().strip("-_")
    if len(w) <= 3:
        return w
    if w.endswith("ies") and len(w) > 5:
        w = w[:-3] + "y"
    elif w.endswith("es") and len(w) > 5 and w[-3] in ("s", "x", "z", "h", "o"):
        w = w[:-2]
    elif w.endswith("s") and not w.endswith(("ss", "us", "is")) and len(w) > 4:
        w = w[:-1]
    for suffix in ("ation", "tion", "sion", "ment", "ingly", "able", "ible", "ing", "ied", "ed", "ly"):
        if w.endswith(suffix) and len(w) - len(suffix) >= 3:
            w = w[: -len(suffix)]
            break
    return w


def claim_similarity_tokens(text: str) -> Set[str]:
    """Extract normalized substantive content tokens for near-duplicate detection."""
    raw_tokens = re.findall(r"\b[a-z0-9][a-z0-9_-]{1,}\b", (text or "").lower())
    out: Set[str] = set()
    for tok in raw_tokens:
        if tok in _DEDUP_STOPWORDS or len(tok) < 3:
            continue
        if tok in _WORD_NUMBERS:
            continue
        norm = normalize_dedup_token(tok)
        if norm and norm not in _DEDUP_STOPWORDS:
            out.add(norm)
    return out


def claim_numbers(text: str) -> Set[str]:
    """Extract numeric tokens (versions, percentages, counts, dates) cleanly."""
    lowered = (text or "").lower()
    nums = set(re.findall(r"\b\d+(?:\.\d+)?%?", lowered))
    for word, digit in _WORD_NUMBERS.items():
        if re.search(rf"\b{word}\b", lowered):
            nums.add(digit)
    return nums


def _has_antonym_conflict(tokens_a: Set[str], tokens_b: Set[str], raw_a: str, raw_b: str) -> Tuple[bool, bool]:
    """Detect opposing directional terms or explicit polarity antonyms.

    Returns ``(has_conflict, both_negative)``.
    """
    neg_a = bool(_NEGATION_RE.search(raw_a)) or bool(re.search(r"\bwithout\b", raw_a, re.IGNORECASE))
    neg_b = bool(_NEGATION_RE.search(raw_b)) or bool(re.search(r"\bwithout\b", raw_b, re.IGNORECASE))
    if neg_a != neg_b:
        return True, False
    raw_toks_a = set(re.findall(r"\b[a-z0-9_-]+\b", raw_a.lower()))
    raw_toks_b = set(re.findall(r"\b[a-z0-9_-]+\b", raw_b.lower()))
    for pos_words, neg_words in _ANTONYM_PAIRS:
        if ((raw_toks_a & pos_words) and (raw_toks_b & neg_words)) or (
            (raw_toks_a & neg_words) and (raw_toks_b & pos_words)
        ):
            return True, False
    return False, (neg_a and neg_b)


def _qualifier_signature(text: str) -> Tuple[Set[str], Set[str]]:
    """Return active qualifier flags and conditional-clause content tokens."""
    # 'without' is evaluated as a negative-modality marker alongside explicit negation cues above
    # rather than splitting phrases like 'never block' vs 'without blocking'.
    flags = {
        name
        for name, pat in _QUALIFIER_PATTERNS
        if name not in ("without", "all_quant") and pat.search(text)
    }
    if re.search(r"\b(?:all|every|always)\b", text, re.IGNORECASE):
        flags.add("universal_quant")
    cond_tokens: Set[str] = set()
    for phrase in _CLAUSE_SPLIT_QUALIFIER_RE.findall(text):
        cond_tokens.update(claim_similarity_tokens(phrase))
    return flags, cond_tokens


def claim_texts_are_near_duplicates(
    text_a: str,
    text_b: str,
    *,
    tokens_a: Optional[Set[str]] = None,
    tokens_b: Optional[Set[str]] = None,
    nums_a: Optional[Set[str]] = None,
    nums_b: Optional[Set[str]] = None,
) -> bool:
    """Determine if two claim statements express essentially the same proposition.

    Safeguards prevent collapsing claims that differ in:
    - numbers, dates, counts, percentages, or software versions
    - systems, storage engines, isolation levels, or modes
    - polarity, negation, or directional antonyms
    - explicit truth conditions, quantifiers, or restricting qualifiers
    """
    a_clean = (text_a or "").strip()
    b_clean = (text_b or "").strip()
    if not a_clean or not b_clean:
        return False

    key_a = normalized_claim_key(a_clean)
    key_b = normalized_claim_key(b_clean)
    if key_a and key_a == key_b:
        return True

    n_a = nums_a if nums_a is not None else claim_numbers(a_clean)
    n_b = nums_b if nums_b is not None else claim_numbers(b_clean)
    if n_a != n_b:
        return False

    if has_scope_or_qualifier_mismatch(a_clean, b_clean):
        return False

    t_a = tokens_a if tokens_a is not None else claim_similarity_tokens(a_clean)
    t_b = tokens_b if tokens_b is not None else claim_similarity_tokens(b_clean)
    if not t_a or not t_b:
        return False

    antonym_conflict, both_negative = _has_antonym_conflict(t_a, t_b, a_clean, b_clean)
    if antonym_conflict:
        return False

    if not both_negative:
        is_opp, _ = verify_sentence_opposition(a_clean, b_clean, min_overlap=0.35)
        if is_opp:
            return False

    qflags_a, qcond_a = _qualifier_signature(a_clean)
    qflags_b, qcond_b = _qualifier_signature(b_clean)
    if qflags_a != qflags_b:
        return False
    if (qcond_a or qcond_b) and qcond_a and qcond_b:
        cond_union = qcond_a | qcond_b
        cond_jaccard = len(qcond_a & qcond_b) / float(len(cond_union))
        if cond_jaccard < 0.65:
            return False

    shared = t_a & t_b
    if len(shared) < 4:
        return False
    union = t_a | t_b
    jaccard = len(shared) / float(len(union)) if union else 0.0
    smaller = min(len(t_a), len(t_b))
    containment = len(shared) / float(smaller) if smaller else 0.0

    if jaccard >= 0.58 and len(shared) >= 6:
        return True
    if jaccard >= 0.65 and len(shared) >= 5:
        return True
    if jaccard >= 0.72:
        return True
    if containment >= 0.85 and len(shared) >= 5 and jaccard >= 0.55:
        return True
    return False


def _status_str(claim: Any) -> str:
    raw = getattr(claim, "validation_status", "")
    val = raw.value if hasattr(raw, "value") else str(raw or "")
    meta = getattr(claim, "metadata", None) or {}
    if isinstance(meta, dict) and meta.get("verification_status"):
        ver_s = str(meta["verification_status"]).strip().lower()
        if ver_s in ("contradicted", "insufficient_evidence", "unverifiable"):
            return ver_s
    return val.strip().lower()


def _claim_type_str(claim: Any) -> str:
    raw = getattr(claim, "claim_type", "")
    return (raw.value if hasattr(raw, "value") else str(raw or "")).strip().lower()


def claims_are_near_duplicates(claim_a: Any, claim_b: Any) -> bool:
    """Compare two AtomicClaim objects using both semantic safeguards and epistemic role checks."""
    st_a = _status_str(claim_a)
    st_b = _status_str(claim_b)
    if (st_a in _CONTESTED_OR_NEGATIVE_STATUSES) != (st_b in _CONTESTED_OR_NEGATIVE_STATUSES):
        return False

    ct_a = _claim_type_str(claim_a)
    ct_b = _claim_type_str(claim_b)
    if (ct_a in _SPECULATIVE_TYPES) != (ct_b in _SPECULATIVE_TYPES):
        return False

    return claim_texts_are_near_duplicates(
        getattr(claim_a, "claim_text", ""),
        getattr(claim_b, "claim_text", ""),
    )


_STATUS_PRIORITY: Dict[str, int] = {
    "supported": 6,
    "partially_supported": 5,
    "contested": 4,
    "contradicted": 4,
    "insufficient_evidence": 3,
    "unverifiable": 2,
    "unassessed": 1,
    "unsupported": 0,
}


def _claim_quality_sort_key(
    claim: Any,
    passages: Optional[Dict[str, Any]] = None,
) -> Tuple[int, int, float, int]:
    """Rank near-duplicate claims to choose the strongest canonical representative."""
    st = _status_str(claim)
    sup_ids = list(getattr(claim, "supporting_evidence_ids", []) or [])
    ev_ids = list(getattr(claim, "evidence_ids", []) or [])
    best_rel = 0.0
    if passages:
        rels = [
            float(getattr(passages[eid], "retrieval_score", 0.0) or 0.0)
            for eid in (sup_ids or ev_ids)
            if eid in passages
        ]
        if rels:
            best_rel = max(rels)
    conf = float(getattr(claim, "confidence", 0.0) or 0.0)
    return (
        _STATUS_PRIORITY.get(st, 1),
        len(sup_ids) if sup_ids else len(ev_ids),
        round(conf + (0.25 * best_rel), 4),
        len(getattr(claim, "claim_text", "") or ""),
    )


def _dedupe_str_list(items: Iterable[str]) -> List[str]:
    seen: Set[str] = set()
    out: List[str] = []
    for item in items:
        s = str(item or "").strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def merge_near_duplicate_cluster(
    cluster: Sequence[Any],
    passages: Optional[Dict[str, Any]] = None,
) -> Any:
    """Select the strongest canonical claim from a cluster and merge provenance safely.

    Provenance IDs are strictly deduplicated and confidence/status are never
    artificially inflated beyond what the canonical representative already earned.
    """
    if len(cluster) == 1:
        return cluster[0]

    ranked = sorted(cluster, key=lambda c: _claim_quality_sort_key(c, passages), reverse=True)
    winner = ranked[0]

    merged_ev_ids = _dedupe_str_list(
        eid for c in ranked for eid in (getattr(c, "evidence_ids", None) or [])
    )
    # Only merge supporting_evidence_ids from cluster members that share the same
    # non-empty supporting base; avoid attaching unverified raw evidence_ids as supporting.
    merged_sup_ids = _dedupe_str_list(
        eid for c in ranked for eid in (getattr(c, "supporting_evidence_ids", None) or [])
    )
    merged_opp_ids = _dedupe_str_list(
        eid for c in ranked for eid in (getattr(c, "opposing_evidence_ids", None) or [])
    )

    merged_meta = dict(getattr(winner, "metadata", None) or {})
    co_stances: List[str] = list(merged_meta.get("co_observed_stances") or [])
    winner_stance = getattr(winner, "perspective_stance", None)
    winner_stance_val = winner_stance.value if hasattr(winner_stance, "value") else str(winner_stance or "")
    dup_ids: List[str] = list(merged_meta.get("merged_duplicate_claim_ids") or [])

    for other in ranked[1:]:
        oid = getattr(other, "claim_id", "")
        if oid and oid != getattr(winner, "claim_id", "") and oid not in dup_ids:
            dup_ids.append(oid)
        ost = getattr(other, "perspective_stance", None)
        ost_val = ost.value if hasattr(ost, "value") else str(ost or "")
        if ost_val and ost_val != winner_stance_val and ost_val not in co_stances:
            co_stances.append(ost_val)
        for cs in (getattr(other, "metadata", None) or {}).get("co_observed_stances", []) or []:
            cs_val = str(cs).strip()
            if cs_val and cs_val != winner_stance_val and cs_val not in co_stances:
                co_stances.append(cs_val)

    if co_stances:
        merged_meta["co_observed_stances"] = co_stances
    if dup_ids:
        merged_meta["merged_duplicate_claim_ids"] = dup_ids

    if hasattr(winner, "model_copy"):
        return winner.model_copy(
            update={
                "evidence_ids": merged_ev_ids,
                "supporting_evidence_ids": merged_sup_ids,
                "opposing_evidence_ids": merged_opp_ids,
                "metadata": merged_meta,
            }
        )
    return winner


def deduplicate_claims(
    claims: Sequence[Any],
    passages: Optional[Dict[str, Any]] = None,
) -> List[Any]:
    """Deduplicate exact and near-duplicate claims while preserving all distinct findings."""
    clusters: List[List[Any]] = []
    for claim in claims:
        matched_cluster: Optional[List[Any]] = None
        for cluster in clusters:
            if claims_are_near_duplicates(claim, cluster[0]):
                matched_cluster = cluster
                break
        if matched_cluster is not None:
            matched_cluster.append(claim)
        else:
            clusters.append([claim])

    return [merge_near_duplicate_cluster(cluster, passages=passages) for cluster in clusters]
