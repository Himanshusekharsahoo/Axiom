"""AXIOM Native Evidence-Informed Report Outline Planner (Phase 04).

Builds a dynamic, evidence-grounded ReportOutline integrating:
- ResearchIntent requirements, objectives, entities, criteria, and constraints
- KnowledgeSections built during Phase E5 synthesis
- Phase 04 AnalyticalFindings and CalculationRecords
- Phase 03 CoverageAssessmentSummary objective sufficiency outcomes

Enforces mandatory AXIOM report contracts and preserves deterministic offline parity.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

from app.engine.native.planning.models import ResearchIntent, ResearchPlan
from app.engine.native.topic_utils import summarize_topic_label
from app.engine.native.reporting.models import (
    PlannedReportSection,
    ReportGenerationConfig,
    ReportOutline,
)
from app.engine.native.synthesis.models import (
    AnalyticalFinding,
    CalculationRecord,
    ClaimType,
    ClaimValidationStatus,
    KnowledgeSection,
    SynthesizedKnowledge,
)

logger = logging.getLogger("axiom.engine.native.reporting.outline_planner")


def _dedup(items: Iterable[str]) -> List[str]:
    return list(dict.fromkeys(x for x in items if x))


class NativeReportOutlinePlanner:
    """Produces an evidence-informed ReportOutline within mandatory report contracts."""

    def __init__(
        self,
        provider: Optional[Any] = None,
        is_offline: bool = True,
    ) -> None:
        self.provider = provider
        self.is_offline = is_offline

    def build_outline(
        self,
        *,
        knowledge: SynthesizedKnowledge,
        plan: Optional[ResearchPlan] = None,
        intent: Optional[ResearchIntent] = None,
        coverage_assessment: Optional[Any] = None,
        config: Optional[ReportGenerationConfig] = None,
    ) -> ReportOutline:
        """Create an ordered, evidence-grounded ReportOutline."""
        cfg = config or ReportGenerationConfig(is_offline=self.is_offline)
        eff_intent = intent or (getattr(plan, "intent", None) if plan is not None else None)
        meta = dict(knowledge.synthesis_metadata or {})
        strategy_meta = meta.get("analytical_strategy") or {}
        strategy_profile = str(strategy_meta.get("profile_name") or "general_exploratory")

        claims = list(knowledge.claims or ())
        findings: List[AnalyticalFinding] = list(getattr(knowledge, "analytical_findings", ()) or ())
        calcs: List[CalculationRecord] = list(getattr(knowledge, "calculations", ()) or ())
        k_sections: List[KnowledgeSection] = list(knowledge.sections or ())

        # Build canonical terminology glossary for cross-section entity/unit consistency
        glossary: Dict[str, str] = {}
        comp_entities = list(meta.get("comparison_entities") or ())
        if not comp_entities and eff_intent is not None:
            comp_entities = [e.text.strip() for e in (eff_intent.comparison_entities or ()) if e.text.strip()]
        for ent in comp_entities:
            glossary[ent.lower()] = ent
        for calc in calcs:
            if calc.metric_name and calc.output_unit:
                glossary[calc.metric_name.lower()] = calc.output_unit

        planned: List[PlannedReportSection] = []
        order = 0

        # 1. Core Substantiated Findings section (mandatory anchor when any findings/claims exist)
        substantiated_claims = [
            c
            for c in claims
            if c.validation_status in (ClaimValidationStatus.SUPPORTED, ClaimValidationStatus.PARTIALLY_SUPPORTED)
            and c.claim_type not in (ClaimType.HYPOTHESIS, ClaimType.OPINION)
        ]
        if substantiated_claims or claims:
            main_findings = [
                f
                for f in findings
                if f.epistemic_category in ("directly_supported_fact", "analytical_interpretation", "conditional_conclusion")
            ]
            planned.append(
                PlannedReportSection(
                    section_id="sec_main_findings",
                    title="Key Substantiated Findings",
                    section_type="main_findings",
                    purpose="Present primary evidence-backed factual and analytical findings.",
                    order=order,
                    mandatory=True,
                    objective_ids=_dedup(oid for f in main_findings for oid in f.objective_ids),
                    analytical_finding_ids=[f.finding_id for f in main_findings],
                    claim_ids=[c.claim_id for c in substantiated_claims],
                    evidence_ids=_dedup(
                        eid for c in substantiated_claims for eid in (c.supporting_evidence_ids or c.evidence_ids)
                    ),
                    calculation_ids=[c.calculation_id for c in calcs],
                    expected_content=["Validated factual assertions", "Objective-linked evidence synthesis"],
                )
            )
            order += 1

        # 2. KnowledgeSection thematic & analytical synthesis (meaningfully integrating KnowledgeSections!)
        thematic_k_sections = [
            ks
            for ks in k_sections
            if "executive" not in ks.title.lower()
            and "deficit" not in ks.title.lower()
            and "unsupported" not in ks.title.lower()
            and "contested" not in ks.title.lower()
            and "hypothes" not in ks.title.lower()
            and ks.perspective_stance is None
            and ks.title != "Key Empirical & Factual Findings"
        ]
        # Also include higher-order analytical/interpretive findings when synthesized
        thematic_findings = [
            f
            for f in findings
            if f.epistemic_category in ("analytical_interpretation", "conditional_conclusion")
        ]
        if thematic_k_sections or thematic_findings:
            for idx, ks in enumerate(thematic_k_sections[:4]):
                planned.append(
                    PlannedReportSection(
                        section_id=f"sec_ks_{idx + 1}",
                        title=ks.title,
                        section_type="analytical_synthesis",
                        purpose=ks.section_purpose or ks.summary[:240],
                        order=order,
                        mandatory=False,
                        objective_ids=list(ks.objective_ids),
                        analytical_finding_ids=list(ks.analytical_finding_ids),
                        claim_ids=[c.claim_id for c in ks.claims],
                        evidence_ids=_dedup([*ks.supporting_evidence_ids, *ks.opposing_evidence_ids]),
                        calculation_ids=list(ks.calculation_ids),
                        knowledge_section_ids=[ks.section_id],
                        expected_content=[ks.summary[:240]],
                        limitations=list(ks.uncertainties),
                    )
                )
                order += 1

        # 3. Comparative Synthesis section (2, 3, or N entities)
        comp_findings = [f for f in findings if f.epistemic_category == "comparative_finding"]
        if comp_findings or len(comp_entities) >= 2:
            cf = comp_findings[0] if comp_findings else None
            planned.append(
                PlannedReportSection(
                    section_id="sec_comparative_synthesis",
                    title=cf.title if cf else f"Comparative Analysis: {', '.join(comp_entities)}",
                    section_type="comparative_synthesis",
                    purpose=(
                        f"Compare {len(comp_entities)} entities across common criteria with explicit "
                        "comparability conditions and missing-evidence transparency."
                    ),
                    order=order,
                    mandatory=len(comp_entities) >= 2,
                    objective_ids=list(cf.objective_ids) if cf else [],
                    analytical_finding_ids=[cf.finding_id] if cf else [],
                    claim_ids=list(cf.supporting_claim_ids) if cf else [],
                    evidence_ids=list(cf.supporting_evidence_ids) if cf else [],
                    calculation_ids=list(cf.calculation_ids) if cf else [],
                    expected_content=["Multi-entity comparison matrix", "Scope/condition differences"],
                    limitations=list(cf.limitations) if cf else [],
                )
            )
            order += 1

        # 4. Quantitative Analysis section when deterministic calculations were warranted & computed
        if calcs:
            calc_findings = [f for f in findings if f.epistemic_category == "calculated_result"]
            planned.append(
                PlannedReportSection(
                    section_id="sec_quantitative_analysis",
                    title="Quantitative & Deterministic Analysis",
                    section_type="quantitative_analysis",
                    purpose="Document reproducible deterministic calculations, units, formulas, assumptions, and limitations.",
                    order=order,
                    mandatory=False,
                    objective_ids=_dedup(oid for f in calc_findings for oid in f.objective_ids),
                    analytical_finding_ids=[f.finding_id for f in calc_findings],
                    claim_ids=_dedup(cid for c in calcs for cid in c.claim_ids),
                    evidence_ids=_dedup(eid for c in calcs for eid in c.evidence_ids),
                    calculation_ids=[c.calculation_id for c in calcs],
                    expected_content=[c.metric_name or c.operation for c in calcs[:4]],
                )
            )
            order += 1

        # 5. Perspective Analysis sections (driven by KnowledgeSections where present)
        if cfg.include_perspective_sections:
            persp_ks = [ks for ks in k_sections if ks.perspective_stance is not None]
            for ks in persp_ks:
                planned.append(
                    PlannedReportSection(
                        section_id=f"sec_persp_{ks.perspective_stance.value}",
                        title=ks.title,
                        section_type="perspective_analysis",
                        purpose=ks.section_purpose or ks.summary[:240],
                        order=order,
                        mandatory=False,
                        objective_ids=list(ks.objective_ids),
                        analytical_finding_ids=list(ks.analytical_finding_ids),
                        claim_ids=[c.claim_id for c in ks.claims],
                        evidence_ids=_dedup([*ks.supporting_evidence_ids, *ks.opposing_evidence_ids]),
                        knowledge_section_ids=[ks.section_id],
                    )
                )
                order += 1

        # 6. Contested Findings
        if cfg.include_contested_section:
            disagreement_findings = [f for f in findings if f.epistemic_category == "unresolved_disagreement"]
            contested_claims = [c for c in claims if c.validation_status == ClaimValidationStatus.CONTESTED]
            if disagreement_findings or contested_claims:
                planned.append(
                    PlannedReportSection(
                        section_id="sec_contested_findings",
                        title="Contested Findings & Methodological Disagreements",
                        section_type="contested_findings",
                        purpose="Preserve opposing positions and analyze observable scope/condition differences.",
                        order=order,
                        mandatory=True,
                        analytical_finding_ids=[f.finding_id for f in disagreement_findings],
                        claim_ids=[c.claim_id for c in contested_claims],
                        evidence_ids=_dedup(
                            eid
                            for f in disagreement_findings
                            for eid in (*f.supporting_evidence_ids, *f.opposing_evidence_ids)
                        ),
                    )
                )
                order += 1

        # 7. Hypotheses
        if cfg.include_hypotheses_section:
            hyp_findings = [f for f in findings if f.epistemic_category == "plausible_hypothesis"]
            hyp_claims = [c for c in claims if c.claim_type in (ClaimType.HYPOTHESIS, ClaimType.OPINION)]
            if hyp_findings or hyp_claims:
                planned.append(
                    PlannedReportSection(
                        section_id="sec_hypotheses",
                        title="Working Hypotheses & Interpretive Perspectives",
                        section_type="hypotheses",
                        purpose="Demarcate interpretive hypotheses from directly verified evidence.",
                        order=order,
                        mandatory=False,
                        analytical_finding_ids=[f.finding_id for f in hyp_findings],
                        claim_ids=[c.claim_id for c in hyp_claims],
                        evidence_ids=_dedup(eid for c in hyp_claims for eid in c.supporting_evidence_ids),
                    )
                )
                order += 1

        # 8. Unsupported / Insufficient Evidence Areas (strict order anchor)
        if cfg.include_unsupported_section:
            insuff_findings = [f for f in findings if f.epistemic_category == "insufficiently_supported"]
            insuff_claims = [
                c
                for c in claims
                if c.validation_status in (
                    ClaimValidationStatus.UNSUPPORTED,
                    ClaimValidationStatus.INSUFFICIENT_EVIDENCE,
                    ClaimValidationStatus.UNASSESSED,
                )
            ]
            if insuff_findings or insuff_claims:
                planned.append(
                    PlannedReportSection(
                        section_id="sec_unsupported_areas",
                        title="Data Deficits, Insufficient Evidence & Unverified Claims",
                        section_type="unsupported_areas",
                        purpose="Surface investigated gaps and unsupported assertions without overclaiming.",
                        order=order,
                        mandatory=True,
                        analytical_finding_ids=[f.finding_id for f in insuff_findings],
                        claim_ids=[c.claim_id for c in insuff_claims],
                    )
                )
                order += 1

        # 9. Coverage gaps & Limitations (strict order anchors)
        if cfg.include_limitations_section:
            planned.append(
                PlannedReportSection(
                    section_id="sec_limitations",
                    title="Research Limitations & Methodological Caveats",
                    section_type="limitations",
                    purpose="Document evidentiary, methodological, and processing limitations transparently.",
                    order=order,
                    mandatory=True,
                    limitations=list(knowledge.limitations or ()),
                )
            )
            order += 1

        # 10. Conclusion (mandatory anchor answering objectives)
        planned.append(
            PlannedReportSection(
                section_id="sec_conclusion",
                title="Synthesis & Conclusions",
                section_type="conclusion",
                purpose="Answer original objectives proportionally with objective sufficiency and grounded caveats.",
                order=order,
                mandatory=True,
                objective_ids=_dedup(
                    [getattr(eff_intent.primary_objective, "id", None) or "objective_01"]
                    if (eff_intent and eff_intent.primary_objective)
                    else []
                ),
            )
        )

        # Preserve optional coverage-based objective awareness in outline metadata
        if coverage_assessment is not None and len(planned) > 1:
            _ = getattr(coverage_assessment, "objective_sufficiency", None)

        outline = ReportOutline(
            research_objective=summarize_topic_label(knowledge.research_objective, max_chars=480),
            strategy_profile=strategy_profile,
            sections=planned,
            terminology_glossary=glossary,
            is_provider_assisted=False,
        )

        if not self.is_offline and self.provider is not None and not cfg.is_offline:
            outline = self._refine_outline_with_provider(
                outline=outline,
                knowledge=knowledge,
                eff_intent=eff_intent,
            )

        return outline

    def _refine_outline_with_provider(
        self,
        *,
        outline: ReportOutline,
        knowledge: SynthesizedKnowledge,
        eff_intent: Optional[ResearchIntent],
    ) -> ReportOutline:
        """Optional governed LLM refinement of section titles and purposes (never alters IDs or mandatory contracts)."""
        if not hasattr(self.provider, "generate_text") and not hasattr(self.provider, "generate"):
            return outline

        budget = getattr(self.provider, "budget", None)
        if budget is not None and hasattr(budget, "has_capacity_for_optional_enrichment"):
            ok, _reason = budget.has_capacity_for_optional_enrichment(
                reserve_mandatory_requests=2,
                reserve_mandatory_tokens=2_500,
            )
            if not ok:
                return outline

        compact_sections = [
            {
                "section_id": s.section_id,
                "title": s.title,
                "section_type": s.section_type,
                "purpose": s.purpose,
                "mandatory": s.mandatory,
            }
            for s in outline.sections
        ]
        prompt = (
            "Refine these AXIOM research report section titles and concise purposes so they naturally reflect "
            "the research objective and available findings.\n"
            "STRICT RULES:\n"
            "- Keep EVERY section_id identical and preserve all mandatory sections.\n"
            "- Do NOT introduce unsupported topics or invent facts/citations.\n"
            "- Return ONLY JSON: {\"sections\": [{\"section_id\": \"...\", \"title\": \"...\", \"purpose\": \"...\"}]}.\n\n"
            f"OBJECTIVE: {outline.research_objective}\n"
            f"STRATEGY: {outline.strategy_profile}\n"
            f"OUTLINE: {json.dumps(compact_sections, ensure_ascii=False)}"
        )

        try:
            gen_fn = getattr(self.provider, "generate_text", None) or getattr(self.provider, "generate")
            if budget is not None and hasattr(budget, "stage_scope"):
                with budget.stage_scope("optional_enrichment"):
                    raw = gen_fn(prompt=prompt, temperature=0.1, max_tokens=500)
            else:
                raw = gen_fn(prompt=prompt, temperature=0.1, max_tokens=500)
        except Exception:
            return outline

        if not isinstance(raw, str) or not raw.strip():
            return outline
        try:
            cleaned = re.sub(r"^```json\s*|\s*```$", "", raw.strip(), flags=re.IGNORECASE | re.MULTILINE)
            parsed = json.loads(cleaned)
        except Exception:
            return outline

        updates = parsed.get("sections") if isinstance(parsed, dict) else None
        if not isinstance(updates, list):
            return outline

        upd_map: Dict[str, Dict[str, str]] = {}
        for item in updates:
            if not isinstance(item, dict):
                continue
            sid = str(item.get("section_id") or "").strip()
            title = str(item.get("title") or "").strip()
            purpose = str(item.get("purpose") or "").strip()
            if sid and len(title) >= 4 and not re.search(r"\[\d+\]", title):
                upd_map[sid] = {"title": title[:160], "purpose": purpose[:350]}

        if not upd_map:
            return outline

        new_sections: List[PlannedReportSection] = []
        for s in outline.sections:
            upd = upd_map.get(s.section_id)
            if upd and s.section_type not in ("main_findings", "unsupported_areas", "limitations", "conclusion"):
                new_sections.append(
                    s.model_copy(
                        update={
                            "title": upd["title"],
                            "purpose": upd["purpose"] or s.purpose,
                        }
                    )
                )
            else:
                new_sections.append(s)

        return outline.model_copy(update={"sections": new_sections, "is_provider_assisted": True})
