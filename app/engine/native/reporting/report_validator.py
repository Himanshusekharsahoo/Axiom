"""AXIOM Native Report Validator.

Validates structural completeness, claim grounding, evidence references, citation integrity,
and uncertainty preservation for generated research reports.
"""

from collections import Counter
import logging
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from app.engine.native.reporting.citation_renderer import NativeCitationRenderer
from app.engine.native.reporting.models import (
    ReportGenerationConfig,
    ReportParagraph,
    ReportSection,
    ReportValidationError,
    ReportValidationResult,
    ResearchReport,
)
from app.engine.native.synthesis.models import (
    AtomicClaim,
    ClaimType,
    ClaimValidationStatus,
    SynthesizedKnowledge,
)

logger = logging.getLogger("axiom.engine.native.reporting.report_validator")


class NativeReportValidator:
    """Validates research report structure, evidential grounding, and citation consistency."""

    def __init__(self, config: Optional[ReportGenerationConfig] = None) -> None:
        """Initialize report validator.

        Args:
            config: Optional ReportGenerationConfig for sizing thresholds.
        """
        self.config = config or ReportGenerationConfig()

    def validate_report(
        self,
        report: ResearchReport,
        knowledge: SynthesizedKnowledge,
        known_evidence_ids: Optional[Set[str]] = None,
    ) -> ReportValidationResult:
        """Validate comprehensive integrity of a generated ResearchReport.

        Args:
            report: The generated ResearchReport instance.
            knowledge: The source SynthesizedKnowledge graph.
            known_evidence_ids: Optional set of all known evidence passage IDs.

        Returns:
            ReportValidationResult containing validity flag, error list, and warnings.
        """
        errors: List[str] = []
        warnings: List[str] = list(report.metadata.warnings)

        # 1. Structural Checks
        if not report.title or len(report.title.strip()) < 3:
            errors.append("Report title is missing or too short.")

        if not report.sections and not knowledge.claims:
            # Empty report from empty knowledge is acceptable if recorded with warnings
            warnings.append("Report contains zero body sections due to empty input knowledge.")

        # Determine known pools
        valid_claim_ids = {c.claim_id for c in knowledge.claims}
        valid_finding_ids = {f.finding_id for f in (getattr(knowledge, "analytical_findings", ()) or ())}
        valid_calc_ids = {c.calculation_id for c in (getattr(knowledge, "calculations", ()) or ())}
        valid_evidence_ids: Set[str] = set()

        if known_evidence_ids:
            valid_evidence_ids.update(known_evidence_ids)
        for c in knowledge.claims:
            valid_evidence_ids.update(c.evidence_ids)
            valid_evidence_ids.update(c.supporting_evidence_ids)
            valid_evidence_ids.update(c.opposing_evidence_ids)
        for link in knowledge.evidence_links:
            valid_evidence_ids.add(link.evidence_id)
        for calc in (getattr(knowledge, "calculations", ()) or ()):
            valid_evidence_ids.update(calc.evidence_ids)

        # 2. Section Hierarchy and Uniqueness
        all_section_ids: List[str] = []
        all_paragraph_ids: List[str] = []
        all_paragraphs: List[ReportParagraph] = []

        total_sections = len(report.sections)

        def walk_sections(secs: Sequence[ReportSection]) -> None:
            nonlocal total_sections
            for s in secs:
                all_section_ids.append(s.section_id)
                if len(s.paragraphs) > self.config.max_paragraphs_per_section:
                    warnings.append(
                        f"Section '{s.title}' exceeds paragraph budget ({len(s.paragraphs)} > {self.config.max_paragraphs_per_section})."
                    )
                for p in s.paragraphs:
                    all_paragraph_ids.append(p.paragraph_id)
                    all_paragraphs.append(p)
                if s.subsections:
                    total_sections += len(s.subsections)
                    walk_sections(s.subsections)

        walk_sections(report.sections)

        # Duplicate ID checks
        sec_counts = Counter(all_section_ids)
        dup_secs = [sid for sid, cnt in sec_counts.items() if cnt > 1]
        if dup_secs:
            errors.append(f"Duplicate section IDs found: {dup_secs}")

        p_counts = Counter(all_paragraph_ids)
        dup_ps = [pid for pid, cnt in p_counts.items() if cnt > 1]
        if dup_ps:
            errors.append(f"Duplicate paragraph IDs found: {dup_ps}")

        if total_sections > self.config.max_sections:
            warnings.append(
                f"Report exceeds maximum section count budget ({total_sections} > {self.config.max_sections})."
            )

        # 3. Claim and Evidence Grounding Checks
        missing_claim_ids: Set[str] = set()
        missing_evidence_ids: Set[str] = set()

        for p in all_paragraphs:
            for cid in p.claim_ids:
                if cid not in valid_claim_ids:
                    missing_claim_ids.add(cid)
                    errors.append(
                        f"Paragraph '{p.paragraph_id}' cites unknown claim ID '{cid}' absent from SynthesizedKnowledge."
                    )
            for eid in p.evidence_ids:
                if eid not in valid_evidence_ids:
                    missing_evidence_ids.add(eid)
                    errors.append(
                        f"Paragraph '{p.paragraph_id}' cites unknown evidence ID '{eid}' absent from evidence pool."
                    )
            for fid in getattr(p, "analytical_finding_ids", ()) or ():
                if valid_finding_ids and fid not in valid_finding_ids:
                    errors.append(
                        f"Paragraph '{p.paragraph_id}' cites unknown analytical finding ID '{fid}' absent from SynthesizedKnowledge."
                    )
            for calc_id in getattr(p, "calculation_ids", ()) or ():
                if valid_calc_ids and calc_id not in valid_calc_ids:
                    errors.append(
                        f"Paragraph '{p.paragraph_id}' cites unknown calculation ID '{calc_id}' absent from SynthesizedKnowledge."
                    )

        # 4. Citation and Reference Consistency
        cite_nums = [c.citation_number for c in report.citations]
        dup_cite_nums = [n for n, cnt in Counter(cite_nums).items() if cnt > 1]
        if dup_cite_nums:
            errors.append(f"Duplicate citation numbers registered: {dup_cite_nums}")

        citation_renderer = NativeCitationRenderer(citation_style=self.config.citation_style)
        for c in report.citations:
            citation_renderer._citations_by_num[c.citation_number] = c
            citation_renderer._evidence_to_num[c.evidence_id] = c.citation_number

        c_errors, c_warnings, orphaned, missing_markers = citation_renderer.validate_citation_integrity(
            paragraphs=all_paragraphs,
            known_evidence_ids=valid_evidence_ids,
            known_claim_ids=valid_claim_ids,
        )
        errors.extend(c_errors)
        warnings.extend(c_warnings)

        # 5. Epistemic Integrity Checks (Contested / Hypothesis Preservation)
        contested_claim_ids = {
            c.claim_id for c in knowledge.claims if c.validation_status == ClaimValidationStatus.CONTESTED
        }
        for p in all_paragraphs:
            # If paragraph contains a contested claim, verify opposing evidence was preserved
            for cid in p.claim_ids:
                if cid in contested_claim_ids:
                    claim_obj = knowledge.get_claim(cid)
                    if claim_obj and claim_obj.opposing_evidence_ids:
                        has_opp_evidence = any(eid in p.evidence_ids for eid in claim_obj.opposing_evidence_ids)
                        if not has_opp_evidence:
                            warnings.append(
                                f"Contested claim '{cid}' discussed in paragraph '{p.paragraph_id}' lacks its opposing evidence references."
                            )

        # 6. Required Sections Presence (when claims exist)
        if knowledge.claims:
            sec_types = {s.section_type for s in report.sections}
            if not report.executive_summary:
                errors.append("Report is missing required Executive Summary.")
            if not report.methodology:
                errors.append("Report is missing required Methodology section.")
            if not report.citations and any(p.citation_numbers for p in all_paragraphs):
                errors.append("Report contains inline citation markers but is missing References section.")

        is_valid = len(errors) == 0
        return ReportValidationResult(
            is_valid=is_valid,
            errors=errors,
            warnings=warnings,
            total_sections=total_sections,
            total_paragraphs=len(all_paragraphs),
            total_citations=len(report.citations),
            missing_evidence_ids=sorted(list(missing_evidence_ids)),
            missing_claim_ids=sorted(list(missing_claim_ids)),
            orphaned_citations=orphaned,
            missing_citation_markers=missing_markers,
        )
