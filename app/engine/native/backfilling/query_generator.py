"""AXIOM Native — Phase E9-D: Targeted Follow-up Query Generator.

Synthesizes precise, gap-specific search queries grounded in original research topics
and structured research gap records, without scope drift or query bloat.
"""

import logging
import re
from typing import Any, List, Optional, Sequence, Set

from app.engine.native.backfilling.models import TargetedQueryRecord
from app.engine.native.coverage.models import GapCategory, ResearchGapRecord
from app.engine.native.orchestrator.context_assembly import assemble_adaptive_query_context

logger = logging.getLogger("axiom.engine.native.backfilling.query_generator")

_CLEAN_QUERY_REGEX = re.compile(r"[^\w\s\-\.,\?]")

_BIOMEDICAL_TOPIC_RE = re.compile(
    r"\b(?:clinical|trial|patient|patients|drug|therapy|vaccine|mrna|glp-1|oncology|immunotherapy|"
    r"medical|pharma|therapeutic|toxicity|adverse|efficacy|disease|renal|dosage|gene therapy|cohort)\b",
    re.IGNORECASE,
)
_PREAMBLE_VERBS_RE = re.compile(
    r"^(?:please\s+)?(?:compare|evaluate|analyze|analyse|assess|investigate|explore|examine|research|study)\s+",
    re.IGNORECASE,
)
_GAP_TITLE_NOISE_RE = re.compile(
    r"^(?:single-source dependency on|weak evidence depth for|uninvestigated dimension:|"
    r"unresolved contradiction in|missing critical perspective:|contradicted assertion in report:|"
    r"ungrounded claim assertion:|claim:)\s*",
    re.IGNORECASE,
)
_SUGGESTION_NOISE_RE = re.compile(
    r"^(?:formulate targeted retrieval queries specifically addressing:|"
    r"retrieve corroborating evidence from independent external domains for|"
    r"seek peer-reviewed, official institutional, or high-authority web documentation for|"
    r"requested evaluation criterion:|execute targeted retrieval query:)\s*",
    re.IGNORECASE,
)


def _truncate_on_word(text: str, max_chars: int) -> str:
    """Truncate text cleanly on whitespace boundary without splitting words."""
    if len(text) <= max_chars:
        return text.strip()
    cutoff = text[:max_chars].rfind(" ")
    if cutoff >= max(8, int(max_chars * 0.5)):
        return text[:cutoff].strip()
    return text[:max_chars].strip()


def _sanitize_query_text(text: str, max_chars: int = 160) -> str:
    """Sanitize and compact query string to concise, search-engine-ready text."""
    if not text:
        return ""
    # Remove prompt-injection markup and control directives
    sanitized = re.sub(r"</?[^>]+>", " ", text)
    sanitized = re.sub(r"(?i)\b(?:system:|human:|assistant:|ignore previous instructions)\b", " ", sanitized)
    # Strip special chars and collapse whitespace
    sanitized = _CLEAN_QUERY_REGEX.sub(" ", sanitized)
    sanitized = " ".join(sanitized.split())
    return _truncate_on_word(sanitized, max_chars)


def _extract_topic_anchor(topic: str, max_chars: int = 50) -> str:
    """Extract compact core subject anchor without repeating verbose instruction preambles."""
    clean = _sanitize_query_text(topic, max_chars=240)
    if not clean:
        return ""
    if len(clean) <= 55:
        return clean
    stripped = _PREAMBLE_VERBS_RE.sub("", clean).strip()
    # Cut off trailing criteria enumeration or constraint boilerplate while preserving entity core
    for sep_pat in (
        r"\s+(?:across|with respect to|in terms of|based exclusively on|highlighting|covering)\b",
        r"\s+for\s+[\w\s\-]{0,40}\b(?:workloads?|systems?|applications?)\b",
    ):
        parts = re.split(sep_pat, stripped, maxsplit=1, flags=re.IGNORECASE)
        if parts and len(parts[0].strip()) >= 12:
            stripped = parts[0].strip()
    stripped = stripped.rstrip(".,;: ")
    return _truncate_on_word(stripped or clean, max_chars)


def _clean_facet_text(text: str, max_chars: int = 60) -> str:
    """Extract concise gap facet text stripping repetitive diagnostic prefixes."""
    clean = _sanitize_query_text(text, max_chars=180)
    clean = _GAP_TITLE_NOISE_RE.sub("", clean).strip()
    clean = _SUGGESTION_NOISE_RE.sub("", clean).strip()
    return _truncate_on_word(clean.strip("'\" ."), max_chars)


