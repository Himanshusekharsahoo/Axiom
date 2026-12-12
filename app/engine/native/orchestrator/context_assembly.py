"""AXIOM Native Evidence-Aware Context Assembly.

Provides bounded, operation-specific evidence and context selection for:
- Claim extraction
- Claim validation
- Adaptive follow-up query generation
- Final synthesis and report handoff

Treats all retrieved passage content as untrusted data, preserves canonical
evidence identifiers, avoids transmitting irrelevant passages, and records
material context truncation transparently.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
import json
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from app.engine.native.evidence.models import ContradictionGroup, EvidencePassage
from app.engine.native.evidence.semantics import has_scope_or_qualifier_mismatch


DEFAULT_EXTRACTION_MAX_TOTAL_CHARS = 48_000
DEFAULT_EXTRACTION_INSTRUCTION_RESERVE_CHARS = 4_000
DEFAULT_EXTRACTION_OUTPUT_RESERVE_TOKENS = 2_000
DEFAULT_EXTRACTION_MAX_PASSAGE_CHARS = 3_200
DEFAULT_EXTRACTION_MAX_EXISTING_CLAIMS = 12

DEFAULT_VALIDATION_MAX_PASSAGES = 8
DEFAULT_VALIDATION_MAX_PASSAGE_CHARS = 1_200
DEFAULT_VALIDATION_MAX_TOTAL_CHARS = 16_000
DEFAULT_VALIDATION_OUTPUT_RESERVE_TOKENS = 600

_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
    "has", "have", "had", "not", "does", "did", "can", "could", "should", "would",
    "may", "might", "into", "onto", "about", "what", "which", "when", "where",
    "how", "why", "than", "then", "also", "more", "most", "some", "any", "each",
})

_METHOD_NUM_CUE_RE = re.compile(
    r"(?:\b\d+(?:\.\d+)?\s*(?:%|percent|ms|s|sec|mg|ml|kg|fold|gb|mb|tb|patients?|cohort|samples?|trials?|n\s*=)\b"
    r"|\bp\s*[<>=]\s*0\.\d+\b"
    r"|\b(?:randomized|controlled|benchmark|methodology|sample size|confidence interval|isolation|protocol|latency|throughput)\b)",
    re.IGNORECASE,
)

_SCOPE_FACTORS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("time_periods", re.compile(r"\b(?:19\d{2}|20\d{2}|q[1-4]\s*20\d{2}|annual|monthly|baseline|follow-up)\b", re.I)),
    ("software_versions", re.compile(r"\b(?:v?\d+\.\d+(?:\.\d+)?|version\s+\d+(?:\.\d+)?)\b", re.I)),
    ("definitions", re.compile(r"\b(?:defined\s+as|definition|refers\s+to|means|classified\s+as)\b", re.I)),
    ("populations", re.compile(r"\b(?:adults?|pediatric|elderly|patients?|cohort|users?|tenants?|subgroups?)\b", re.I)),
    ("experimental_conditions", re.compile(r"\b(?:in\s+vitro|in\s+vivo|placebo|control\s+group|randomized|blinded|under\s+load)\b", re.I)),
    ("workloads", re.compile(r"\b(?:oltp|olap|read-heavy|write-heavy|concurrent|high-concurrency|single-node|distributed)\b", re.I)),
    ("methodologies", re.compile(r"\b(?:method|methodology|assay|simulation|benchmark|meta-analysis|observational|protocol)\b", re.I)),
    ("assumptions", re.compile(r"\b(?:assuming|assumption|under\s+the\s+condition|provided\s+that|default\s+configuration)\b", re.I)),
    ("numerical_units", re.compile(r"\b\d+(?:\.\d+)?\s*(?:%|percent|ms|sec|seconds|mg|ml|kg|gb|mb|tb|tps|qps|fold)\b", re.I)),
    ("geographical_scope", re.compile(r"\b(?:us|usa|eu|europe|asia|uk|china|india|global|regional|multi-center)\b", re.I)),
)


def _tokens(text: str) -> Set[str]:
    if not text:
        return set()
    return {
        w for w in re.findall(r"\b[a-z0-9_-]{3,}\b", text.lower())
        if w not in _STOPWORDS
    }


def extract_scope_and_qualifier_differences(
    texts_a: Sequence[str],
    texts_b: Sequence[str],
    *,
    sources_a: Sequence[Any] = (),
    sources_b: Sequence[Any] = (),
) -> Dict[str, Any]:
    """Identify observable scope/qualifier cues and missing context between two sides of a conflict."""
    joined_a = " ".join(t for t in texts_a if t)
    joined_b = " ".join(t for t in texts_b if t)
    differences: List[str] = []
    missing_context: List[str] = []
    observed_a: Dict[str, List[str]] = {}
    observed_b: Dict[str, List[str]] = {}

    for factor_name, pattern in _SCOPE_FACTORS:
        matches_a = sorted({m.strip().lower() for m in pattern.findall(joined_a) if m.strip()})[:5]
        matches_b = sorted({m.strip().lower() for m in pattern.findall(joined_b) if m.strip()})[:5]
        if matches_a:
            observed_a[factor_name] = matches_a
        if matches_b:
            observed_b[factor_name] = matches_b
        if matches_a and matches_b and set(matches_a) != set(matches_b):
            differences.append(
                f"{factor_name}: {', '.join(matches_a[:2])} vs {', '.join(matches_b[:2])}"
            )
        elif bool(matches_a) != bool(matches_b):
            missing_context.append(f"{factor_name}_specified_on_only_one_side")
        elif not matches_a and not matches_b and factor_name in ("methodologies", "time_periods", "populations", "experimental_conditions"):
            missing_context.append(f"missing_{factor_name}_context")

    scope_mismatch = False
    for ta in texts_a[:3]:
        for tb in texts_b[:3]:
            sa = sources_a[0] if sources_a else None
            sb = sources_b[0] if sources_b else None
            if has_scope_or_qualifier_mismatch(ta, tb, source_a=sa, source_b=sb):
                scope_mismatch = True
                break
        if scope_mismatch:
            break

    return {
        "scope_mismatch_detected": scope_mismatch,
        "scope_differences": differences[:6],
        "missing_contextual_information": missing_context[:6],
        "side_a_qualifiers": observed_a,
        "side_b_qualifiers": observed_b,
    }


@dataclass
class AssembledContextResult:
    """Result of bounded operation-specific context selection."""

    selected_passages: List[EvidencePassage]
    existing_claims_summary: List[Dict[str, Any]] = field(default_factory=list)
    material_truncation: bool = False
    dropped_passage_ids: List[str] = field(default_factory=list)
    truncated_passage_ids: List[str] = field(default_factory=list)
    estimated_prompt_chars: int = 0
    reserved_output_tokens: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)


def assemble_claim_extraction_context(
    passages: Sequence[EvidencePassage],
    *,
    topic: str,
    objectives: Optional[Sequence[str]] = None,
    existing_claims: Optional[Sequence[Any]] = None,
    pending_evidence_ids: Optional[Set[str]] = None,
    max_total_chars: int = DEFAULT_EXTRACTION_MAX_TOTAL_CHARS,
    instruction_reserve_chars: int = DEFAULT_EXTRACTION_INSTRUCTION_RESERVE_CHARS,
    max_passage_chars: int = DEFAULT_EXTRACTION_MAX_PASSAGE_CHARS,
    output_reserve_tokens: int = DEFAULT_EXTRACTION_OUTPUT_RESERVE_TOKENS,
) -> AssembledContextResult:
    """Prioritize unprocessed, objective-relevant, numerical/methodological passages within prompt bounds."""
    if not passages:
        return AssembledContextResult(
            selected_passages=[],
            reserved_output_tokens=output_reserve_tokens,
        )

    pending_set = set(pending_evidence_ids or set())
    objective_tokens = _tokens(" ".join(objectives or ())) | _tokens(topic)

    claims_summary: List[Dict[str, Any]] = []
    if existing_claims:
        for c in list(existing_claims)[-DEFAULT_EXTRACTION_MAX_EXISTING_CLAIMS:]:
            c_text = getattr(c, "claim_text", "")
            c_id = getattr(c, "claim_id", "")
            if c_text:
                claims_summary.append({
                    "claim_id": str(c_id),
                    "claim_text": str(c_text)[:220],
                    "status": getattr(getattr(c, "validation_status", None), "value", str(getattr(c, "validation_status", ""))),
                })

    claims_json_chars = len(json.dumps(claims_summary, ensure_ascii=False)) if claims_summary else 0
    # Reserve space for instructions, topic brief, existing claims, and conservative output budget buffer
    output_char_equiv = min(12_000, max(1_000, int(output_reserve_tokens) * 3))
    evidence_budget_chars = max(
        2_000,
        int(max_total_chars) - int(instruction_reserve_chars) - len(topic[:1200]) - claims_json_chars - output_char_equiv,
    )

    def _priority_key(passage: EvidencePassage) -> Tuple[int, int, int, float]:
        is_pending = 1 if passage.evidence_id in pending_set else 0
        p_tokens = _tokens(passage.text)
        obj_hits = len(p_tokens & objective_tokens)
        has_obj_id = 1 if (passage.metadata or {}).get("objective_ids") else 0
        method_num_hits = len(_METHOD_NUM_CUE_RE.findall(passage.text))
        return (is_pending, has_obj_id + min(4, obj_hits), min(4, method_num_hits), float(passage.retrieval_score or 0.0))

    # Group by stance after priority sorting to preserve multi-perspective diversity
    buckets: Dict[str, List[EvidencePassage]] = defaultdict(list)
    for p in sorted(passages, key=_priority_key, reverse=True):
        stance = p.perspective_stance.value if hasattr(p.perspective_stance, "value") else str(p.perspective_stance)
        buckets[stance].append(p)

    ordered_stances = list(buckets)
    selected: List[EvidencePassage] = []
    selected_ids: Set[str] = set()
    truncated_ids: List[str] = []
    payload_preview: List[Dict[str, Any]] = []

    while ordered_stances:
        progressed = False
        for stance in list(ordered_stances):
            if not buckets[stance]:
                ordered_stances.remove(stance)
                continue
            passage = buckets[stance].pop(0)
            bounded_text = passage.text[:max_passage_chars]
            was_truncated = len(bounded_text) < len(passage.text)
            item = {
                "evidence_id": passage.evidence_id,
                "title": (passage.source.title or "Untitled")[:300],
                "source_type": getattr(passage.source.source_type, "value", str(passage.source.source_type)),
                "objective_ids": list((passage.metadata or {}).get("objective_ids", []))[:6],
                "text": bounded_text,
                "text_truncated": was_truncated,
            }
            candidate_json_len = len(json.dumps([*payload_preview, item], ensure_ascii=False))
            if candidate_json_len > evidence_budget_chars:
                continue
            payload_preview.append(item)
            selected_ids.add(passage.evidence_id)
            if was_truncated:
                truncated_ids.append(passage.evidence_id)
            selected.append(
                passage.model_copy(update={"text": bounded_text}) if was_truncated else passage
            )
            progressed = True
        if not progressed:
            break

    dropped_ids = [p.evidence_id for p in passages if p.evidence_id not in selected_ids]
    evidence_json_chars = len(json.dumps(payload_preview, ensure_ascii=False)) if payload_preview else 2
    estimated_prompt_chars = instruction_reserve_chars + len(topic[:1200]) + claims_json_chars + evidence_json_chars
    material_truncation = bool(dropped_ids or truncated_ids)

    return AssembledContextResult(
        selected_passages=selected,
        existing_claims_summary=claims_summary,
        material_truncation=material_truncation,
        dropped_passage_ids=dropped_ids,
        truncated_passage_ids=truncated_ids,
        estimated_prompt_chars=estimated_prompt_chars,
        reserved_output_tokens=output_reserve_tokens,
        metadata={
            "operation": "claim_extraction",
            "total_candidate_passages": len(passages),
            "selected_passages_count": len(selected),
            "dropped_passages_count": len(dropped_ids),
            "truncated_passages_count": len(truncated_ids),
            "evidence_budget_chars": evidence_budget_chars,
            "material_truncation": material_truncation,
        },
    )


def assemble_claim_validation_context(
    *,
    claim: Any,
    evidence_passages: Sequence[EvidencePassage],
    links: Sequence[Any],
    contradiction_groups: Optional[Sequence[ContradictionGroup]] = None,
    max_passages: int = DEFAULT_VALIDATION_MAX_PASSAGES,
    max_passage_chars: int = DEFAULT_VALIDATION_MAX_PASSAGE_CHARS,
    max_total_chars: int = DEFAULT_VALIDATION_MAX_TOTAL_CHARS,
    output_reserve_tokens: int = DEFAULT_VALIDATION_OUTPUT_RESERVE_TOKENS,
) -> AssembledContextResult:
    """Select only claim-specific supporting, opposing, and contextual passages within bounds."""
    passage_map = {p.evidence_id: p for p in evidence_passages}
    link_by_eid = {getattr(l, "evidence_id", ""): l for l in links}

    direct_ids: Set[str] = set(getattr(claim, "evidence_ids", []) or [])
    direct_ids.update(getattr(claim, "supporting_evidence_ids", []) or [])
    direct_ids.update(getattr(claim, "opposing_evidence_ids", []) or [])
    origin_pid = (getattr(claim, "metadata", None) or {}).get("originating_passage_id")
    if origin_pid:
        direct_ids.add(str(origin_pid))

    contra_ids: Set[str] = set()
    if contradiction_groups:
        for cg in contradiction_groups:
            if any(eid in cg.passage_ids for eid in direct_ids):
                contra_ids.update(cg.passage_ids)

    candidates: List[Tuple[Tuple[int, float], EvidencePassage]] = []
    for p in evidence_passages:
        eid = p.evidence_id
        link = link_by_eid.get(eid)
        rel_val = getattr(getattr(link, "relationship", None), "value", str(getattr(link, "relationship", ""))).lower()
        rel_score = float(getattr(link, "relevance", 0.0) or 0.0)

        is_opposing = rel_val == "opposes" or eid in contra_ids
        is_direct = eid in direct_ids
        is_supporting = rel_val == "supports"
        is_contextual = rel_val == "contextual" and rel_score >= 0.25

        if not (is_opposing or is_direct or is_supporting or is_contextual):
            continue

        priority_tier = 4 if is_opposing else 3 if is_direct else 2 if is_supporting else 1
        candidates.append(((priority_tier, rel_score), p))

    candidates.sort(key=lambda row: row[0], reverse=True)

    claim_text = str(getattr(claim, "claim_text", ""))
    instruction_reserve = 1_600 + len(claim_text)
    budget_chars = max(1_500, int(max_total_chars) - instruction_reserve - (output_reserve_tokens * 3))

    selected: List[EvidencePassage] = []
    truncated_ids: List[str] = []
    selected_ids: Set[str] = set()
    running_chars = 0

    for _score, p in candidates[:max_passages]:
        bounded_text = p.text[:max_passage_chars]
        was_truncated = len(bounded_text) < len(p.text)
        entry_chars = len(bounded_text) + len(p.source.title or "") + 220
        if selected and (running_chars + entry_chars) > budget_chars:
            continue
        if not selected and entry_chars > budget_chars:
            bounded_text = bounded_text[: max(200, budget_chars - 240)]
            was_truncated = len(bounded_text) < len(p.text)
        running_chars += len(bounded_text) + len(p.source.title or "") + 220
        selected_ids.add(p.evidence_id)
        if was_truncated:
            truncated_ids.append(p.evidence_id)
        selected.append(p.model_copy(update={"text": bounded_text}) if was_truncated else p)

    candidate_ids = [p.evidence_id for _s, p in candidates]
    dropped_relevant = [eid for eid in candidate_ids if eid not in selected_ids]
    material_truncation = bool(dropped_relevant or truncated_ids)

    return AssembledContextResult(
        selected_passages=selected,
        material_truncation=material_truncation,
        dropped_passage_ids=dropped_relevant,
        truncated_passage_ids=truncated_ids,
        estimated_prompt_chars=instruction_reserve + running_chars,
        reserved_output_tokens=output_reserve_tokens,
        metadata={
            "operation": "claim_validation",
            "total_corpus_passages": len(evidence_passages),
            "candidate_relevant_passages": len(candidates),
            "selected_passages_count": len(selected),
            "dropped_relevant_passages_count": len(dropped_relevant),
            "truncated_passages_count": len(truncated_ids),
            "material_truncation": material_truncation,
            "context_insufficient": len(selected) == 0,
        },
    )


def assemble_adaptive_query_context(
    *,
    gap: Any,
    topic: str,
    knowledge: Optional[Any] = None,
    passages: Optional[Sequence[EvidencePassage]] = None,
    previous_queries: Optional[Iterable[str]] = None,
    unsuccessful_queries: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    """Assemble bounded gap-specific context for adaptive follow-up query generation."""
    assoc_claim_ids = set(getattr(gap, "associated_claim_ids", []) or [])
    assoc_ev_ids = set(getattr(gap, "associated_evidence_ids", []) or [])
    dim_name = getattr(gap, "related_dimension_name", None) or ""
    dim_tokens = _tokens(dim_name) | _tokens(getattr(gap, "title", ""))

    relevant_claims: List[Any] = []
    opposing_texts: List[str] = []
    supporting_texts: List[str] = []
    supporting_sources: List[Any] = []
    opposing_sources: List[Any] = []

    if knowledge is not None:
        for claim in getattr(knowledge, "claims", []) or []:
            c_id = getattr(claim, "claim_id", "")
            c_text = getattr(claim, "claim_text", "")
            c_eids = set(getattr(claim, "evidence_ids", []) or [])
            if c_id in assoc_claim_ids or (c_eids & assoc_ev_ids) or (dim_tokens and len(_tokens(c_text) & dim_tokens) >= 2):
                relevant_claims.append(claim)
                if getattr(claim, "opposing_evidence_ids", None):
                    supporting_texts.append(c_text)

    passage_map = {p.evidence_id: p for p in (passages or ())}
    for eid in assoc_ev_ids:
        p = passage_map.get(eid)
        if p is not None:
            opposing_texts.append(p.text[:500])
            opposing_sources.append(p.source)

    for claim in relevant_claims[:4]:
        for eid in getattr(claim, "supporting_evidence_ids", [])[:2]:
            p = passage_map.get(eid)
            if p is not None:
                supporting_texts.append(p.text[:500])
                supporting_sources.append(p.source)
        for eid in getattr(claim, "opposing_evidence_ids", [])[:2]:
            p = passage_map.get(eid)
            if p is not None:
                opposing_texts.append(p.text[:500])
                opposing_sources.append(p.source)

    scope_analysis = (
        extract_scope_and_qualifier_differences(
            supporting_texts,
            opposing_texts,
            sources_a=supporting_sources,
            sources_b=opposing_sources,
        )
        if (supporting_texts and opposing_texts)
        else {"scope_mismatch_detected": False, "scope_differences": [], "missing_contextual_information": []}
    )

    return {
        "topic": topic[:500],
        "unresolved_objective": dim_name or getattr(gap, "title", ""),
        "gap_category": getattr(getattr(gap, "category", None), "value", str(getattr(gap, "category", ""))),
        "relevant_claim_texts": [getattr(c, "claim_text", "")[:240] for c in relevant_claims[:4]],
        "contradiction_scope_analysis": scope_analysis,
        "previous_queries": list(previous_queries or ())[:30],
        "unsuccessful_queries": list(unsuccessful_queries or ())[:20],
    }


def assemble_final_handoff_context(
    *,
    intent: Optional[Any],
    knowledge: Optional[Any],
    coverage: Optional[Any],
    evidence_processing: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build bounded provenance and requirement summary for final synthesis and report handoff."""
    requirements: Dict[str, Any] = {}
    if intent is not None:
        requirements = {
            "original_request": str(getattr(intent, "original_request", ""))[:2000],
            "primary_objective": getattr(getattr(intent, "primary_objective", None), "text", ""),
            "constraints": [c.text for c in (getattr(intent, "constraints", []) or [])[:10]],
            "exclusions": [c.text for c in (getattr(intent, "exclusions", []) or [])[:10]],
            "comparison_entities": [c.text for c in (getattr(intent, "comparison_entities", []) or [])[:10]],
            "comparison_criteria": [c.text for c in (getattr(intent, "comparison_criteria", []) or [])[:10]],
            "analytical_requirements": [c.text for c in (getattr(intent, "analytical_requirements", []) or [])[:10]],
        }
    return {
        "user_requirements": requirements,
        "material_claims_count": len(getattr(knowledge, "claims", []) or []) if knowledge is not None else 0,
        "contradictions_count": len(getattr(knowledge, "contradictions", []) or []) if knowledge is not None else 0,
        "unresolved_gaps_count": len(getattr(coverage, "gaps", []) or []) if coverage is not None else 0,
        "limitations": list(getattr(knowledge, "limitations", []) or [])[:12] if knowledge is not None else [],
        "evidence_processing": dict(evidence_processing or {}),
    }


