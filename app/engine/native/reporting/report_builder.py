"""AXIOM Native Report Builder.

Orchestrates evidence-grounded research report construction, citation resolution,
multi-perspective section composition, and validation across offline and provider-assisted modes.
"""

import asyncio
from datetime import datetime, timezone
import json
import logging
import re
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple, Union
import uuid

from app.engine.native.evidence.models import EvidencePassage
from app.engine.native.evidence.quality_assessor import NativeEvidenceQualityAssessor
from app.engine.native.orchestrator.context_assembly import assemble_summary_grounding_context
from app.engine.native.orchestrator.exceptions import (
    OrchestratorCancellationError,
    OrchestratorTimeoutError,
)
from app.engine.native.orchestrator.resource_budget import GovernedLLMProvider, record_provider_degradation
from app.engine.native.planning.models import ResearchPlan
from app.engine.native.reporting.citation_renderer import NativeCitationRenderer
from app.engine.native.reporting.models import (
    ReportCancelledError,
    ReportError,
    ReportExecutionError,
    ReportGenerationConfig,
    ReportMetadata,
    ReportSection,
    ReportTimeoutError,
    ReportValidationError,
    ResearchReport,
)
from app.engine.native.reporting.outline_planner import NativeReportOutlinePlanner
from app.engine.native.reporting.report_reviser import NativeReportReviser
from app.engine.native.reporting.report_validator import NativeReportValidator
from app.engine.native.reporting.section_generator import NativeSectionGenerator
from app.engine.native.synthesis.models import (
    AtomicClaim,
    ClaimValidationStatus,
    SynthesizedKnowledge,
)
from app.engine.native.topic_utils import build_prompt_topic_brief, summarize_topic_label

logger = logging.getLogger("axiom.engine.native.reporting.report_builder")


def _build_mock_mode_notice(local_retrieval_mode: Optional[str]) -> str:
    """Build accurate, non-misleading disclosure copy for Mock Mode reports."""
    if local_retrieval_mode == "lexical_bm25":
        retrieval_desc = (
            "Local document retrieval used deterministic lexical matching rather than semantic vector embeddings."
        )
    else:
        retrieval_desc = (
            "Semantic vector embeddings are disabled in Mock Mode."
        )
    return (
        "This report was generated in Mock Mode. While the real local job queue, event stream, report builder, "
        "and artifact storage executed normally, external web search and live LLM generation were bypassed, and "
        f"{retrieval_desc} Treat these results as local workflow and retrieval-path validation rather than "
        "production-quality semantic research."
    )