class TargetedQueryGenerator:
    """Generates focused follow-up retrieval queries tailored to specific research gap categories."""

    def __init__(self, is_offline: bool = True) -> None:
        self.is_offline = is_offline

    def generate_queries_for_gap(
        self,
        gap: ResearchGapRecord,
        topic: str,
        max_queries: int = 2,
        knowledge: Optional[Any] = None,
        previous_queries: Optional[Set[str]] = None,
        passages: Optional[Sequence[Any]] = None,
        unsuccessful_queries: Optional[Set[str]] = None,
        privacy_safe_topic_only: bool = False,
    ) -> List[TargetedQueryRecord]:
        """Generate targeted retrieval queries specifically addressing an individual research gap.

        Args:
            gap: ResearchGapRecord describing the missing information or weakness.
            topic: Original research topic string for scope grounding.
            max_queries: Maximum number of distinct queries to synthesize for this gap.

        Returns:
            List of validated TargetedQueryRecord instances.
        """
        if privacy_safe_topic_only:
            # Gap summaries and knowledge may depend on private local evidence.
            # For a web-capable execution, construct the outbound query solely
            # from the user-provided topic and controlled public-search terms.
            anchor = _extract_topic_anchor(topic, max_chars=50)
            if not anchor:
                return []
            variants = ("evidence and findings", "independent sources")
            return [
                TargetedQueryRecord(
                    gap_id=gap.gap_id,
                    gap_category=gap.category.value,
                    dimension_id=gap.related_dimension_id,
                    dimension_name=gap.related_dimension_name,
                    perspective_stance=(
                        gap.perspective_stance.value
                        if hasattr(gap.perspective_stance, "value")
                        else gap.perspective_stance
                    ),
                    objective="Topic-derived public-source follow-up",
                    query_text=_sanitize_query_text(f"{anchor} {variant}", max_chars=140),
                )
                for variant in variants[:max(0, max_queries)]
            ]
        ctx = assemble_adaptive_query_context(
            gap=gap,
            topic=topic,
            knowledge=knowledge,
            passages=passages,
            previous_queries=previous_queries,
            unsuccessful_queries=unsuccessful_queries,
        )
        clean_anchor = _extract_topic_anchor(topic, max_chars=50)
        gap_cat = gap.category.value if hasattr(gap.category, "value") else str(gap.category)
        dim_name = gap.related_dimension_name or ""
        clean_dim = _clean_facet_text(dim_name, max_chars=55) if dim_name else ""
        clean_title = _clean_facet_text(gap.title, max_chars=55)
        clean_dir = _clean_facet_text(gap.suggested_direction or "", max_chars=70)
        is_biomed = bool(_BIOMEDICAL_TOPIC_RE.search(f"{topic} {gap.title} {gap.description}"))

        queries: List[TargetedQueryRecord] = []
        raw_query_texts: List[str] = []
        raw_stance = getattr(gap, "perspective_stance", None)
        target_stance: Optional[str] = (
            str(raw_stance).strip().lower() if raw_stance and str(raw_stance).strip() else None
        )
        objective = f"Retrieve evidence addressing gap: {gap.title}"
        related_claims: List[str] = [
            _clean_facet_text(text, max_chars=110)
            for text in (ctx.get("relevant_claim_texts") or [])
            if _clean_facet_text(text, max_chars=110)
        ]

        # 1. Facet-Targeted Formulation by Gap Category
        if gap.category == GapCategory.MISSING_DIMENSION:
            target_obj = clean_dim or clean_title
            raw_query_texts.append(f"{clean_anchor} {target_obj}")
            if clean_dir and clean_dir.lower() != target_obj.lower():
                raw_query_texts.append(f"{clean_anchor} {clean_dir}")
            else:
                raw_query_texts.append(f"{clean_anchor} {target_obj} specification constraints")

        elif gap.category == GapCategory.MISSING_OPPOSING_PERSPECTIVE:
            target_stance = target_stance or "skeptical"
            raw_query_texts.append(f"{clean_anchor} risks drawbacks failure modes criticism")
            raw_query_texts.append(f"{clean_anchor} limitations trade-offs failure scenarios")

        elif gap.category == GapCategory.UNSUPPORTED_MATERIAL_CLAIM:
            raw_query_texts.append(f"{clean_anchor} empirical evidence verification {clean_title}")
            if is_biomed:
                raw_query_texts.append(f"{clean_anchor} clinical trial study data {clean_title}")
            else:
                raw_query_texts.append(f"{clean_anchor} reference documentation benchmark {clean_title}")

        elif gap.category == GapCategory.UNANSWERED_RESEARCH_QUESTION:
            # Extract core planned question without prompt wrapper text
            q_extracted = re.search(r"'([^']{10,160})'", gap.description or "")
            q_source = q_extracted.group(1) if q_extracted else (gap.description or "")
            q_text = _clean_facet_text(q_source, max_chars=95)
            raw_query_texts.append(f"{q_text}" if len(q_text) >= 24 else f"{clean_anchor} {q_text}")
            if clean_dir and clean_dir.lower() != q_text.lower():
                raw_query_texts.append(f"{clean_anchor} {clean_dir}")

        elif gap.category == GapCategory.WEAK_EVIDENCE:
            target_obj = clean_dim or clean_title
            if is_biomed:
                raw_query_texts.append(f"{clean_anchor} {target_obj} systematic review peer-reviewed")
                raw_query_texts.append(f"{clean_anchor} {target_obj} randomized clinical trial official data")
            else:
                raw_query_texts.append(f"{clean_anchor} {target_obj} architecture configuration details")
                raw_query_texts.append(f"{clean_anchor} {target_obj} security mechanisms limitations")

        elif gap.category == GapCategory.MISSING_INDEPENDENT_CORROBORATION:
            target_obj = clean_dim or clean_title
            if is_biomed:
                raw_query_texts.append(f"{clean_anchor} {target_obj} multi-center independent study")
                raw_query_texts.append(f"{clean_anchor} {target_obj} external validation cohort")
            else:
                raw_query_texts.append(f"{target_obj} {clean_anchor} internal behavior internals")
                raw_query_texts.append(f"{target_obj} comparison trade-offs constraints")

        elif gap.category == GapCategory.MISSING_TEMPORAL_CONTEXT:
            raw_query_texts.append(f"{clean_anchor} recent developments and dated evidence")
            raw_query_texts.append(f"{clean_anchor} changes over time and current evidence")

        elif gap.category == GapCategory.MISSING_GEOGRAPHIC_SCOPE:
            raw_query_texts.append(f"{clean_anchor} international global cross-country comparison")
            raw_query_texts.append(f"{clean_anchor} worldwide multi-region outcomes")

        elif gap.category == GapCategory.UNRESOLVED_CONTRADICTION:
            target_obj = clean_dim or clean_title
            scope_info = ctx.get("contradiction_scope_analysis") or {}
            scope_diffs = [
                _clean_facet_text(d, max_chars=60)
                for d in (scope_info.get("scope_differences") or [])
                if _clean_facet_text(d, max_chars=60)
            ]
            missing_ctx = [
                d.replace("missing_", "").replace("_context", "").replace("_", " ")
                for d in (scope_info.get("missing_contextual_information") or [])[:2]
            ]
            if scope_diffs:
                raw_query_texts.append(
                    f"{clean_anchor} {target_obj} primary evidence {' '.join(scope_diffs[:2])}"
                )
            if missing_ctx:
                raw_query_texts.append(
                    f"{clean_anchor} {target_obj} {' '.join(missing_ctx)} methodology verification"
                )
            raw_query_texts.extend(related_claims[:2])
            raw_query_texts.append(f"{clean_anchor} {target_obj} differing evidence conditions methods definitions")

        else:
            raw_query_texts.append(f"{clean_anchor} {clean_title}")
            raw_query_texts.append(f"{clean_anchor} {_clean_facet_text(gap.description, max_chars=60)}")

        if related_claims and gap.category != GapCategory.UNRESOLVED_CONTRADICTION:
            raw_query_texts.extend(related_claims[:1])

        # Deduplicate and validate against both this round and prior/unsuccessful queries,
        # avoiding superficial rewrites that repeat the exact same token set.
        seen_queries: Set[str] = set()
        seen_token_sets: List[Set[str]] = []
        excluded_queries = {
            _normalize_query(query)
            for query in (*(previous_queries or set()), *(unsuccessful_queries or set()))
            if isinstance(query, str) and query.strip()
        }
        excluded_token_sets = [
            set(re.findall(r"\b[a-z0-9_-]{3,}\b", q))
            for q in excluded_queries
            if q
        ]
        for q_str in raw_query_texts:
            clean_q = _sanitize_query_text(q_str, max_chars=140)
            identity = _normalize_query(clean_q)
            q_tokens = set(re.findall(r"\b[a-z0-9_-]{3,}\b", identity))
            is_superficial_rewrite = False
            if q_tokens:
                for prev_toks in [*excluded_token_sets, *seen_token_sets]:
                    union_len = len(q_tokens | prev_toks)
                    if union_len > 0 and (len(q_tokens & prev_toks) / float(union_len)) >= 0.85:
                        is_superficial_rewrite = True
                        break
            if (
                clean_q
                and len(clean_q) >= 10
                and identity not in seen_queries
                and identity not in excluded_queries
                and not is_superficial_rewrite
            ):
                seen_queries.add(identity)
                if q_tokens:
                    seen_token_sets.append(q_tokens)
                queries.append(TargetedQueryRecord(
                    gap_id=gap.gap_id,
                    gap_category=gap_cat,
                    dimension_id=gap.related_dimension_id,
                    dimension_name=gap.related_dimension_name,
                    perspective_stance=target_stance,
                    objective=objective,
                    query_text=clean_q,
                    generation_method="deterministic_heuristic",
                ))
            if len(queries) >= max_queries:
                break

        return queries


def _normalize_query(query: str) -> str:
    """Normalize whitespace, case, and trailing punctuation for query deduplication."""
    return re.sub(r"\s+", " ", query).strip().casefold().rstrip(" ?.!;,")