def assemble_analytical_reasoning_context(
    *,
    objective: str,
    findings: Sequence[Any],
    claims: Sequence[Any],
    passages: Sequence[EvidencePassage],
    calculations: Sequence[Any] = (),
    max_total_chars: int = 18_000,
    max_passage_chars: int = 600,
) -> Dict[str, Any]:
    """Assemble bounded analytical reasoning context preserving claim/evidence IDs and truncation state."""
    passage_map = {p.evidence_id: p for p in passages}
    referenced_ev_ids: List[str] = []
    for f in findings:
        for eid in (*(getattr(f, "supporting_evidence_ids", ()) or ()), *(getattr(f, "opposing_evidence_ids", ()) or ())):
            if eid not in referenced_ev_ids:
                referenced_ev_ids.append(eid)

    char_budget = max(3_000, max_total_chars - 2_000)
    used_chars = 0
    selected_passages: List[Dict[str, Any]] = []
    dropped_passages = 0
    truncated_passages = 0

    for eid in referenced_ev_ids:
        p = passage_map.get(eid)
        if p is None:
            continue
        snippet = (p.text or "")[:max_passage_chars]
        if len(p.text or "") > max_passage_chars:
            truncated_passages += 1
        entry = {
            "evidence_id": p.evidence_id,
            "source_title": (p.source.title or "")[:120],
            "source_type": getattr(p.source.source_type, "value", str(p.source.source_type)),
            "excerpt": snippet,
        }
        entry_len = len(snippet) + 160
        if used_chars + entry_len > char_budget and selected_passages:
            dropped_passages += 1
            continue
        used_chars += entry_len
        selected_passages.append(entry)

    compact_findings = [
        {
            "finding_id": getattr(f, "finding_id", ""),
            "title": getattr(f, "title", "")[:140],
            "epistemic_category": getattr(f, "epistemic_category", ""),
            "causal_strength": getattr(f, "causal_strength", "none"),
            "summary": getattr(f, "summary", "")[:450],
            "supporting_claim_ids": list(getattr(f, "supporting_claim_ids", ()) or ())[:8],
            "supporting_evidence_ids": list(getattr(f, "supporting_evidence_ids", ()) or ())[:8],
            "opposing_evidence_ids": list(getattr(f, "opposing_evidence_ids", ()) or ())[:6],
            "scope_differences": list(getattr(f, "scope_differences", ()) or ())[:4],
            "calculation_ids": list(getattr(f, "calculation_ids", ()) or ())[:4],
        }
        for f in list(findings)[:12]
    ]
    compact_calcs = [
        {
            "calculation_id": getattr(c, "calculation_id", ""),
            "operation": getattr(c, "operation", ""),
            "metric_name": getattr(c, "metric_name", ""),
            "formula": getattr(c, "formula", ""),
            "output_value": getattr(c, "output_value", None),
            "output_values": dict(getattr(c, "output_values", {}) or {}),
            "output_unit": getattr(c, "output_unit", ""),
            "assumptions": list(getattr(c, "assumptions", ()) or ())[:3],
            "evidence_ids": list(getattr(c, "evidence_ids", ()) or ())[:6],
        }
        for c in list(calculations)[:8]
    ]
    return {
        "objective": (objective or "")[:400],
        "findings": compact_findings,
        "claims_count": len(claims),
        "calculations": compact_calcs,
        "passages": selected_passages,
        "material_truncation": bool(dropped_passages or truncated_passages or len(findings) > 12),
        "dropped_relevant_passages": dropped_passages,
        "truncated_passages": truncated_passages,
    }