def _build_evidence_diagnostics(
    *,
    passages_count: int,
    claims_count: int,
    is_offline: bool,
    supported_or_contested_claims_count: Optional[int] = None,
    supported_claims_count: Optional[int] = None,
    partially_supported_claims_count: Optional[int] = None,
    contested_claims_count: Optional[int] = None,
    unsubstantiated_claims_count: Optional[int] = None,
    raw_diagnostics: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Assemble structured evidence availability diagnostics for zero- and non-zero-evidence reports."""
    base = dict(raw_diagnostics or {})
    project_doc_count = base.get("project_document_count")
    project_indexed_count = base.get("project_indexed_document_count")
    mock_mode_enabled = bool(base.get("mock_mode_enabled", False))
    effective_offline = bool(base.get("is_offline", is_offline))
    local_retrieval_mode = base.get("local_retrieval_mode")
    source_mode = base.get("source_mode", "hybrid")
    source_availability = base.get("source_availability") if isinstance(base.get("source_availability"), dict) else {}
    rejected_low_rel = int(base.get("rejected_low_relevance_count") or 0)
    min_rel_threshold = base.get("min_relevance_threshold")

    mock_mode_notice = _build_mock_mode_notice(local_retrieval_mode) if mock_mode_enabled else None

    is_zero_evidence = passages_count == 0 and claims_count == 0
    partial_count = int(partially_supported_claims_count or 0)
    sup_count = int(supported_claims_count or 0)
    cont_count = int(contested_claims_count or 0)

    if supported_or_contested_claims_count is not None:
        has_substantive_claims = (supported_or_contested_claims_count > 0) or (partial_count > 0)
    elif partially_supported_claims_count is not None or supported_claims_count is not None or contested_claims_count is not None:
        has_substantive_claims = (sup_count + partial_count + cont_count) > 0
    else:
        has_substantive_claims = claims_count > 0

    if passages_count > 0 and has_substantive_claims:
        evidence_status = "mock_mode_lexical" if mock_mode_enabled else "sufficient"
        availability_notes = []
        if source_availability.get("internet") not in (None, "retrieved", "excluded_by_source_mode"):
            availability_notes.append(f"Internet evidence status: {source_availability['internet']}.")
        if source_availability.get("knowledge_base") == "no_eligible_or_relevant_evidence":
            availability_notes.append("No eligible or relevant local document evidence was retrieved.")
        return {
            "is_zero_evidence": False,
            "evidence_status": evidence_status,
            "passages_count": passages_count,
            "claims_count": claims_count,
            "supported_claims_count": sup_count,
            "partially_supported_claims_count": partial_count,
            "contested_claims_count": cont_count,
            "unsubstantiated_claims_count": int(unsubstantiated_claims_count or 0),
            "partial_corroboration_only": (sup_count == 0 and cont_count == 0 and partial_count > 0),
            "project_document_count": project_doc_count,
            "project_indexed_document_count": project_indexed_count,
            "mock_mode_enabled": mock_mode_enabled,
            "is_offline": effective_offline,
            "local_retrieval_mode": local_retrieval_mode,
            "rejected_low_relevance_count": rejected_low_rel,
            "min_relevance_threshold": min_rel_threshold,
            "mock_mode_notice": mock_mode_notice,
            "source_mode": source_mode,
            "source_availability": source_availability,
            "reasons": availability_notes,
            "remediation": [],
        }

    reasons: List[str] = []
    if source_mode != "internet" and project_indexed_count == 0:
        if project_doc_count == 0:
            reasons.append("No documents are associated with the selected target project.")
        else:
            reasons.append("No completed indexed documents are available in the selected target project.")
    if passages_count == 0 and source_mode != "internet":
        if rejected_low_rel > 0:
            reasons.append(
                f"Retrieved candidate passages ({rejected_low_rel}) fell below the minimum relevance threshold and were excluded."
            )
        else:
            reasons.append("Local knowledge-base retrieval returned zero usable evidence passages.")
    elif not has_substantive_claims:
        reasons.append("Retrieved passages did not yield substantiated claims for the research objective.")
    if source_mode != "knowledge_base" and mock_mode_enabled:
        reasons.append("External web retrieval was unavailable because Mock Mode (STORM_MOCK_ENGINE) is enabled.")
    elif source_mode != "knowledge_base" and effective_offline:
        reasons.append("External web retrieval was unavailable because offline execution mode is active.")
    web_status = source_availability.get("internet")
    if web_status and web_status not in ("retrieved", "excluded_by_source_mode"):
        reasons.append(f"Public internet evidence was not available ({web_status}).")
    remediation = []
    if source_mode != "internet":
        remediation.append(
            "Upload and wait for document indexing to complete under the target project, or launch research against a project that owns the indexed documents."
        )
    if source_mode != "knowledge_base" and (mock_mode_enabled or effective_offline):
        remediation.append(
            "Disable Mock Mode and configure external search/LLM providers only if external web retrieval is intended."
        )

    return {
        "is_zero_evidence": is_zero_evidence,
        "evidence_status": "insufficient_evidence",
        "passages_count": passages_count,
        "claims_count": claims_count,
        "supported_claims_count": sup_count,
        "partially_supported_claims_count": partial_count,
        "contested_claims_count": cont_count,
        "unsubstantiated_claims_count": int(unsubstantiated_claims_count or 0),
        "project_document_count": project_doc_count,
        "project_indexed_document_count": project_indexed_count,
        "mock_mode_enabled": mock_mode_enabled,
        "is_offline": effective_offline,
        "local_retrieval_mode": local_retrieval_mode,
        "rejected_low_relevance_count": rejected_low_rel,
        "min_relevance_threshold": min_rel_threshold,
        "source_mode": source_mode,
        "source_availability": source_availability,
        "mock_mode_notice": mock_mode_notice,
        "reasons": reasons,
        "remediation": remediation,
    }


class NativeReportBuilder:
    """Orchestrates comprehensive native research report construction."""

    def __init__(
        self,
        config: Optional[ReportGenerationConfig] = None,
        provider: Optional[Any] = None,
        is_offline: bool = True,
    ) -> None:
        """Initialize the native report builder.

        Args:
            config: Optional ReportGenerationConfig specifying citation styles and bounds.
            provider: Optional LLM provider instance for provider-assisted polishing.
            is_offline: If True, executes in strict deterministic offline mode with zero network calls.
        """
        self.config = config or ReportGenerationConfig()
        self.provider = provider
        self.is_offline = is_offline
        self.citation_renderer = NativeCitationRenderer(citation_style=self.config.citation_style)
        self.section_generator = NativeSectionGenerator(
            citation_renderer=self.citation_renderer,
            config=self.config,
        )
        self.outline_planner = NativeReportOutlinePlanner(
            provider=provider,
            is_offline=is_offline,
        )
        self.reviser = NativeReportReviser(
            provider=provider,
            is_offline=is_offline,
        )
        self.validator = NativeReportValidator(config=self.config)

    def _is_provider_ready(self) -> bool:
        """Check if an upstream LLM provider is available and configured."""
        if self.is_offline or self.provider is None:
            return False
        return bool(getattr(self.provider, "is_configured", False))

    def _check_cancellation(self, token: Optional[Callable[[], bool]]) -> None:
        if token is not None and token():
            raise ReportCancelledError("Report generation aborted via cancellation token.")

    def _render_draft_markdown(
        self,
        title: str,
        abstract: str,
        executive_summary: str,
        methodology: str,
        sections: Sequence[ReportSection],
        citations: Sequence[Any],
        mock_mode_notice: Optional[str] = None,
    ) -> str:
        """Render initial unpolished draft article into standard GitHub Flavored Markdown."""
        parts: List[str] = []

        # Title
        parts.append(f"# {title} [Draft]\n")

        # Working Draft Header Callout
        parts.append(
            "> **Working Draft**: Initial evidential compilation prior to narrative polishing.\n"
        )

        # Conditional Mock Mode Validation Notice (omitted in production mode)
        if mock_mode_notice:
            parts.append(f"> **Mock Mode Notice**: {mock_mode_notice}\n")

        # Draft Executive Summary Callout
        if executive_summary:
            parts.append(f"> **Draft Executive Summary**: {executive_summary}\n")

        # Draft Abstract
        if abstract:
            parts.append("## Abstract (Draft)\n")
            parts.append(f"{abstract}\n")

        # Methodology
        if methodology:
            parts.append("## Research Methodology & Evidential Basis\n")
            parts.append(f"{methodology}\n")

        # Sections
        for sec in sections:
            hashes = "#" * sec.level
            parts.append(f"{hashes} {sec.title}\n")

            for p in sec.paragraphs:
                parts.append(f"{p.text}\n")

            for sub in sec.subsections:
                sub_hashes = "#" * sub.level
                parts.append(f"{sub_hashes} {sub.title}\n")
                for sub_p in sub.paragraphs:
                    parts.append(f"{sub_p.text}\n")

        # References Section
        if citations:
            parts.append("## References\n")
            for c in sorted(citations, key=lambda x: getattr(x, "citation_number", 0)):
                if hasattr(c, "format_reference"):
                    parts.append(f"{c.format_reference()}\n")
                else:
                    parts.append(
                        f"[{getattr(c, 'citation_number', 1)}] {getattr(c, 'title', 'Untitled Source')}\n"
                    )

        return "\n".join(parts)

    # -----------------------------------------------------------------------
    # Synchronous Report Construction
    # -----------------------------------------------------------------------

    def build_report(
        self,
        knowledge: SynthesizedKnowledge,
        passages: Optional[Sequence[EvidencePassage]] = None,
        plan: Optional[ResearchPlan] = None,
        cancellation_token: Optional[Callable[[], bool]] = None,
        timeout: Optional[float] = None,
        gap_backfilling: Optional[Any] = None,
        evidence_diagnostics: Optional[Dict[str, Any]] = None,
        coverage_assessment: Optional[Any] = None,
    ) -> ResearchReport:
        """Construct a complete, evidence-grounded ResearchReport synchronously.

        Args:
            knowledge: Phase E5 SynthesizedKnowledge containing validated claims and links.
            passages: Optional sequence of EvidencePassages for complete bibliographic metadata.
            plan: Optional parent ResearchPlan for context and unresolved questions.
            cancellation_token: Optional callable returning True to abort generation.
            timeout: Optional execution timeout in seconds.

        Returns:
            Fully assembled, validated ResearchReport instance.
        """
        start_time = time.monotonic()
        self._check_cancellation(cancellation_token)

        # Reset citation renderer state for clean run
        self.citation_renderer.clear()

        # Build passage lookup
        passage_map = {p.evidence_id: p for p in passages} if passages else {}
        known_evidence_ids = set(passage_map.keys())
        usable_passage_count = sum(
            1 for p in passage_map.values() if getattr(p, "text", None) and str(p.text).strip()
        )
        supported_claims_count = sum(
            1 for c in knowledge.claims if c.validation_status == ClaimValidationStatus.SUPPORTED
        )
        partially_supported_claims_count = sum(
            1 for c in knowledge.claims if c.validation_status == ClaimValidationStatus.PARTIALLY_SUPPORTED
        )
        contested_claims_count = sum(
            1 for c in knowledge.claims if c.validation_status == ClaimValidationStatus.CONTESTED
        )
        unsubstantiated_claims_count = sum(
            1
            for c in knowledge.claims
            if c.validation_status
            in (
                ClaimValidationStatus.UNSUPPORTED,
                ClaimValidationStatus.INSUFFICIENT_EVIDENCE,
                ClaimValidationStatus.UNASSESSED,
            )
        )
        diagnostics = _build_evidence_diagnostics(
            passages_count=usable_passage_count,
            claims_count=len(knowledge.claims),
            is_offline=self.is_offline,
            supported_or_contested_claims_count=supported_claims_count + contested_claims_count,
            supported_claims_count=supported_claims_count,
            partially_supported_claims_count=partially_supported_claims_count,
            contested_claims_count=contested_claims_count,
            unsubstantiated_claims_count=unsubstantiated_claims_count,
            raw_diagnostics=evidence_diagnostics,
        )

        # Edge case: Empty knowledge and zero passages
        if not knowledge.claims and not knowledge.sections:
            logger.info("Building report from empty synthesized knowledge.")
            reasons = diagnostics.get("reasons", [])
            remediation = diagnostics.get("remediation", [])
            reasons_md = " ".join(reasons) if reasons else "No retrieval evidence passages processed."
            remediation_md = " ".join(remediation)
            empty_audit: Dict[str, Any] = {
                "execution_duration_seconds": round(time.monotonic() - start_time, 3),
                "is_offline": self.is_offline,
                "citation_style": self.config.citation_style,
                "evidence_diagnostics": diagnostics,
            }
            if gap_backfilling is not None:
                empty_audit["gap_backfilling"] = gap_backfilling.model_dump(mode="json") if hasattr(gap_backfilling, "model_dump") else gap_backfilling
            empty_warnings = [
                "Empty evidence collection: insufficient evidence available to produce substantiated findings.",
            ]
            empty_limitations = list(
                dict.fromkeys(
                    list(knowledge.limitations)
                    + reasons
                )
            )
            meta = ReportMetadata(
                research_plan_id=knowledge.research_plan_id,
                knowledge_id=knowledge.knowledge_id,
                topic=knowledge.research_objective,
                research_objective=knowledge.research_objective,
                overall_confidence=0.0,
                generation_mode="deterministic_offline",
                warnings=empty_warnings,
                limitations=empty_limitations,
                audit_metadata=empty_audit,
            )
            topic_label = summarize_topic_label(knowledge.research_objective)
            empty_title = f"Research Report (Insufficient Evidence): {topic_label}"
            empty_exec = (
                "Research execution completed, but insufficient evidence was available to produce "
                "substantiated findings. Empty evidence collection; no findings or citations were generated."
            )
            empty_abs = (
                "Research execution completed without runtime failure, but zero evidence passages and zero "
                "validated empirical claims were available for synthesis. No conclusions or citations have been "
                "fabricated."
            )
            empty_meth = (
                f"Evidential Status: Insufficient evidence (0 passages retrieved, 0 claims synthesized). "
                f"Observed causes: {reasons_md} "
                f"Next steps: {remediation_md}"
            ).strip()
            empty_draft = self._render_draft_markdown(
                title=empty_title,
                abstract=empty_abs,
                executive_summary=empty_exec,
                methodology=empty_meth,
                sections=[],
                citations=[],
                mock_mode_notice=diagnostics.get("mock_mode_notice"),
            )
            return ResearchReport(
                title=empty_title,
                abstract=empty_abs,
                executive_summary=empty_exec,
                methodology=empty_meth,
                sections=[],
                citations=[],
                metadata=meta,
                draft_article=empty_draft,
            )

        self._check_cancellation(cancellation_token)
        if timeout is not None and (time.monotonic() - start_time) > timeout:
            raise ReportTimeoutError(f"Report generation exceeded timeout of {timeout}s.")

        # 1. Evidence-informed Outline Planning & Section Generation
        outline = self.outline_planner.build_outline(
            knowledge=knowledge,
            plan=plan,
            coverage_assessment=coverage_assessment,
            config=self.config,
        )
        title, abstract, exec_summary, methodology, sections = self.section_generator.generate_all_sections(
            knowledge=knowledge,
            passage_map=passage_map,
            plan=plan,
            outline=outline,
            coverage_assessment=coverage_assessment,
        )

        self._check_cancellation(cancellation_token)
        if timeout is not None and (time.monotonic() - start_time) > timeout:
            raise ReportTimeoutError(f"Report generation exceeded timeout of {timeout}s.")

        # Capture unpolished initial draft article markdown prior to provider composition/polishing
        draft_citations = self.citation_renderer.get_all_citations()
        draft_article_md = self._render_draft_markdown(
            title=title,
            abstract=abstract,
            executive_summary=exec_summary,
            methodology=methodology,
            sections=sections,
            citations=draft_citations,
            mock_mode_notice=diagnostics.get("mock_mode_notice"),
        )

        # 2. Provider-assisted bounded analytical composition (mandatory tier) + optional polishing
        generation_mode = "deterministic_offline"
        section_provider_applied = False
        polishing_degradation: Optional[str] = None
        if self._is_provider_ready():
            try:
                sections, section_provider_applied = self.section_generator.compose_sections_with_provider(
                    knowledge=knowledge,
                    passages=passage_map,
                    sections=sections,
                    provider=self.provider,
                    outline=outline,
                    cancellation_token=cancellation_token,
                )
                if section_provider_applied:
                    generation_mode = "provider_assisted"
            except (ReportCancelledError, ReportTimeoutError, OrchestratorCancellationError, OrchestratorTimeoutError):
                raise
            except Exception as sec_exc:
                polishing_degradation = getattr(sec_exc, "reason_code", None) or type(sec_exc).__name__
                logger.warning("Provider section composition degraded (%s); keeping deterministic sections.", sec_exc)

            should_polish = True
            if isinstance(self.provider, GovernedLLMProvider):
                ok_opt, opt_reason = self.provider.budget.has_capacity_for_optional_enrichment(
                    reserve_mandatory_requests=3,
                    reserve_mandatory_tokens=4000,
                )
                if not ok_opt:
                    should_polish = False
                    polishing_degradation = polishing_degradation or opt_reason

            if should_polish:
                grounding_ctx = assemble_summary_grounding_context(
                    objective=knowledge.research_objective,
                    knowledge=knowledge,
                    sections=sections,
                    intent=getattr(plan, "intent", None) if plan is not None else None,
                    coverage_assessment=coverage_assessment,
                )
                try:
                    exec_summary, abstract = self._polish_via_provider(
                        topic=knowledge.research_objective,
                        exec_summary=exec_summary,
                        abstract=abstract,
                        grounding_context=grounding_ctx,
                        cancellation_token=cancellation_token,
                        start_time=start_time,
                        timeout=timeout,
                    )
                    generation_mode = "provider_assisted"
                except (ReportCancelledError, ReportTimeoutError, OrchestratorCancellationError, OrchestratorTimeoutError):
                    raise
                except Exception as exc:
                    polishing_degradation = getattr(exc, "reason_code", None) or type(exc).__name__
                    logger.warning(
                        "Provider report polishing failed (%s); retaining deterministic offline output.",
                        exc,
                    )

        # 3. Retrieve registered citations
        citations = self.citation_renderer.get_all_citations()

        # 4. Compile metadata metrics
        word_count = sum(len(p.text.split()) for s in sections for p in s.paragraphs)
        supported_count = sum(1 for c in knowledge.claims if c.validation_status == ClaimValidationStatus.SUPPORTED)
        contested_count = sum(1 for c in knowledge.claims if c.validation_status == ClaimValidationStatus.CONTESTED)
        unsupported_count = sum(1 for c in knowledge.claims if c.validation_status == ClaimValidationStatus.UNSUPPORTED)

        warnings = list(knowledge.warnings)
        if len(sections) > self.config.max_sections:
            warnings.append(f"Report sections exceeded budget ({len(sections)} > {self.config.max_sections}).")

        limitations = list(knowledge.limitations)
        if diagnostics.get("mock_mode_notice") and diagnostics["mock_mode_notice"] not in limitations:
            limitations.insert(0, diagnostics["mock_mode_notice"])

        report_provenance: Dict[str, Any] = {
            "report_polishing_mode": generation_mode,
            "report_polishing_degradation": polishing_degradation,
            "section_composition_provider_assisted": section_provider_applied,
            "report_outline_id": outline.outline_id,
            "report_outline_strategy": outline.strategy_profile,
            "report_outline_sections": [s.section_id for s in outline.sections],
            "analytical_findings_count": len(getattr(knowledge, "analytical_findings", ()) or ()),
            "calculations_count": len(getattr(knowledge, "calculations", ()) or ()),
            "knowledge_provenance": knowledge.synthesis_metadata.get("execution_provenance") if isinstance(knowledge.synthesis_metadata, dict) else None,
        }
        if isinstance(self.provider, GovernedLLMProvider):
            report_provenance["resource_accounting"] = self.provider.budget.to_summary_dict()

        metadata = ReportMetadata(
            research_plan_id=knowledge.research_plan_id,
            knowledge_id=knowledge.knowledge_id,
            topic=knowledge.research_objective,
            research_objective=knowledge.research_objective,
            overall_confidence=knowledge.overall_confidence,
            generation_mode=generation_mode,
            total_claims_count=len(knowledge.claims),
            supported_claims_count=supported_count,
            contested_claims_count=contested_count,
            unsupported_claims_count=unsupported_count,
            total_sources_count=len(citations),
            word_count=word_count,
            warnings=warnings,
            limitations=limitations,
            audit_metadata={
                "execution_duration_seconds": round(time.monotonic() - start_time, 3),
                "is_offline": self.is_offline,
                "citation_style": self.config.citation_style,
                "evidence_diagnostics": diagnostics,
                "execution_provenance": report_provenance,
            },
        )

        report = ResearchReport(
            title=title,
            abstract=abstract,
            executive_summary=exec_summary,
            methodology=methodology,
            sections=sections,
            citations=citations,
            metadata=metadata,
            draft_article=draft_article_md,
        )

        # 5. Validate final report
        validation_res = self.validator.validate_report(
            report=report,
            knowledge=knowledge,
            known_evidence_ids=known_evidence_ids,
        )
        if not validation_res.is_valid:
            logger.error("Generated report failed integrity validation: %s", validation_res.errors)
            raise ReportValidationError(
                f"Report integrity validation failed: {'; '.join(validation_res.errors)}",
                extra={"errors": validation_res.errors, "warnings": validation_res.warnings},
            )

        # 6. Derive Redundancy Clusters lightly (avoid duplicate full E9-A pass)
        assessor = NativeEvidenceQualityAssessor()
        evidence_passages = passages or []
        eqa_duplicate_clusters: Dict[str, List[str]] = {}
        if evidence_passages:
            try:
                _red_map, dup_of_map, _cs_map, _corr_map = assessor.analyze_redundancy_and_corroboration(
                    evidence_passages
                )
                for eid, canon_id in dup_of_map.items():
                    if canon_id:
                        eqa_duplicate_clusters.setdefault(canon_id, []).append(eid)
            except Exception as dup_err:
                logger.warning("Redundancy pre-analysis failed non-fatally: %s", dup_err)

        # 7. Phase E9-B Semantic Verification & Bounded Targeted Correction + Post-Correction Reverification
        verification_summary = None
        try:
            from app.engine.native.verification.report_verifier import compute_report_content_hash
            from app.engine.native.verification.verifier import NativeSemanticClaimVerifier

            verifier = NativeSemanticClaimVerifier(
                provider=self.provider,
                is_offline=self.is_offline,
            )
            verification_summary = verifier.verify_report(
                report=report,
                knowledge=knowledge,
                passages=evidence_passages,
                duplicate_clusters=eqa_duplicate_clusters or None,
                plan=plan,
                coverage_assessment=coverage_assessment,
                cancellation_token=cancellation_token,
            )

            # Execute bounded targeted report correction and mandatory post-correction reverification
            revised_report, verification_summary = self.reviser.revise_if_needed(
                report=report,
                verification_summary=verification_summary,
                verifier=verifier,
                knowledge=knowledge,
                passages=evidence_passages,
                plan=plan,
                coverage_assessment=coverage_assessment,
                cancellation_token=cancellation_token,
                start_time=start_time,
                timeout=timeout,
            )
            if revised_report != report:
                post_val = self.validator.validate_report(
                    report=revised_report,
                    knowledge=knowledge,
                    known_evidence_ids=known_evidence_ids,
                )
                if post_val.is_valid:
                    report = revised_report
                else:
                    logger.warning("Targeted report revision rejected by structural validator: %s", post_val.errors)
                    rev_meta = dict(verification_summary.revision_summary or {})
                    rev_meta["structural_gate_rejected"] = post_val.errors
                    verification_summary = verifier.verify_report(
                        report=report,
                        knowledge=knowledge,
                        passages=evidence_passages,
                        duplicate_clusters=eqa_duplicate_clusters or None,
                        plan=plan,
                        coverage_assessment=coverage_assessment,
                        cancellation_token=cancellation_token,
                        revision_summary=rev_meta,
                    )

            updated_audit = dict(report.metadata.audit_metadata)
            updated_audit["claim_verification"] = verification_summary.model_dump(mode="json")
            updated_audit["report_content_hash"] = verification_summary.report_content_hash or compute_report_content_hash(report)
            updated_exec_prov = dict(updated_audit.get("execution_provenance") or {})
            updated_exec_prov["verification_mode"] = verification_summary.verification_mode
            updated_exec_prov["verification_methods_executed"] = list(verification_summary.verification_methods_executed)
            updated_exec_prov["verification_sufficiency_outcome"] = verification_summary.verification_sufficiency_outcome
            if isinstance(self.provider, GovernedLLMProvider):
                updated_exec_prov["resource_accounting"] = self.provider.budget.to_summary_dict()
            updated_audit["execution_provenance"] = updated_exec_prov
            updated_metadata = report.metadata.model_copy(update={"audit_metadata": updated_audit})
            report = report.model_copy(update={"metadata": updated_metadata})
        except (ReportCancelledError, ReportTimeoutError, OrchestratorCancellationError, OrchestratorTimeoutError):
            raise
        except Exception as scv_err:
            logger.warning("Semantic claim verification encountered non-fatal error: %s", scv_err)
            updated_audit = dict(report.metadata.audit_metadata)
            updated_exec_prov = dict(updated_audit.get("execution_provenance") or {})
            updated_exec_prov["verification_sufficiency_outcome"] = "verification_incomplete"
            updated_audit["execution_provenance"] = updated_exec_prov
            report = report.model_copy(update={"metadata": report.metadata.model_copy(update={"audit_metadata": updated_audit})})

        # 8. Final Evidence Quality Assessment (Phase E9-A on accepted/revised report)
        try:
            quality_assessment = assessor.assess(
                passages=evidence_passages,
                knowledge=knowledge,
                report=report,
                claim_verification=verification_summary,
            )
            updated_audit = dict(report.metadata.audit_metadata)
            updated_audit["evidence_quality_assessment"] = quality_assessment.model_dump(mode="json")
            updated_metadata = report.metadata.model_copy(update={"audit_metadata": updated_audit})
            report = report.model_copy(update={"metadata": updated_metadata})
        except Exception as eqa_err:
            logger.warning("Evidence quality assessment encountered non-fatal error: %s", eqa_err)

        # 9. Final Research Coverage, Perspective Diversity & Gap Detection (Phase E9-C)
        try:
            from app.engine.native.coverage.assessor import NativeCoverageAssessor
            from app.engine.native.verification.report_verifier import compute_report_content_hash as _hash_final

            coverage_assessor = NativeCoverageAssessor(
                provider=self.provider,
                is_offline=self.is_offline,
            )
            coverage_summary = coverage_assessor.assess(
                report=report,
                knowledge=knowledge,
                passages=evidence_passages,
                plan=plan,
                quality_assessment=report.metadata.audit_metadata.get("evidence_quality_assessment"),
                claim_verification=report.metadata.audit_metadata.get("claim_verification"),
            )
            updated_audit = dict(report.metadata.audit_metadata)
            updated_audit["coverage_assessment"] = coverage_summary.model_dump(mode="json")

            updated_sections = list(report.sections)
            gap_section = self.section_generator.generate_coverage_gaps_section(
                coverage_summary=coverage_summary,
                knowledge=knowledge,
            )
            if gap_section is not None:
                insert_idx = next(
                    (
                        idx
                        for idx, s in enumerate(updated_sections)
                        if s.section_type in ("limitations", "conclusion")
                    ),
                    len(updated_sections),
                )
                updated_sections.insert(insert_idx, gap_section)

            new_word_count = sum(len(p.text.split()) for s in updated_sections for p in s.paragraphs)
            # Preserve the original draft_article snapshot from Stage 4; do not mutate it
            # when post-verification coverage sections are inserted into final polished sections.
            candidate_final = report.model_copy(
                update={
                    "sections": updated_sections,
                }
            )
            final_hash = _hash_final(candidate_final)
            updated_audit["report_content_hash"] = final_hash

            if gap_section is not None:
                if isinstance(updated_audit.get("claim_verification"), dict) and verification_summary is not None:
                    # Verify only the newly appended gap section deterministically without consuming extra
                    # provider budget or erasing Stage 7 provider-assisted verification records.
                    try:
                        from collections import Counter as _Counter
                        from app.engine.native.verification.verifier import NativeSemanticClaimVerifier as _GapVerifier

                        det_gap_summary = _GapVerifier(provider=None, is_offline=True).verify_report(
                            report=candidate_final,
                            knowledge=knowledge,
                            passages=evidence_passages,
                            duplicate_clusters=eqa_duplicate_clusters or None,
                            plan=plan,
                            coverage_assessment=coverage_summary,
                            cancellation_token=cancellation_token,
                        )
                        gap_recs = [
                            r for r in det_gap_summary.statement_records if r.section_id == gap_section.section_id
                        ]
                        merged_stmts = [
                            r for r in verification_summary.statement_records if r.section_id != gap_section.section_id
                        ] + gap_recs
                        stmt_counts = _Counter(s.outcome for s in merged_stmts)
                        cited_or_subst = [
                            s for s in merged_stmts
                            if s.outcome != "not_applicable"
                            and (s.supporting_evidence_ids or s.citation_numbers or s.statement_category in ("factual", "numerical", "causal"))
                        ]
                        sem_ver = sum(1 for s in cited_or_subst if s.outcome in ("supported", "partially_supported"))
                        sem_score = round(sem_ver / float(len(cited_or_subst)), 4) if cited_or_subst else 0.0
                        verification_summary = verification_summary.model_copy(
                            update={
                                "total_statements_assessed": len(merged_stmts),
                                "statement_status_distribution": dict(stmt_counts),
                                "semantic_citation_support_score": sem_score,
                                "statement_records": merged_stmts,
                                "report_content_hash": final_hash,
                            }
                        )
                        updated_audit["claim_verification"] = verification_summary.model_dump(mode="json")
                    except (ReportCancelledError, ReportTimeoutError, OrchestratorCancellationError, OrchestratorTimeoutError):
                        raise
                    except Exception as gap_ver_err:
                        logger.warning("Post-coverage deterministic section verification unavailable: %s", gap_ver_err)
                        updated_audit["unverified_final_additions"] = [gap_section.section_id]
                else:
                    updated_audit["unverified_final_additions"] = [gap_section.section_id]
            updated_metadata = report.metadata.model_copy(
                update={"audit_metadata": updated_audit, "word_count": new_word_count}
            )
            report = candidate_final.model_copy(update={"metadata": updated_metadata})
        except Exception as cov_err:
            logger.warning("Research coverage assessment encountered non-fatal error: %s", cov_err)

        # 9. Attach Autonomous Research Gap Backfilling (Phase E9-D)
        if gap_backfilling is not None:
            try:
                updated_audit = dict(report.metadata.audit_metadata)
                bf_dump = gap_backfilling.model_dump(mode="json") if hasattr(gap_backfilling, "model_dump") else gap_backfilling
                updated_audit["gap_backfilling"] = bf_dump
                updated_metadata = report.metadata.model_copy(update={"audit_metadata": updated_audit})
                report = report.model_copy(update={"metadata": updated_metadata})
            except Exception as bf_err:
                logger.warning("Attaching gap backfilling summary to report metadata failed: %s", bf_err)

        return report

    # -----------------------------------------------------------------------
    # Asynchronous Report Construction
    # -----------------------------------------------------------------------

    async def build_report_async(
        self,
        knowledge: SynthesizedKnowledge,
        passages: Optional[Sequence[EvidencePassage]] = None,
        plan: Optional[ResearchPlan] = None,
        cancellation_token: Optional[Callable[[], bool]] = None,
        timeout: Optional[float] = None,
        gap_backfilling: Optional[Any] = None,
        evidence_diagnostics: Optional[Dict[str, Any]] = None,
        coverage_assessment: Optional[Any] = None,
    ) -> ResearchReport:
        """Construct research report asynchronously with timeout and cancellation support."""
        coro = asyncio.to_thread(
            self.build_report,
            knowledge=knowledge,
            passages=passages,
            plan=plan,
            cancellation_token=cancellation_token,
            timeout=timeout,
            gap_backfilling=gap_backfilling,
            evidence_diagnostics=evidence_diagnostics,
            coverage_assessment=coverage_assessment,
        )
        if timeout is not None:
            try:
                return await asyncio.wait_for(coro, timeout=timeout)
            except asyncio.TimeoutError:
                raise ReportTimeoutError(f"Async report generation exceeded timeout of {timeout}s.")
        return await coro

    # -----------------------------------------------------------------------
    # Provider-Assisted Polishing
    # -----------------------------------------------------------------------

    def _polish_via_provider(
        self,
        topic: str,
        exec_summary: str,
        abstract: str,
        cancellation_token: Optional[Callable[[], bool]],
        start_time: float,
        timeout: Optional[float],
        grounding_context: Optional[Dict[str, Any]] = None,
    ) -> Tuple[str, str]:
        """Polish executive summary and abstract using grounded findings context and upstream LLM provider."""
        self._check_cancellation(cancellation_token)
        if timeout is not None and (time.monotonic() - start_time) > timeout:
            raise ReportTimeoutError(f"Report generation exceeded timeout of {timeout}s.")

        topic_brief = build_prompt_topic_brief(topic)
        ctx_block = (
            f"\nGrounded Findings & Deficit Context:\n{json.dumps(grounding_context, ensure_ascii=False)}\n"
            if grounding_context
            else ""
        )
        prompt = (
            f"Topic: {topic_brief}\n\n"
            f"Draft Executive Summary:\n{exec_summary}\n\n"
            f"Draft Abstract:\n{abstract}\n"
            f"{ctx_block}\n"
            f"Please polish both into clear, objective, professional research text. "
            f"CRITICAL RULES:\n"
            f"1. Do NOT add new facts or alter any numbers, units, or statistics.\n"
            f"2. Preserve all uncertainty, partial-support qualifiers, contradictions, and evidence deficits.\n"
            f"3. Return ONLY a valid JSON object with keys: polished_executive_summary, polished_abstract.\n"
        )
        system_prompt = "You are a professional research editor. Output only valid JSON."

        if isinstance(self.provider, GovernedLLMProvider):
            with self.provider.budget.stage_scope("optional_enrichment"):
                raw = self.provider.generate_text(
                    prompt=prompt,
                    system_prompt=system_prompt,
                    max_tokens=800,
                    temperature=0.1,
                )
        else:
            raw = self.provider.generate_text(
                prompt=prompt,
                system_prompt=system_prompt,
                max_tokens=800,
                temperature=0.1,
            )

        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if not match:
            record_provider_degradation(self.provider, "invalid_provider_response", "report_polishing", "Provider response lacked JSON object.")
            raise ReportExecutionError("Provider response did not contain valid JSON object.")

        try:
            data = json.loads(match.group(0))
        except Exception as exc:
            record_provider_degradation(self.provider, "invalid_provider_response", "report_polishing", str(exc))
            raise ReportExecutionError(f"Failed to parse JSON from provider response: {exc}")
        polished_exec = str(data.get("polished_executive_summary", "")).strip() or exec_summary
        polished_abs = str(data.get("polished_abstract", "")).strip() or abstract
        if not re.search(r"\[\d+\]", exec_summary) and re.search(r"\[\d+\]", polished_exec):
            polished_exec = exec_summary
        if not re.search(r"\[\d+\]", abstract) and re.search(r"\[\d+\]", polished_abs):
            polished_abs = abstract

        return polished_exec, polished_abs
