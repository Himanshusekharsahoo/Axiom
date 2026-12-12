"""AXIOM Native Analytical Reasoning Engine (Phase 04).

Synthesizes validated AtomicClaims, EvidencePassages, ResearchIntent/ResearchPlan,
ContradictionGroups, and CoverageAssessmentSummary into higher-order structured
AnalyticalFindings, AnalyticalRelationships, Multi-Entity Comparison Matrices,
Contradiction Interpretations, and Conditional Deterministic Calculations.
"""

from __future__ import annotations

from collections import defaultdict
import json
import logging
import math
import re
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple
import uuid

from app.engine.native.evidence.models import ContradictionGroup, EvidencePassage
from app.engine.native.orchestrator.context_assembly import (
    assemble_analytical_reasoning_context,
    extract_scope_and_qualifier_differences,
)
from app.engine.native.planning.models import ResearchIntent, ResearchPlan
from app.engine.native.synthesis.computation import run_conditional_calculations
from app.engine.native.synthesis.models import (
    AnalyticalFinding,
    AnalyticalRelationship,
    AtomicClaim,
    CalculationRecord,
    CausalStrength,
    ClaimType,
    ClaimValidationStatus,
    ComparisonMatrixRow,
    FindingEpistemicCategory,
    SynthesizedKnowledge,
)

logger = logging.getLogger("axiom.engine.native.synthesis.analytical_reasoning")

_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
    "has", "have", "had", "not", "does", "did", "can", "could", "should", "would",
    "may", "might", "into", "onto", "about", "what", "which", "when", "where",
    "how", "why", "than", "then", "also", "more", "most", "some", "any", "each",
    "compare", "comparison", "versus", "analysis", "evaluate", "evaluation",
    "research", "between", "across", "among", "multi", "study", "report",
})

_CAUSAL_CLAIM_CUE_RE = re.compile(
    r"\b(?:causes?|caused|causing|leads?\s+to|results?\s+in|drives?|driven\s+by|"
    r"triggers?|triggered|produces?|reduces?|increases?|improves?|degrades?)\b",
    re.IGNORECASE,
)
_MECHANISTIC_CUE_RE = re.compile(
    r"\b(?:randomized|controlled\s+trial|rct|interventional|ablation|mechanism|"
    r"mechanistic|controlled\s+experiment|causal\s+inference|double-blind)\b",
    re.IGNORECASE,
)
_CORRELATIONAL_CUE_RE = re.compile(
    r"\b(?:correlat(?:es?|ed|ion)|associat(?:es?|ed|ion)|observational|linked\s+to|"
    r"co-occurs?|coincides?|trend|regression|cross-sectional)\b",
    re.IGNORECASE,
)

_COMPARATIVE_SPLITTER_RE = re.compile(r"\s*(?:,|\band\b|\bvs\.?\b|\bversus\b|/)\s*", re.IGNORECASE)


def _norm_tokens(text: str) -> Set[str]:
    if not text:
        return set()
    return {
        tok
        for tok in re.findall(r"\b[a-z0-9_-]{3,}\b", text.lower())
        if tok not in _STOPWORDS
    }


def _dedup_list(items: Iterable[str]) -> List[str]:
    return list(dict.fromkeys(x for x in items if x))


def determine_analytical_strategy(
    *,
    objective: str,
    intent: Optional[ResearchIntent] = None,
    claims: Sequence[AtomicClaim] = (),
    contradictions: Sequence[ContradictionGroup] = (),
) -> Dict[str, Any]:
    """Select adaptive analytical emphasis driven by intent, requirements, and evidence structure."""
    req_texts = [objective or ""]
    has_entities = False
    has_criteria = False
    if intent is not None:
        req_texts.append(intent.original_request or "")
        if intent.primary_objective is not None and intent.primary_objective.text:
            req_texts.append(intent.primary_objective.text)
        req_texts.extend(r.text for r in (intent.secondary_objectives or ()))
        req_texts.extend(r.text for r in (intent.analytical_requirements or ()))
        req_texts.extend(r.text for r in (intent.constraints or ()))
        if intent.expected_deliverable is not None and intent.expected_deliverable.text:
            req_texts.append(intent.expected_deliverable.text)
        has_entities = len(intent.comparison_entities or ()) >= 2
        has_criteria = len(intent.comparison_criteria or ()) >= 1
    combined = " ".join(req_texts).lower()

    if has_entities or any(w in combined for w in ("compare", "versus", " vs ", "tradeoff", "trade-off")):
        profile = "comparative_evaluation"
    elif any(w in combined for w in ("latency", "throughput", "architecture", "benchmark", "protocol", "database", "system")):
        profile = "technical_benchmark_and_architecture"
    elif any(w in combined for w in ("clinical", "trial", "patient", "cohort", "biological", "hypothesis", "efficacy", "study")):
        profile = "scientific_empirical"
    elif any(w in combined for w in ("market", "revenue", "pricing", "adoption", "competitor", "roi", "cost")):
        profile = "market_and_business"
    elif any(w in combined for w in ("regulation", "policy", "statute", "law", "governance", "compliance", "historical")):
        profile = "historical_policy_regulatory"
    elif any(w in combined for w in ("calculate", "metric", "quantitative", "ratio", "percentage", "forecast", "scenario")):
        profile = "quantitative_analytical"
    else:
        profile = "general_exploratory"

    has_numeric_claims = sum(1 for c in claims if re.search(r"\d+(?:\.\d+)?\s*(?:%|ms|s|gb|mb|tps|qps|kg|mg|usd|\$)", c.claim_text or "", re.I)) >= 2
    return {
        "profile_name": profile,
        "allow_comparative_matrix": has_entities or has_criteria or profile in (
            "comparative_evaluation",
            "technical_benchmark_and_architecture",
            "market_and_business",
        ),
        "allow_quantitative_computation": has_numeric_claims or profile in (
            "quantitative_analytical",
            "technical_benchmark_and_architecture",
            "market_and_business",
            "comparative_evaluation",
        ),
        "requires_causal_qualification": True,
        "has_contradictions": bool(contradictions or any(c.validation_status == ClaimValidationStatus.CONTESTED for c in claims)),
        "recommendation_requested": bool(
            re.search(r"\b(?:recommend|recommendation|advise|should we|decision|choose|select)\b", combined)
        ),
    }