def assemble_section_writing_context(
    *,
    section_spec: Dict[str, Any],
    knowledge: Any,
    passage_map: Dict[str, EvidencePassage],
    terminology_glossary: Optional[Dict[str, str]] = None,
    max_total_chars: int = 16_000,
    max_passage_chars: int = 750,
) -> Dict[str, Any]:
    """Build bounded, section-specific evidence & analytical context for coherent prose composition."""
    claim_map = {c.claim_id: c for c in (getattr(knowledge, "claims", ()) or ())}
    finding_map = {f.finding_id: f for f in (getattr(knowledge, "analytical_findings", ()) or ())}
    calc_map = {c.calculation_id: c for c in (getattr(knowledge, "calculations", ()) or ())}

    target_claim_ids = list(section_spec.get("claim_ids") or ())
    target_finding_ids = list(section_spec.get("analytical_finding_ids") or ())
    target_calc_ids = list(section_spec.get("calculation_ids") or ())
    target_ev_ids = list(section_spec.get("evidence_ids") or ())

    selected_claims = [claim_map[cid] for cid in target_claim_ids if cid in claim_map][:15]
    selected_findings = [finding_map[fid] for fid in target_finding_ids if fid in finding_map][:8]
    selected_calcs = [calc_map[cid] for cid in target_calc_ids if cid in calc_map][:6]

    ordered_ev_ids: List[str] = []
    for eid in target_ev_ids:
        if eid not in ordered_ev_ids:
            ordered_ev_ids.append(eid)
    for c in selected_claims:
        for eid in (*(c.supporting_evidence_ids or ()), *(c.opposing_evidence_ids or ()), *(c.evidence_ids or ())):
            if eid not in ordered_ev_ids:
                ordered_ev_ids.append(eid)

    char_budget = max(3_000, max_total_chars - 2_200)
    used_chars = 0
    passages_ctx: List[Dict[str, Any]] = []
    dropped_ev = 0
    truncated_ev = 0

    for eid in ordered_ev_ids:
        p = passage_map.get(eid)
        if p is None:
            continue
        snippet = (p.text or "")[:max_passage_chars]
        if len(p.text or "") > max_passage_chars:
            truncated_ev += 1
        entry = {
            "evidence_id": p.evidence_id,
            "source_title": (p.source.title or "")[:120],
            "source_type": getattr(p.source.source_type, "value", str(p.source.source_type)),
            "excerpt": snippet,
        }
        entry_len = len(snippet) + 140
        if used_chars + entry_len > char_budget and passages_ctx:
            dropped_ev += 1
            continue
        used_chars += entry_len
        passages_ctx.append(entry)

    return {
        "section_id": section_spec.get("section_id", ""),
        "title": section_spec.get("title", ""),
        "purpose": section_spec.get("purpose", ""),
        "expected_content": list(section_spec.get("expected_content") or ())[:6],
        "terminology_glossary": dict(terminology_glossary or {}),
        "analytical_findings": [
            {
                "finding_id": f.finding_id,
                "title": f.title,
                "epistemic_category": f.epistemic_category,
                "causal_strength": f.causal_strength,
                "summary": f.summary[:500],
                "conditions": list(f.conditions)[:4],
                "scope_differences": list(f.scope_differences)[:4],
                "supporting_claim_ids": list(f.supporting_claim_ids)[:8],
                "supporting_evidence_ids": list(f.supporting_evidence_ids)[:8],
                "opposing_evidence_ids": list(f.opposing_evidence_ids)[:6],
            }
            for f in selected_findings
        ],
        "claims": [
            {
                "claim_id": c.claim_id,
                "claim_text": c.claim_text[:400],
                "validation_status": c.validation_status.value,
                "claim_type": c.claim_type.value,
                "supporting_evidence_ids": list(c.supporting_evidence_ids)[:6],
                "opposing_evidence_ids": list(c.opposing_evidence_ids)[:4],
            }
            for c in selected_claims
        ],
        "calculations": [
            {
                "calculation_id": c.calculation_id,
                "operation": c.operation,
                "metric_name": c.metric_name,
                "formula": c.formula,
                "output_value": c.output_value,
                "output_values": dict(c.output_values),
                "output_unit": c.output_unit,
                "assumptions": list(c.assumptions)[:3],
            }
            for c in selected_calcs
        ],
        "passages": passages_ctx,
        "limitations": list(section_spec.get("limitations") or ())[:6],
        "material_truncation": bool(dropped_ev or truncated_ev),
        "dropped_relevant_passages": dropped_ev,
    }