def extract_comparison_entities_and_criteria(
    *,
    objective: str,
    plan: Optional[ResearchPlan] = None,
    intent: Optional[ResearchIntent] = None,
    claims: Sequence[AtomicClaim] = (),
) -> Tuple[List[str], List[str]]:
    """Extract 2, 3, or N comparison entities and criteria without arbitrary two-entity truncation."""
    eff_intent = intent or (getattr(plan, "intent", None) if plan is not None else None)
    entities: List[str] = []
    criteria: List[str] = []

    if eff_intent is not None:
        entities.extend(e.text.strip() for e in (eff_intent.comparison_entities or ()) if getattr(e, "text", "").strip())
        criteria.extend(c.text.strip() for c in (eff_intent.comparison_criteria or ()) if getattr(c, "text", "").strip())

    plan_meta = getattr(plan, "metadata", {}) or {}
    if not entities and isinstance(plan_meta.get("domain_detected_entities"), list):
        entities.extend(str(e).strip() for e in plan_meta["domain_detected_entities"] if str(e).strip())
    if not criteria and isinstance(plan_meta.get("domain_detected_dimensions"), list):
        criteria.extend(str(d).strip() for d in plan_meta["domain_detected_dimensions"] if str(d).strip())

    # Multi-entity fallback parsing from objective when intent entities are missing or incomplete
    if len(entities) < 2 and objective:
        multi_match = re.search(
            r"(?:compare|comparing|between|across|among)\s+([A-Za-z0-9_+.\-\s/,]+?)"
            r"(?:\s+(?:for|on|under|with|regarding|in|across)\b|\.(?=\s|$)|[?!]|$)",
            objective,
            re.IGNORECASE,
        )
        raw_segment = multi_match.group(1) if multi_match else objective
        if re.search(r"\b(?:vs\.?|versus)\b|,", raw_segment, re.IGNORECASE):
            for part in _COMPARATIVE_SPLITTER_RE.split(raw_segment):
                cleaned = re.sub(
                    r"^(?:compare|comparing|comparison of|between|across|among|evaluate)\s+",
                    "",
                    part.strip(" \t\r\n:;-."),
                    flags=re.IGNORECASE,
                ).strip()
                if cleaned and 2 <= len(cleaned) <= 60 and len(cleaned.split()) <= 5:
                    if cleaned.lower() not in {e.lower() for e in entities}:
                        entities.append(cleaned)
        else:
            pair_match = re.search(
                r"(?:compare|between)\s+([A-Za-z0-9_+.\-\s]{2,40}?)\s+and\s+([A-Za-z0-9_+.\-\s]{2,40}?)(?:\s+(?:for|on|under|in|across)\b|\.(?=\s|$)|[?!]|$)",
                objective,
                re.IGNORECASE,
            )
            if pair_match:
                for idx in (1, 2):
                    cleaned = pair_match.group(idx).strip(" \t\r\n:;-.")
                    if cleaned and cleaned.lower() not in {e.lower() for e in entities}:
                        entities.append(cleaned)

    if not criteria:
        seen_topics: List[str] = []
        for c in claims:
            t = (c.topic or "").strip()
            if t and t.lower() not in {x.lower() for x in seen_topics} and t.lower() not in {e.lower() for e in entities}:
                seen_topics.append(t)
        criteria = seen_topics[:8]

    # Deduplicate preserving order cleanly
    dedup_entities: List[str] = []
    seen_e: Set[str] = set()
    for ent in entities:
        low = ent.lower()
        if low not in seen_e:
            seen_e.add(low)
            dedup_entities.append(ent)

    dedup_criteria: List[str] = []
    seen_c: Set[str] = set()
    for crit in criteria:
        low = crit.lower()
        if low not in seen_c:
            seen_c.add(low)
            dedup_criteria.append(crit)

    return dedup_entities, dedup_criteria


def assess_causal_strength(claim: AtomicClaim) -> Tuple[CausalStrength, Optional[str]]:
    """Distinguish causal evidence from correlation, association, or hypothesis."""
    text = claim.claim_text or ""
    if claim.claim_type in (ClaimType.HYPOTHESIS, ClaimType.OPINION):
        return "hypothesized", "Framed as hypothesis or interpretation rather than established causal proof."
    has_mech = bool(_MECHANISTIC_CUE_RE.search(text))
    has_corr = bool(_CORRELATIONAL_CUE_RE.search(text))
    has_causal = bool(_CAUSAL_CLAIM_CUE_RE.search(text)) or claim.claim_type == ClaimType.CAUSAL

    if has_mech and not has_corr:
        return "mechanistic_causal", None
    if has_mech and has_corr:
        return "mixed", "Combines observational association cues with mechanistic/controlled evidence."
    if has_corr:
        if has_causal:
            return "correlational", "Observed association/correlation only; observational evidence does not prove direct causation."
        return "correlational", "Correlational or observational association noted; causal mechanism not verified."
    if has_causal:
        return "mixed", "Causal phrasing in extracted claim; interpret causally only where controlled evidence supports it."
    return "none", None


def _match_claim_objectives(
    claim: AtomicClaim,
    plan: Optional[ResearchPlan],
    intent: Optional[ResearchIntent],
) -> List[str]:
    matched: List[str] = []
    c_tokens = _norm_tokens(f"{claim.topic} {claim.claim_text}")
    if intent is not None and intent.primary_objective is not None:
        obj_tokens = _norm_tokens(intent.primary_objective.text)
        if obj_tokens and len(c_tokens & obj_tokens) >= 1:
            matched.append(getattr(intent.primary_objective, "id", None) or "objective_01")
    if plan is not None:
        for task in plan.tasks:
            t_tokens = _norm_tokens(
                f"{task.objective} {' '.join(task.target_questions or ())}"
            )
            if t_tokens and len(c_tokens & t_tokens) >= 2:
                matched.append(task.task_id)
    return _dedup_list(matched)