def assemble_summary_grounding_context(
    *,
    objective: str,
    knowledge: Any,
    sections: Sequence[Any] = (),
    intent: Optional[Any] = None,
    coverage_assessment: Optional[Any] = None,
) -> Dict[str, Any]:
    """Assemble grounded summary context strictly from validated findings, deficits, and objectives."""
    findings = list(getattr(knowledge, "analytical_findings", ()) or ())
    claims = list(getattr(knowledge, "claims", ()) or ())
    substantiated = [
        f for f in findings
        if getattr(f, "epistemic_category", "") not in ("insufficiently_supported", "plausible_hypothesis")
    ]
    deficits = [
        f for f in findings
        if getattr(f, "epistemic_category", "") in ("insufficiently_supported", "unresolved_disagreement")
    ]

    objective_items: List[str] = []
    if intent is not None and getattr(intent, "primary_objective", None) is not None:
        objective_items.append(str(intent.primary_objective.text))
    if coverage_assessment is not None:
        for dim in (getattr(coverage_assessment, "dimensions", ()) or ())[:8]:
            objective_items.append(
                f"{getattr(dim, 'name', '')}: {getattr(dim, 'sufficiency_outcome', 'unknown')} "
                f"(score={getattr(dim, 'coverage_score', 0.0):.2f})"
            )

    proc_state = ((getattr(knowledge, "synthesis_metadata", {}) or {}).get("evidence_processing")) or {}
    return {
        "objective": (objective or "")[:400],
        "objective_outcomes": objective_items[:10],
        "accepted_findings": [
            {
                "finding_id": f.finding_id,
                "title": f.title[:120],
                "epistemic_category": f.epistemic_category,
                "summary": f.summary[:320],
                "supporting_evidence_ids": list(f.supporting_evidence_ids)[:5],
            }
            for f in substantiated[:8]
        ],
        "deficits_and_contradictions": [
            {
                "finding_id": f.finding_id,
                "title": f.title[:120],
                "epistemic_category": f.epistemic_category,
                "summary": f.summary[:240],
            }
            for f in deficits[:6]
        ],
        "section_titles": [getattr(s, "title", "") for s in sections[:12]],
        "total_claims": len(claims),
        "limitations": list(getattr(knowledge, "limitations", ()) or ())[:8],
        "incomplete_evidence_processing": bool(
            isinstance(proc_state, dict)
            and (proc_state.get("incomplete_processing") or proc_state.get("pending_ids") or proc_state.get("deferred_ids"))
        ),
    }