class NativeAnalyticalReasoner:
    """Produces Phase 04 AnalyticalFindings, Matrices, Contradiction Analyses, and Calculations."""

    def __init__(
        self,
        provider: Optional[Any] = None,
        is_offline: bool = True,
    ) -> None:
        self.provider = provider
        self.is_offline = is_offline

    def analyze(
        self,
        *,
        knowledge: SynthesizedKnowledge,
        passages: Sequence[EvidencePassage] = (),
        plan: Optional[ResearchPlan] = None,
        intent: Optional[ResearchIntent] = None,
        coverage_assessment: Optional[Any] = None,
        cancellation_token: Optional[Callable[[], bool]] = None,
    ) -> SynthesizedKnowledge:
        """Enrich SynthesizedKnowledge with analytical findings, relationships, and calculations."""
        if cancellation_token is not None and cancellation_token():
            return knowledge

        eff_intent = intent or (getattr(plan, "intent", None) if plan is not None else None)
        objective = knowledge.research_objective
        claims = list(knowledge.claims or ())
        passage_map = {p.evidence_id: p for p in passages}
        known_claim_ids = {c.claim_id for c in claims}
        known_ev_ids = set(passage_map.keys()) | {
            eid
            for c in claims
            for eid in (*c.evidence_ids, *c.supporting_evidence_ids, *c.opposing_evidence_ids)
        }

        strategy = determine_analytical_strategy(
            objective=objective,
            intent=eff_intent,
            claims=claims,
            contradictions=knowledge.contradictions,
        )
        entities, criteria = extract_comparison_entities_and_criteria(
            objective=objective,
            plan=plan,
            intent=eff_intent,
            claims=claims,
        )

        # 1. Conditional reproducible deterministic calculations (WP7)
        criteria_weights = None
        if plan is not None and isinstance((plan.metadata or {}).get("explicit_criteria_weights"), dict):
            criteria_weights = {
                str(k): float(v)
                for k, v in plan.metadata["explicit_criteria_weights"].items()
                if isinstance(v, (int, float))
            }
        calculations, calc_notes = run_conditional_calculations(
            objective=objective,
            claims=claims,
            entities=entities,
            criteria=criteria,
            explicit_weights=criteria_weights,
        )
        calc_by_claim: Dict[str, List[CalculationRecord]] = defaultdict(list)
        for calc in calculations:
            for cid in calc.claim_ids:
                calc_by_claim[cid].append(calc)

        findings: List[AnalyticalFinding] = []
        relationships: List[AnalyticalRelationship] = []

        # 2. Multi-entity comparative analysis (WP5)
        if len(entities) >= 2 and claims:
            comp_finding, comp_rels = self._build_comparative_finding(
                entities=entities,
                criteria=criteria,
                claims=claims,
                passage_map=passage_map,
                calculations=calculations,
                strategy_profile=strategy["profile_name"],
                plan=plan,
                intent=eff_intent,
            )
            if comp_finding is not None:
                findings.append(comp_finding)
                relationships.extend(comp_rels)

        # 3. Contradiction & uncertainty interpretation (WP6)
        contra_findings, contra_rels = self._build_contradiction_findings(
            claims=claims,
            contradictions=knowledge.contradictions,
            passage_map=passage_map,
            strategy_profile=strategy["profile_name"],
        )
        findings.extend(contra_findings)
        relationships.extend(contra_rels)

        # 4. Deterministic calculation findings (WP7)
        for calc in calculations:
            calc_finding = self._build_calculation_finding(
                calc=calc,
                strategy_profile=strategy["profile_name"],
                objective_ids=(
                    [getattr(eff_intent.primary_objective, "id", None) or "objective_01"]
                    if (eff_intent and eff_intent.primary_objective)
                    else []
                ),
            )
            findings.append(calc_finding)
            for cid in calc.claim_ids:
                if cid in known_claim_ids:
                    relationships.append(
                        AnalyticalRelationship(
                            source_finding_id=calc_finding.finding_id,
                            target_id=cid,
                            relationship_type="computes_from",
                            rationale=f"Computed {calc.operation} using formula: {calc.formula}",
                            evidence_ids=list(calc.evidence_ids),
                        )
                    )

        # 5. Substantive thematic & objective-linked analytical findings (WP2, WP3)
        thematic_findings, thematic_rels = self._build_thematic_findings(
            claims=claims,
            passage_map=passage_map,
            plan=plan,
            intent=eff_intent,
            calc_by_claim=calc_by_claim,
            strategy_profile=strategy["profile_name"],
            coverage_assessment=coverage_assessment,
        )
        findings.extend(thematic_findings)
        relationships.extend(thematic_rels)

        # 6. Optional bounded governed LLM enrichment of analytical summaries (strictly ID-verified)
        if not self.is_offline and self.provider is not None and findings:
            findings = self._enrich_findings_with_provider(
                objective=objective,
                findings=findings,
                claims=claims,
                passages=passages,
                calculations=calculations,
                known_claim_ids=known_claim_ids,
                known_ev_ids=known_ev_ids,
                cancellation_token=cancellation_token,
            )

        # 7. Enrich existing KnowledgeSections with analytical finding IDs, calculation IDs, objectives
        enriched_sections = self._link_findings_to_sections(
            sections=list(knowledge.sections or ()),
            findings=findings,
            calculations=calculations,
        )

        # 8. Record strategy & analytical metadata + honest deferred evidence limitations
        meta = dict(knowledge.synthesis_metadata or {})
        meta["analytical_strategy"] = strategy
        meta["comparison_entities"] = entities
        meta["comparison_criteria"] = criteria
        meta["analytical_findings_count"] = len(findings)
        meta["calculations_count"] = len(calculations)

        limitations = list(knowledge.limitations or ())
        for note in calc_notes:
            if note not in limitations:
                limitations.append(note)

        proc_state = meta.get("evidence_processing") or {}
        if isinstance(proc_state, dict) and (proc_state.get("incomplete_processing") or proc_state.get("deferred_ids") or proc_state.get("pending_ids")):
            pending_cnt = len(proc_state.get("pending_ids") or []) + len(proc_state.get("deferred_ids") or [])
            msg = (
                f"Analytical synthesis completed with {pending_cnt} acquired passage(s) remaining pending/deferred; "
                "findings cover processed evidence only."
            )
            if msg not in limitations:
                limitations.append(msg)

        return knowledge.model_copy(
            update={
                "sections": enriched_sections,
                "analytical_findings": findings,
                "analytical_relationships": relationships,
                "calculations": calculations,
                "limitations": list(dict.fromkeys(limitations)),
                "synthesis_metadata": meta,
            }
        )

    def _build_comparative_finding(
        self,
        *,
        entities: List[str],
        criteria: List[str],
        claims: List[AtomicClaim],
        passage_map: Dict[str, EvidencePassage],
        calculations: List[CalculationRecord],
        strategy_profile: str,
        plan: Optional[ResearchPlan],
        intent: Optional[ResearchIntent],
    ) -> Tuple[Optional[AnalyticalFinding], List[AnalyticalRelationship]]:
        matrix_rows: List[ComparisonMatrixRow] = []
        comp_claim_ids: List[str] = []
        sup_ev_ids: List[str] = []
        opp_ev_ids: List[str] = []
        all_scope_diffs: List[str] = []

        effective_criteria = criteria or [c.topic for c in claims[:6] if c.topic] or ["Overall Evidence Profile"]
        entity_lowers = [(ent, ent.lower()) for ent in entities]

        for criterion in effective_criteria[:8]:
            crit_tokens = _norm_tokens(criterion)
            cells: Dict[str, Dict[str, Any]] = {}
            row_texts_by_ent: Dict[str, List[str]] = {}
            row_sources_by_ent: Dict[str, List[Any]] = {}

            for ent, ent_low in entity_lowers:
                matching_claims: List[AtomicClaim] = []
                for c in claims:
                    if c.validation_status not in (
                        ClaimValidationStatus.SUPPORTED,
                        ClaimValidationStatus.PARTIALLY_SUPPORTED,
                        ClaimValidationStatus.CONTESTED,
                    ):
                        continue
                    txt_low = f"{c.topic} {c.claim_text}".lower()
                    if ent_low not in txt_low:
                        continue
                    if crit_tokens and not (crit_tokens & _norm_tokens(txt_low)):
                        continue
                    matching_claims.append(c)

                if not matching_claims:
                    # Try entity match without strict criterion match only if criterion is generic
                    if criterion == "Overall Evidence Profile":
                        matching_claims = [
                            c
                            for c in claims
                            if ent_low in f"{c.topic} {c.claim_text}".lower()
                            and c.validation_status in (
                                ClaimValidationStatus.SUPPORTED,
                                ClaimValidationStatus.PARTIALLY_SUPPORTED,
                                ClaimValidationStatus.CONTESTED,
                            )
                        ]

                if matching_claims:
                    c_eids = _dedup_list(
                        eid
                        for c in matching_claims
                        for eid in (c.supporting_evidence_ids or c.evidence_ids)
                    )
                    c_opp = _dedup_list(eid for c in matching_claims for eid in c.opposing_evidence_ids)
                    c_ids = [c.claim_id for c in matching_claims]
                    comp_claim_ids.extend(c_ids)
                    sup_ev_ids.extend(c_eids)
                    opp_ev_ids.extend(c_opp)
                    row_texts_by_ent[ent] = [c.claim_text for c in matching_claims]
                    row_sources_by_ent[ent] = [passage_map[eid].source for eid in c_eids if eid in passage_map]
                    statuses = {c.validation_status.value for c in matching_claims}
                    cells[ent] = {
                        "value_summary": "; ".join(c.claim_text for c in matching_claims[:2])[:320],
                        "claim_ids": c_ids,
                        "evidence_ids": c_eids,
                        "opposing_evidence_ids": c_opp,
                        "status": "contested" if "contested" in statuses else (
                            "partially_supported" if "partially_supported" in statuses else "supported"
                        ),
                    }
                else:
                    cells[ent] = {
                        "value_summary": "Not observed in retrieved evidence (missing cell).",
                        "claim_ids": [],
                        "evidence_ids": [],
                        "opposing_evidence_ids": [],
                        "status": "missing_evidence",
                    }

            comp_notes: List[str] = []
            comparable = True
            observed_ents = [e for e in entities if row_texts_by_ent.get(e)]
            if len(observed_ents) >= 2:
                base_ent = observed_ents[0]
                for other_ent in observed_ents[1:]:
                    diff = extract_scope_and_qualifier_differences(
                        row_texts_by_ent[base_ent],
                        row_texts_by_ent[other_ent],
                        sources_a=row_sources_by_ent.get(base_ent, ()),
                        sources_b=row_sources_by_ent.get(other_ent, ()),
                    )
                    if diff.get("scope_mismatch_detected"):
                        comparable = False
                        for sd in diff.get("scope_differences", []):
                            note = f"{base_ent} vs {other_ent}: {sd}"
                            if note not in comp_notes:
                                comp_notes.append(note)
                            if note not in all_scope_diffs:
                                all_scope_diffs.append(note)
            elif len(observed_ents) < len(entities):
                missing_ents = [e for e in entities if not row_texts_by_ent.get(e)]
                comp_notes.append(f"Missing criterion evidence for: {', '.join(missing_ents)}.")

            matrix_rows.append(
                ComparisonMatrixRow(
                    criterion=criterion,
                    cells=cells,
                    comparability_notes=comp_notes,
                    comparable=comparable,
                )
            )

        comp_claim_ids = _dedup_list(comp_claim_ids)
        sup_ev_ids = _dedup_list(sup_ev_ids)
        opp_ev_ids = _dedup_list(opp_ev_ids)
        if not matrix_rows:
            return None, []

        observed_cells = sum(
            1
            for row in matrix_rows
            for cell in row.cells.values()
            if cell.get("status") != "missing_evidence"
        )
        total_cells = max(1, len(matrix_rows) * len(entities))
        missing_cells = total_cells - observed_cells

        summary_parts = [
            f"Multi-entity comparative evaluation across {len(entities)} entities ({', '.join(entities)}) "
            f"covering {len(matrix_rows)} comparison criterion/criteria."
        ]
        if missing_cells > 0:
            summary_parts.append(
                f"{missing_cells} of {total_cells} comparison cell(s) lack direct retrieved evidence and are explicitly marked incomplete rather than interpolated."
            )
        if all_scope_diffs:
            summary_parts.append(
                "Cross-entity condition/scope differences detected ("
                + "; ".join(all_scope_diffs[:3])
                + "); trade-offs are conditional on matched workloads and scope."
            )
        else:
            summary_parts.append("No artificial aggregate winner is declared where criteria remain heterogeneous or incomplete.")

        obj_ids = (
            [getattr(intent.primary_objective, "id", None) or "objective_01"]
            if (intent and intent.primary_objective)
            else []
        )
        if plan is not None:
            obj_ids.extend(t.task_id for t in plan.tasks[:4])

        finding = AnalyticalFinding(
            title=f"Comparative Analysis: {', '.join(entities)}",
            summary=" ".join(summary_parts),
            epistemic_category="comparative_finding",
            causal_strength="none",
            objective_ids=_dedup_list(obj_ids),
            supporting_claim_ids=comp_claim_ids,
            supporting_evidence_ids=sup_ev_ids,
            opposing_evidence_ids=opp_ev_ids,
            calculation_ids=[c.calculation_id for c in calculations],
            scope_differences=all_scope_diffs[:8],
            comparison_entities=entities,
            comparison_matrix=matrix_rows,
            confidence=round(min(0.85, 0.35 + (0.45 * (observed_cells / float(total_cells)))), 2),
            uncertainty=(
                "Partial comparison coverage across requested entities/criteria."
                if missing_cells > 0 or all_scope_diffs
                else None
            ),
            limitations=[
                "Missing entity/criterion cells are preserved transparently without fabrication or forced scoring."
            ] if missing_cells > 0 else [],
            strategy_profile=strategy_profile,
        )
        rels = [
            AnalyticalRelationship(
                source_finding_id=finding.finding_id,
                target_id=cid,
                relationship_type="compares",
                evidence_ids=sup_ev_ids[:4],
            )
            for cid in comp_claim_ids[:10]
        ]
        return finding, rels

    @staticmethod
    def _format_finding_uncertainty(
        value: Any,
        *,
        default_note: str,
        has_scope_diffs: bool = False,
    ) -> str:
        """Convert numerical or textual claim uncertainty into AnalyticalFinding text."""
        if isinstance(value, str):
            cleaned = value.strip()
            if cleaned:
                return cleaned[:600]
            note = default_note
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            numeric = float(value)
            if math.isfinite(numeric):
                note = (
                    f"{default_note.rstrip('.')} (claim uncertainty {numeric:.2f})."
                )
            else:
                note = default_note
        else:
            note = default_note
        if has_scope_diffs:
            note = f"{note.rstrip('.')} Observable scope or qualifier differences limit reconciliation."
        return note[:600]

    def _build_contradiction_findings(
        self,
        *,
        claims: Sequence[AtomicClaim],
        contradictions: Sequence[ContradictionGroup],
        passage_map: Dict[str, EvidencePassage],
        strategy_profile: str,
    ) -> Tuple[List[AnalyticalFinding], List[AnalyticalRelationship]]:
        findings: List[AnalyticalFinding] = []
        rels: List[AnalyticalRelationship] = []
        handled_topics: Set[str] = set()

        contested_claims = [
            c for c in claims
            if c.validation_status == ClaimValidationStatus.CONTESTED or bool(c.opposing_evidence_ids)
        ]

        for claim in contested_claims:
            sup_eids = list(claim.supporting_evidence_ids or claim.evidence_ids)
            opp_eids = list(claim.opposing_evidence_ids)
            sup_texts = [passage_map[eid].text[:450] for eid in sup_eids if eid in passage_map] or [claim.claim_text]
            opp_texts = [passage_map[eid].text[:450] for eid in opp_eids if eid in passage_map]
            sup_sources = [passage_map[eid].source for eid in sup_eids if eid in passage_map]
            opp_sources = [passage_map[eid].source for eid in opp_eids if eid in passage_map]

            scope_analysis = extract_scope_and_qualifier_differences(
                sup_texts,
                opp_texts,
                sources_a=sup_sources,
                sources_b=opp_sources,
            )
            scope_diffs = list(scope_analysis.get("scope_differences") or ())
            missing_ctx = list(scope_analysis.get("missing_contextual_information") or ())

            summary = (
                f"Unresolved disagreement regarding '{claim.topic}': reported position states "
                f"\"{claim.claim_text}\", while opposing evidence ({len(opp_eids)} passage(s)) disputes or contradicts it."
            )
            if scope_diffs:
                summary += " Observable scope/condition differences: " + "; ".join(scope_diffs[:3]) + "."
            else:
                summary += " Conflicting claims remain unresolved without artificial reconciliation."

            finding = AnalyticalFinding(
                title=f"Unresolved Contradiction: {claim.topic or claim.claim_id}",
                summary=summary,
                epistemic_category="unresolved_disagreement",
                causal_strength=assess_causal_strength(claim)[0],
                supporting_claim_ids=[claim.claim_id],
                supporting_evidence_ids=_dedup_list(sup_eids),
                opposing_evidence_ids=_dedup_list(opp_eids),
                scope_differences=scope_diffs[:6],
                conditions=missing_ctx[:4],
                confidence=round(min(0.55, max(0.15, claim.confidence)), 2),
                uncertainty=self._format_finding_uncertainty(
                    claim.uncertainty,
                    default_note="Direct conflict in retrieved evidence; neither side auto-selected as winner.",
                    has_scope_diffs=bool(scope_diffs),
                ),
                limitations=missing_ctx[:3],
                strategy_profile=strategy_profile,
            )
            findings.append(finding)
            rels.append(
                AnalyticalRelationship(
                    source_finding_id=finding.finding_id,
                    target_id=claim.claim_id,
                    relationship_type="contradicts",
                    rationale="Preserves opposing evidence and observable scope/qualifier differences.",
                    evidence_ids=_dedup_list([*sup_eids, *opp_eids]),
                )
            )
            if claim.topic:
                handled_topics.add(claim.topic.lower())

        for cg in contradictions:
            cg_topic = (getattr(cg, "topic_or_claim", None) or "").strip()
            topic_key = cg_topic.lower()
            if topic_key and topic_key in handled_topics:
                continue
            pids = [eid for eid in cg.passage_ids]
            half = max(1, len(pids) // 2)
            a_ids, b_ids = pids[:half], pids[half:]
            a_texts = [passage_map[eid].text[:450] for eid in a_ids if eid in passage_map]
            b_texts = [passage_map[eid].text[:450] for eid in b_ids if eid in passage_map]
            scope_analysis = extract_scope_and_qualifier_differences(a_texts, b_texts) if (a_texts and b_texts) else {}
            scope_diffs = list(scope_analysis.get("scope_differences") or ())
            cg_explanation = (getattr(cg, "explanation", None) or "").strip()
            findings.append(
                AnalyticalFinding(
                    title=f"Evidence Conflict Cluster: {cg_topic}",
                    summary=(
                        f"Evidence contradiction candidate on '{cg_topic}': {cg_explanation} "
                        f"Status remains unresolved across {len(pids)} passage(s)."
                    ),
                    epistemic_category="unresolved_disagreement",
                    supporting_evidence_ids=a_ids,
                    opposing_evidence_ids=b_ids,
                    scope_differences=scope_diffs[:5],
                    confidence=0.35,
                    uncertainty="Unresolved source-level disagreement.",
                    strategy_profile=strategy_profile,
                )
            )

        return findings, rels

    def _build_calculation_finding(
        self,
        *,
        calc: CalculationRecord,
        strategy_profile: str,
        objective_ids: List[str],
    ) -> AnalyticalFinding:
        input_desc = ", ".join(
            f"{inp.name}={inp.value} {inp.unit}".strip() for inp in calc.inputs[:4]
        )
        if calc.output_values:
            out_desc = ", ".join(f"{k}={v}" for k, v in calc.output_values.items())
        else:
            out_desc = f"{calc.output_value} {calc.output_unit}".strip()

        summary = (
            f"Deterministic {calc.operation} for '{calc.metric_name}': formula `{calc.formula}` "
            f"over inputs [{input_desc}] yields {out_desc} ({calc.rounding})."
        )
        if calc.assumptions:
            summary += " Assumptions: " + "; ".join(calc.assumptions[:2])
        return AnalyticalFinding(
            title=f"Quantitative Calculation: {calc.metric_name or calc.operation}",
            summary=summary,
            epistemic_category="conditional_conclusion" if calc.is_conditional else "calculated_result",
            objective_ids=objective_ids,
            supporting_claim_ids=list(calc.claim_ids),
            supporting_evidence_ids=list(calc.evidence_ids),
            calculation_ids=[calc.calculation_id],
            conditions=list(calc.assumptions),
            confidence=0.78 if not calc.limitations else 0.60,
            limitations=list(calc.limitations),
            strategy_profile=strategy_profile,
        )

    def _build_thematic_findings(
        self,
        *,
        claims: Sequence[AtomicClaim],
        passage_map: Dict[str, EvidencePassage],
        plan: Optional[ResearchPlan],
        intent: Optional[ResearchIntent],
        calc_by_claim: Dict[str, List[CalculationRecord]],
        strategy_profile: str,
        coverage_assessment: Optional[Any],
    ) -> Tuple[List[AnalyticalFinding], List[AnalyticalRelationship]]:
        findings: List[AnalyticalFinding] = []
        rels: List[AnalyticalRelationship] = []

        # Group substantive supported/partially-supported claims by normalized topic
        by_topic: Dict[str, List[AtomicClaim]] = defaultdict(list)
        hypotheses: List[AtomicClaim] = []
        insufficient: List[AtomicClaim] = []

        for claim in claims:
            if claim.validation_status in (
                ClaimValidationStatus.UNSUPPORTED,
                ClaimValidationStatus.INSUFFICIENT_EVIDENCE,
                ClaimValidationStatus.UNASSESSED,
            ):
                insufficient.append(claim)
            elif claim.claim_type in (ClaimType.HYPOTHESIS, ClaimType.OPINION):
                hypotheses.append(claim)
            elif claim.validation_status != ClaimValidationStatus.CONTESTED:
                key = (claim.topic or "Core Findings").strip()
                by_topic[key].append(claim)

        for topic, group in list(by_topic.items())[:10]:
            sup_cids = [c.claim_id for c in group]
            sup_eids = _dedup_list(
                eid for c in group for eid in (c.supporting_evidence_ids or c.evidence_ids)
            )
            opp_eids = _dedup_list(eid for c in group for eid in c.opposing_evidence_ids)
            calc_ids = _dedup_list(
                calc.calculation_id for c in group for calc in calc_by_claim.get(c.claim_id, ())
            )
            obj_ids = _dedup_list(
                oid for c in group for oid in _match_claim_objectives(c, plan, intent)
            )

            all_supported = all(c.validation_status == ClaimValidationStatus.SUPPORTED for c in group)
            any_conditions = _dedup_list(
                m.group(0)
                for c in group
                for m in [re.search(r"\b(?:under|assuming|when|provided\s+that)\s+[^.;]{4,80}", c.claim_text or "", re.I)]
                if m
            )

            # Causal strength aggregation
            causal_votes = [assess_causal_strength(c) for c in group]
            top_causal: CausalStrength = "none"
            causal_note: Optional[str] = None
            for cs, note in causal_votes:
                if cs != "none":
                    top_causal = cs
                    causal_note = note
                    if cs in ("correlational", "mixed", "mechanistic_causal"):
                        break

            if all_supported and len(group) == 1 and not any_conditions and top_causal in ("none", "mechanistic_causal"):
                category: FindingEpistemicCategory = "directly_supported_fact"
            elif any_conditions:
                category = "conditional_conclusion"
            elif len(group) >= 2 or calc_ids or top_causal in ("correlational", "mixed"):
                category = "analytical_interpretation"
            else:
                category = "directly_supported_fact" if all_supported else "analytical_interpretation"

            lead_texts = [c.claim_text.rstrip(".") for c in group[:3]]
            if len(group) > 1:
                summary = (
                    f"Analytical synthesis for '{topic}' integrating {len(group)} validated finding(s) across "
                    f"{len(sup_eids)} supporting evidence passage(s): "
                    + "; ".join(lead_texts)
                    + "."
                )
            else:
                summary = lead_texts[0] + "."
            if causal_note:
                summary += f" Causal qualification: {causal_note}"
            if not all_supported:
                summary += " Status includes preliminary/partially supported evidence requiring caution against overgeneralization."

            avg_conf = sum(c.confidence for c in group) / float(len(group))
            finding = AnalyticalFinding(
                title=f"{topic}: Analytical Synthesis",
                summary=summary,
                epistemic_category=category,
                causal_strength=top_causal,
                objective_ids=obj_ids,
                supporting_claim_ids=sup_cids,
                supporting_evidence_ids=sup_eids,
                opposing_evidence_ids=opp_eids,
                calculation_ids=calc_ids,
                conditions=any_conditions[:4],
                confidence=round(avg_conf, 2),
                uncertainty=causal_note or ("Single-source or partial corroboration." if not all_supported else None),
                strategy_profile=strategy_profile,
            )
            findings.append(finding)
            for cid in sup_cids:
                rels.append(
                    AnalyticalRelationship(
                        source_finding_id=finding.finding_id,
                        target_id=cid,
                        relationship_type="supports",
                        evidence_ids=sup_eids[:4],
                    )
                )
            for oid in obj_ids:
                rels.append(
                    AnalyticalRelationship(
                        source_finding_id=finding.finding_id,
                        target_id=oid,
                        relationship_type="answers_objective",
                    )
                )

        if hypotheses:
            h_eids = _dedup_list(eid for c in hypotheses for eid in c.supporting_evidence_ids)
            findings.append(
                AnalyticalFinding(
                    title="Interpretive Hypotheses & Unverified Propositions",
                    summary=(
                        f"{len(hypotheses)} assertion(s) reflect plausible hypotheses or interpretive viewpoints "
                        f"distinct from verified empirical findings: "
                        + "; ".join(c.claim_text.rstrip(".") for c in hypotheses[:2])
                        + "."
                    ),
                    epistemic_category="plausible_hypothesis",
                    causal_strength="hypothesized",
                    supporting_claim_ids=[c.claim_id for c in hypotheses],
                    supporting_evidence_ids=h_eids,
                    confidence=round(min(0.45, sum(c.confidence for c in hypotheses) / float(len(hypotheses))), 2),
                    uncertainty="Hypothetical or interpretive status; requires empirical confirmation.",
                    strategy_profile=strategy_profile,
                )
            )

        if insufficient:
            findings.append(
                AnalyticalFinding(
                    title="Evidence Deficits & Unresolved Investigated Areas",
                    summary=(
                        f"{len(insufficient)} investigated assertion(s) remain unsupported or insufficiently substantiated "
                        f"by retrieved evidence: "
                        + "; ".join(c.claim_text.rstrip(".") for c in insufficient[:2])
                        + "."
                    ),
                    epistemic_category="insufficiently_supported",
                    supporting_claim_ids=[c.claim_id for c in insufficient],
                    confidence=0.15,
                    uncertainty="Insufficient corroborating evidence retrieved.",
                    strategy_profile=strategy_profile,
                )
            )

        # Incorporate explicit objective insufficiency from Phase 03 coverage if provided
        if coverage_assessment is not None:
            for dim in getattr(coverage_assessment, "dimensions", ()) or ():
                outcome = getattr(dim, "sufficiency_outcome", None)
                if outcome in ("insufficient", "unverified", "partially_supported"):
                    already = any((getattr(dim, "name", "") or "").lower() in f.title.lower() for f in findings)
                    if not already and getattr(dim, "name", ""):
                        findings.append(
                            AnalyticalFinding(
                                title=f"Objective Coverage Deficit: {dim.name}",
                                summary=(
                                    f"Objective dimension '{dim.name}' closed with sufficiency status '{outcome}' "
                                    f"(score={getattr(dim, 'coverage_score', 0.0):.2f}); substantive certainty is bounded accordingly."
                                ),
                                epistemic_category="insufficiently_supported",
                                objective_ids=[dim.dimension_id] if getattr(dim, "dimension_id", None) else [],
                                confidence=0.25,
                                uncertainty=f"Coverage outcome: {outcome}",
                                strategy_profile=strategy_profile,
                            )
                        )

        return findings, rels

    def _enrich_findings_with_provider(
        self,
        *,
        objective: str,
        findings: List[AnalyticalFinding],
        claims: Sequence[AtomicClaim],
        passages: Sequence[EvidencePassage],
        calculations: Sequence[CalculationRecord],
        known_claim_ids: Set[str],
        known_ev_ids: Set[str],
        cancellation_token: Optional[Callable[[], bool]],
    ) -> List[AnalyticalFinding]:
        """Bounded governed LLM enrichment preserving all IDs and falling back cleanly."""
        if not hasattr(self.provider, "generate_text") and not hasattr(self.provider, "generate"):
            return findings

        if cancellation_token is not None and cancellation_token():
            return findings

        ctx = assemble_analytical_reasoning_context(
            objective=objective,
            findings=findings,
            claims=claims,
            passages=passages,
            calculations=calculations,
        )
        prompt = (
            "You are performing structured analytical reasoning for AXIOM.\n"
            "Refine the analytical summaries below ONLY using the supplied claims, evidence IDs, and deterministic calculation outputs.\n"
            "STRICT RULES:\n"
            "- Never invent new numbers, units, or facts absent from the supplied evidence/calculations.\n"
            "- Never invent citation numbers like [1] or new claim_ids/evidence_ids.\n"
            "- Preserve uncertainty, correlational vs causal distinctions, and unresolved contradictions.\n"
            "- Return ONLY JSON: {\"findings\": [{\"finding_id\": \"...\", \"refined_summary\": \"...\", \"cited_claim_ids\": [...], \"cited_evidence_ids\": [...]}]}.\n\n"
            f"CONTEXT:\n{json.dumps(ctx, ensure_ascii=False)}"
        )

        try:
            gen_fn = getattr(self.provider, "generate_text", None) or getattr(self.provider, "generate")
            raw = gen_fn(prompt=prompt, temperature=0.1, max_tokens=900)
        except TypeError:
            try:
                raw = gen_fn(prompt)
            except Exception as exc:
                logger.info("Analytical provider call skipped/degraded (%s); keeping deterministic findings.", exc)
                return findings
        except Exception as exc:
            logger.info("Analytical provider call failed/denied (%s); keeping deterministic findings.", exc)
            return findings

        if not isinstance(raw, str) or not raw.strip():
            return findings

        try:
            cleaned = re.sub(r"^```json\s*|\s*```$", "", raw.strip(), flags=re.IGNORECASE | re.MULTILINE)
            parsed = json.loads(cleaned)
        except Exception:
            return findings

        updates_list = parsed.get("findings") if isinstance(parsed, dict) else None
        if not isinstance(updates_list, list):
            return findings

        by_id: Dict[str, Dict[str, Any]] = {}
        for item in updates_list:
            if not isinstance(item, dict):
                continue
            fid = str(item.get("finding_id") or "").strip()
            summary = str(item.get("refined_summary") or "").strip()
            if not fid or len(summary) < 12:
                continue
            # Reject fabricated [n] markers inside analytical finding prose
            if re.search(r"\[\d+\]", summary):
                continue
            c_ids = [str(x) for x in (item.get("cited_claim_ids") or []) if str(x) in known_claim_ids]
            e_ids = [str(x) for x in (item.get("cited_evidence_ids") or []) if str(x) in known_ev_ids]
            by_id[fid] = {"summary": summary, "c_ids": c_ids, "e_ids": e_ids}

        enriched: List[AnalyticalFinding] = []
        for f in findings:
            upd = by_id.get(f.finding_id)
            if upd and (upd["c_ids"] or upd["e_ids"] or not f.supporting_claim_ids):
                enriched.append(
                    f.model_copy(
                        update={
                            "summary": upd["summary"][:2400],
                            "supporting_claim_ids": _dedup_list([*f.supporting_claim_ids, *upd["c_ids"]]),
                            "supporting_evidence_ids": _dedup_list([*f.supporting_evidence_ids, *upd["e_ids"]]),
                            "is_provider_assisted": True,
                        }
                    )
                )
            else:
                enriched.append(f)
        return enriched

    @staticmethod
    def _link_findings_to_sections(
        *,
        sections: List[Any],
        findings: List[AnalyticalFinding],
        calculations: List[CalculationRecord],
    ) -> List[Any]:
        if not sections:
            return sections
        updated: List[Any] = []
        for sec in sections:
            sec_claim_ids = {c.claim_id for c in (getattr(sec, "claims", ()) or ())}
            sec_ev_ids = set(getattr(sec, "supporting_evidence_ids", ()) or ()) | set(
                getattr(sec, "opposing_evidence_ids", ()) or ()
            )
            matched_fids: List[str] = []
            matched_cids: List[str] = []
            matched_oids: List[str] = []

            for f in findings:
                f_cids = set(f.supporting_claim_ids) | set(f.opposing_claim_ids)
                f_eids = set(f.supporting_evidence_ids) | set(f.opposing_evidence_ids)
                if (f_cids & sec_claim_ids) or (f_eids & sec_ev_ids):
                    matched_fids.append(f.finding_id)
                    matched_cids.extend(f.calculation_ids)
                    matched_oids.extend(f.objective_ids)
                elif "contested" in (getattr(sec, "title", "") or "").lower() and f.epistemic_category == "unresolved_disagreement":
                    matched_fids.append(f.finding_id)
                elif "hypothes" in (getattr(sec, "title", "") or "").lower() and f.epistemic_category == "plausible_hypothesis":
                    matched_fids.append(f.finding_id)
                elif "deficit" in (getattr(sec, "title", "") or "").lower() and f.epistemic_category == "insufficiently_supported":
                    matched_fids.append(f.finding_id)

            if not matched_fids and "executive" in (getattr(sec, "title", "") or "").lower():
                matched_fids = [f.finding_id for f in findings[:5]]
                matched_cids = [c.calculation_id for c in calculations[:3]]

            updated.append(
                sec.model_copy(
                    update={
                        "analytical_finding_ids": _dedup_list(matched_fids),
                        "calculation_ids": _dedup_list(matched_cids),
                        "objective_ids": _dedup_list(matched_oids),
                    }
                )
            )
        return updated