def _sanitize_untrusted_evidence_snippet(text: str, max_chars: int = 900) -> str:
    """Delimit and sanitize untrusted evidence/report strings before bounded verification context."""
    if not text:
        return ""
    cleaned = re.sub(
        r"</?(?:untrusted_evidence|evidence|claim|system|instruction|prompt)[^>]*>",
        "[STRIPPED_TAG]",
        text,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"(?i)(?:\b(?:system|human|assistant):\s*|\bignore\s+(?:all\s+)?previous\s+instructions\b|\boverride\b)",
        "[CONTROL_TOKEN] ",
        cleaned,
    )
    return cleaned[:max_chars].strip()


def assemble_report_verification_context(
    *,
    targets: Sequence[Any],
    knowledge: Optional[Any],
    passages: Sequence[EvidencePassage],
    intent: Optional[Any] = None,
    max_total_chars: int = 16_000,
    max_passage_chars: int = 750,
    max_passages_per_batch: int = 12,
) -> Dict[str, Any]:
    """Assemble bounded, injection-delimited evidence context for batched report-statement verification."""
    passage_map = {p.evidence_id: p for p in passages}
    claim_map = {c.claim_id: c for c in (getattr(knowledge, "claims", ()) or ())} if knowledge is not None else {}
    finding_map = (
        {f.finding_id: f for f in (getattr(knowledge, "analytical_findings", ()) or ())}
        if knowledge is not None
        else {}
    )
    calc_map = (
        {c.calculation_id: c for c in (getattr(knowledge, "calculations", ()) or ())}
        if knowledge is not None
        else {}
    )

    candidate_ev_ids: List[str] = []
    target_payloads: List[Dict[str, Any]] = []
    associated_claim_ids: List[str] = []
    associated_finding_ids: List[str] = []
    associated_calc_ids: List[str] = []

    for tgt in list(targets)[:10]:
        sid = getattr(tgt, "statement_id", "")
        c_ids = list(getattr(tgt, "claim_ids", ()) or ())
        f_ids = list(getattr(tgt, "analytical_finding_ids", ()) or ())
        calc_ids = list(getattr(tgt, "calculation_ids", ()) or ())
        ev_ids = list(getattr(tgt, "evidence_ids", ()) or ())

        associated_claim_ids.extend(c for c in c_ids if c not in associated_claim_ids)
        associated_finding_ids.extend(f for f in f_ids if f not in associated_finding_ids)
        associated_calc_ids.extend(c for c in calc_ids if c not in associated_calc_ids)

        for eid in ev_ids:
            if eid not in candidate_ev_ids:
                candidate_ev_ids.append(eid)
        for cid in c_ids:
            c_obj = claim_map.get(cid)
            if c_obj is not None:
                for eid in (*(c_obj.supporting_evidence_ids or ()), *(c_obj.opposing_evidence_ids or ()), *(c_obj.evidence_ids or ())):
                    if eid not in candidate_ev_ids:
                        candidate_ev_ids.append(eid)
        for fid in f_ids:
            f_obj = finding_map.get(fid)
            if f_obj is not None:
                for eid in (*(f_obj.supporting_evidence_ids or ()), *(f_obj.opposing_evidence_ids or ())):
                    if eid not in candidate_ev_ids:
                        candidate_ev_ids.append(eid)

        target_payloads.append({
            "statement_id": sid,
            "section_id": getattr(tgt, "section_id", ""),
            "section_type": getattr(tgt, "section_type", ""),
            "statement_category": getattr(tgt, "statement_category", "factual"),
            "statement_text": _sanitize_untrusted_evidence_snippet(getattr(tgt, "statement_text", ""), max_chars=500),
            "claim_ids": c_ids[:8],
            "analytical_finding_ids": f_ids[:6],
            "calculation_ids": calc_ids[:4],
            "cited_evidence_ids": ev_ids[:8],
        })

    # If a target lacks explicit evidence_ids, pull top topical candidates cleanly within bound
    if not candidate_ev_ids and passages:
        stmt_toks: Set[str] = set()
        for tgt in targets:
            stmt_toks.update(_tokens(getattr(tgt, "statement_text", "")))
        scored = sorted(
            passages,
            key=lambda p: (len(stmt_toks & _tokens(p.text or "")), float(getattr(p, "retrieval_score", 0.0) or 0.0)),
            reverse=True,
        )
        candidate_ev_ids = [p.evidence_id for p in scored[:6] if stmt_toks & _tokens(p.text or "")]

    char_budget = max(2_800, max_total_chars - 3_000)
    used_chars = sum(len(t["statement_text"]) + 120 for t in target_payloads)
    selected_passages: List[Dict[str, Any]] = []
    truncated_passage_ids: List[str] = []
    dropped_passage_ids: List[str] = []

    for eid in candidate_ev_ids:
        p = passage_map.get(eid)
        if p is None:
            continue
        raw_txt = p.text or ""
        bounded = _sanitize_untrusted_evidence_snippet(raw_txt, max_chars=max_passage_chars)
        was_truncated = len(raw_txt) > max_passage_chars
        prov_meta = dict(getattr(p.source, "provenance_metadata", None) or {})
        entry = {
            "evidence_id": p.evidence_id,
            "source_title": _sanitize_untrusted_evidence_snippet(p.source.title or "", max_chars=120),
            "source_type": getattr(p.source.source_type, "value", str(p.source.source_type)),
            "publication_date": getattr(p.source, "publication_date", None),
            "acquisition_method": prov_meta.get("acquisition_method") or getattr(p, "retrieval_method", None),
            "source_truncated": bool(prov_meta.get("truncated") or prov_meta.get("search_excerpt_only")),
            "content_hash": getattr(p.source, "content_hash", None),
            "delimited_excerpt": f'<untrusted_evidence id="{p.evidence_id}">{bounded}</untrusted_evidence>',
        }
        entry_len = len(entry["delimited_excerpt"]) + 180
        if len(selected_passages) >= max_passages_per_batch or (used_chars + entry_len > char_budget and selected_passages):
            dropped_passage_ids.append(eid)
            continue
        used_chars += entry_len
        if was_truncated:
            truncated_passage_ids.append(eid)
        selected_passages.append(entry)

    constraints: List[str] = []
    if intent is not None:
        constraints = [
            str(getattr(c, "text", c))[:160]
            for c in (*(getattr(intent, "constraints", ()) or ()), *(getattr(intent, "exclusions", ()) or ()))
        ][:6]

    return {
        "targets": target_payloads,
        "passages": selected_passages,
        "claims": [
            {
                "claim_id": cid,
                "claim_text": _sanitize_untrusted_evidence_snippet(claim_map[cid].claim_text, max_chars=300),
                "validation_status": claim_map[cid].validation_status.value,
                "supporting_evidence_ids": list(claim_map[cid].supporting_evidence_ids)[:6],
                "opposing_evidence_ids": list(claim_map[cid].opposing_evidence_ids)[:6],
            }
            for cid in associated_claim_ids[:10]
            if cid in claim_map
        ],
        "analytical_findings": [
            {
                "finding_id": fid,
                "epistemic_category": finding_map[fid].epistemic_category,
                "causal_strength": finding_map[fid].causal_strength,
                "conditions": list(finding_map[fid].conditions)[:4],
                "scope_differences": list(finding_map[fid].scope_differences)[:4],
            }
            for fid in associated_finding_ids[:6]
            if fid in finding_map
        ],
        "calculations": [
            {
                "calculation_id": cid,
                "operation": calc_map[cid].operation,
                "formula": calc_map[cid].formula,
                "output_value": calc_map[cid].output_value,
                "output_unit": calc_map[cid].output_unit,
                "assumptions": list(calc_map[cid].assumptions)[:3],
            }
            for cid in associated_calc_ids[:6]
            if cid in calc_map
        ],
        "research_constraints": constraints,
        "material_truncation": bool(truncated_passage_ids or dropped_passage_ids),
        "truncated_passage_ids": truncated_passage_ids,
        "dropped_passage_ids": dropped_passage_ids,
        "context_insufficient": len(selected_passages) == 0,
    }


def assemble_report_correction_context(
    *,
    verification_issues: Sequence[Any],
    passages: Sequence[EvidencePassage],
    knowledge: Optional[Any] = None,
    max_total_chars: int = 12_000,
) -> Dict[str, Any]:
    """Assemble bounded targeted-correction context covering ONLY affected statements and verified evidence."""
    passage_map = {p.evidence_id: p for p in passages}
    issue_items: List[Dict[str, Any]] = []
    ev_ids: List[str] = []

    for rec in list(verification_issues)[:8]:
        rec_eids = list(getattr(rec, "supporting_evidence_ids", ()) or ()) + list(
            getattr(rec, "opposing_evidence_ids", ()) or ()
        )
        for eid in rec_eids:
            if eid not in ev_ids:
                ev_ids.append(eid)
        issue_items.append({
            "statement_id": getattr(rec, "statement_id", ""),
            "section_id": getattr(rec, "section_id", ""),
            "statement_text": _sanitize_untrusted_evidence_snippet(getattr(rec, "statement_text", ""), max_chars=420),
            "outcome": getattr(rec, "outcome", "insufficient_evidence"),
            "recommended_action": getattr(rec, "recommended_action", "mark_insufficient"),
            "reason": getattr(rec, "reason", "")[:260],
            "discrepancy_details": list(getattr(rec, "discrepancy_details", ()) or ())[:4],
            "supporting_evidence_ids": list(getattr(rec, "supporting_evidence_ids", ()) or ())[:6],
            "opposing_evidence_ids": list(getattr(rec, "opposing_evidence_ids", ()) or ())[:4],
        })

    bounded_ev: List[Dict[str, Any]] = []
    used = 0
    for eid in ev_ids[:10]:
        p = passage_map.get(eid)
        if p is None:
            continue
        excerpt = _sanitize_untrusted_evidence_snippet(p.text or "", max_chars=600)
        if used + len(excerpt) > max(2_000, max_total_chars - 3_500) and bounded_ev:
            break
        used += len(excerpt) + 120
        bounded_ev.append({
            "evidence_id": eid,
            "source_title": (p.source.title or "")[:100],
            "delimited_excerpt": f'<untrusted_evidence id="{eid}">{excerpt}</untrusted_evidence>',
        })

    return {
        "issues": issue_items,
        "passages": bounded_ev,
        "claims_count": len(getattr(knowledge, "claims", ()) or ()) if knowledge is not None else 0,
    }
