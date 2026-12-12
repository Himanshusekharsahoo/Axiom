"""AXIOM Native Research Report Data Models.

Defines strongly typed, Pydantic v2 data models for structured research reports,
hierarchical sections, evidence-linked paragraphs, citations, generation configurations,
validation results, and reporting exception hierarchies.
"""

from datetime import datetime, timezone
import re
from typing import Any, Dict, List, Literal, Optional, Sequence, Set, Union
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.exceptions import AppError
from app.engine.native.perspective_discovery.models import EpistemicStance


# ---------------------------------------------------------------------------
# Exceptions Hierarchy
# ---------------------------------------------------------------------------


class ReportError(AppError):
    """Base exception for native report generation and validation operations."""

    def __init__(
        self,
        detail: str = "Report generation error",
        error_code: str = "REPORT_ERROR",
        status_code: int = 500,
        extra: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            status_code=status_code,
            detail=detail,
            error_code=error_code,
            extra=extra,
        )


class ReportValidationError(ReportError, ValueError):
    """Raised when report parameters, contracts, or reference integrity fail validation constraints."""

    def __init__(
        self,
        detail: str = "Report validation failed",
        error_code: str = "REPORT_VALIDATION_ERROR",
        extra: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            status_code=422,
            detail=detail,
            error_code=error_code,
            extra=extra,
        )


class ReportExecutionError(ReportError):
    """Raised when report construction or rendering encounters an unrecoverable runtime error."""

    def __init__(
        self,
        detail: str = "Report execution failed",
        error_code: str = "REPORT_EXECUTION_ERROR",
        extra: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            status_code=502,
            detail=detail,
            error_code=error_code,
            extra=extra,
        )


class ReportTimeoutError(ReportError, TimeoutError):
    """Raised when report generation exceeds the allocated execution timeout."""

    def __init__(
        self,
        detail: str = "Report generation timed out",
        error_code: str = "REPORT_TIMEOUT",
        extra: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            status_code=504,
            detail=detail,
            error_code=error_code,
            extra=extra,
        )


class ReportCancelledError(ReportError):
    """Raised when report generation is aborted via cancellation token."""

    def __init__(
        self,
        detail: str = "Report generation was cancelled",
        error_code: str = "REPORT_CANCELLED",
        extra: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            status_code=499,
            detail=detail,
            error_code=error_code,
            extra=extra,
        )


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------


class ReportCitation(BaseModel):
    """Fine-grained evidence citation and bibliographic reference item."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    citation_id: str = Field(
        default_factory=lambda: f"cite_{uuid.uuid4().hex[:8]}",
        min_length=1,
        description="Unique identifier for the citation entry.",
    )
    citation_number: int = Field(
        ...,
        ge=1,
        description="Sequential 1-based index corresponding to inline markers like [1].",
    )
    marker: str = Field(
        ...,
        min_length=3,
        description="Inline citation marker text (e.g. '[1]' or '[^1]').",
    )
    evidence_id: str = Field(
        ...,
        min_length=1,
        description="Referenced EvidencePassage identifier from Phase E4/E5.",
    )
    claim_ids: List[str] = Field(
        default_factory=list,
        description="Associated AtomicClaim identifiers substantiated by this source.",
    )
    title: str = Field(
        default="Untitled Source",
        min_length=1,
        max_length=500,
        description="Document or article title of the original source.",
    )
    url: Optional[str] = Field(
        default=None,
        description="Canonical URL of web evidence, if web source.",
    )
    domain: Optional[str] = Field(
        default=None,
        description="Host domain or repository identifier.",
    )
    source_type: Optional[str] = Field(
        default=None,
        description="Category: 'local_document' or 'web'.",
    )
    publication_date: Optional[str] = Field(
        default=None,
        description="Original published date string, if available.",
    )
    retrieved_at: Optional[datetime] = Field(
        default=None,
        description="UTC time at which the cited web evidence was successfully retrieved.",
    )
    document_id: Optional[str] = Field(
        default=None,
        description="UUID of originating workspace Document for local_document citations.",
    )
    chunk_id: Optional[str] = Field(
        default=None,
        description="UUID of originating DocumentChunk for local_document citations.",
    )
    original_filename: Optional[str] = Field(
        default=None,
        description="Original uploaded filename when source_type is local_document.",
    )
    chunk_index: Optional[int] = Field(
        default=None,
        description="0-based chunk index within the source document when available.",
    )
    page_number: Optional[int] = Field(
        default=None,
        description="Authentic 1-based page number from document extraction metadata, if available.",
    )
    snippet: Optional[str] = Field(
        default=None,
        description="Representative text passage or excerpt.",
    )
    verification_status: str = Field(
        default="evidence_linked",
        description="Audit status: 'evidence_linked', 'extracted_reference', or 'unverified'.",
    )
    retrieval_method: Optional[str] = Field(
        default=None,
        description="Retrieval strategy used to obtain the cited passage (e.g., 'vector_cosine', 'mock_keyword', 'tavily_search').",
    )
    provenance_metadata: Dict[str, Any] = Field(
        default_factory=dict,
        description="Sanitized provider and index provenance.",
    )

    @field_validator("marker", mode="before")
    @classmethod
    def validate_marker(cls, v: Any) -> str:
        s = str(v).strip()
        if not (s.startswith("[") and s.endswith("]")):
            raise ReportValidationError(f"Invalid citation marker format: '{s}'. Expected '[n]' or '[^n]'.")
        return s

    @field_validator("retrieved_at")
    @classmethod
    def normalize_retrieval_timestamp(cls, value: Optional[datetime]) -> Optional[datetime]:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def format_reference(self, style: str = "numeric") -> str:
        """Format bibliographic reference string according to style."""
        date_str = f" ({self.publication_date})" if self.publication_date else ""
        retrieved_str = (
            f" Retrieved {self.retrieved_at.astimezone(timezone.utc).isoformat(timespec='seconds')} UTC."
            if self.retrieved_at else ""
        )
        if self.url:
            return f"[{self.citation_number}] {self.title}{date_str} - {self.url}.{retrieved_str}"

        title_clean = (self.title or "Untitled Document").strip()
        filename_clean = (self.original_filename or "").strip()
        filename_stem = re.sub(r"\.[a-z0-9]{1,5}$", "", filename_clean, flags=re.IGNORECASE).strip()
        title_stem = re.sub(r"\.[a-z0-9]{1,5}$", "", title_clean, flags=re.IGNORECASE).strip()
        if filename_clean and title_stem.lower() == filename_stem.lower():
            source_label = filename_clean if "." in filename_clean else title_clean
        elif filename_clean and filename_clean.lower() not in title_clean.lower():
            source_label = f"{title_clean} / {filename_clean}"
        else:
            source_label = title_clean

        page_suffix = f" — Page {self.page_number}" if self.page_number is not None else ""
        loc_str = f" ({self.domain or 'Local Workspace'})"
        return f"[{self.citation_number}] {source_label}{page_suffix}{date_str}{loc_str}"


class ReportParagraph(BaseModel):
    """Individual evidence-grounded paragraph within a report section."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    paragraph_id: str = Field(
        default_factory=lambda: f"p_{uuid.uuid4().hex[:8]}",
        min_length=1,
        description="Unique identifier for the paragraph.",
    )
    text: str = Field(
        ...,
        min_length=1,
        description="Paragraph body text with inline citation markers.",
    )
    claim_ids: List[str] = Field(
        default_factory=list,
        description="Traceable claim IDs substantiated or discussed in this paragraph.",
    )
    evidence_ids: List[str] = Field(
        default_factory=list,
        description="Evidence passage IDs referenced by citations in this paragraph.",
    )
    citation_numbers: List[int] = Field(
        default_factory=list,
        description="Inline citation numbers appearing in this paragraph (e.g. [1, 2]).",
    )
    analytical_finding_ids: List[str] = Field(
        default_factory=list,
        description="Higher-order analytical finding IDs reflected in this paragraph.",
    )
    calculation_ids: List[str] = Field(
        default_factory=list,
        description="Deterministic calculation IDs cited in this paragraph.",
    )
    paragraph_type: str = Field(
        default="body",
        description="Classification: 'lead', 'body', 'finding', 'contested', 'hypothesis', 'limitation'.",
    )

    @field_validator("text", mode="before")
    @classmethod
    def strip_text(cls, v: Any) -> str:
        if not isinstance(v, str) or not v.strip():
            raise ReportValidationError("Paragraph text cannot be empty or whitespace only.")
        return v.strip()


class ReportSection(BaseModel):
    """Hierarchical, typed research report section."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    section_id: str = Field(
        default_factory=lambda: f"sec_{uuid.uuid4().hex[:8]}",
        min_length=1,
        description="Unique identifier for the section.",
    )
    title: str = Field(
        ...,
        min_length=2,
        max_length=300,
        description="Section heading title.",
    )
    level: int = Field(
        default=2,
        ge=1,
        le=4,
        description="Markdown heading level: 1 (#), 2 (##), 3 (###), 4 (####).",
    )
    section_type: str = Field(
        default="body",
        description="Section role: 'abstract', 'executive_summary', 'methodology', 'main_findings', 'comparative_synthesis', 'analytical_synthesis', 'quantitative_analysis', 'perspective_analysis', 'contested_findings', 'hypotheses', 'unsupported_areas', 'limitations', 'conclusion', 'references'.",
    )
    purpose: str = Field(
        default="",
        max_length=500,
        description="Evidence-informed analytical purpose guiding section composition.",
    )
    objective_ids: List[str] = Field(
        default_factory=list,
        description="Research objective IDs addressed by this section.",
    )
    analytical_finding_ids: List[str] = Field(
        default_factory=list,
        description="Analytical finding IDs integrated into this section.",
    )
    calculation_ids: List[str] = Field(
        default_factory=list,
        description="Deterministic calculation IDs presented in this section.",
    )
    paragraphs: List[ReportParagraph] = Field(
        default_factory=list,
        description="Paragraphs contained in this section.",
    )
    subsections: List["ReportSection"] = Field(
        default_factory=list,
        description="Nested subsections.",
    )
    claim_ids: List[str] = Field(
        default_factory=list,
        description="Aggregated claim IDs covered across this section.",
    )
    evidence_ids: List[str] = Field(
        default_factory=list,
        description="Aggregated evidence IDs cited across this section.",
    )
    perspective_stance: Optional[EpistemicStance] = Field(
        default=None,
        description="Epistemic stance for perspective-specific sections.",
    )
    uncertainties: List[str] = Field(
        default_factory=list,
        description="Explicit uncertainties documented in this section.",
    )

    @field_validator("title", mode="before")
    @classmethod
    def strip_title(cls, v: Any) -> str:
        if not isinstance(v, str) or not v.strip():
            raise ReportValidationError("Section title cannot be empty.")
        return v.strip()


class PlannedReportSection(BaseModel):
    """Section blueprint in an evidence-informed Phase 04 report outline."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    section_id: str = Field(..., min_length=1, max_length=120)
    title: str = Field(..., min_length=2, max_length=300)
    section_type: str = Field(default="body", max_length=80)
    purpose: str = Field(default="", max_length=500)
    order: int = Field(default=0, ge=0)
    mandatory: bool = Field(default=False)
    objective_ids: List[str] = Field(default_factory=list)
    analytical_finding_ids: List[str] = Field(default_factory=list)
    claim_ids: List[str] = Field(default_factory=list)
    evidence_ids: List[str] = Field(default_factory=list)
    calculation_ids: List[str] = Field(default_factory=list)
    knowledge_section_ids: List[str] = Field(default_factory=list)
    expected_content: List[str] = Field(default_factory=list)
    limitations: List[str] = Field(default_factory=list)


class ReportOutline(BaseModel):
    """Evidence-informed report plan driving coherent section organization."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    outline_id: str = Field(
        default_factory=lambda: f"outline_{uuid.uuid4().hex[:10]}",
        min_length=1,
    )
    research_objective: str = Field(..., min_length=2, max_length=500)
    strategy_profile: str = Field(default="general_exploratory", max_length=80)
    sections: List[PlannedReportSection] = Field(default_factory=list)
    terminology_glossary: Dict[str, str] = Field(default_factory=dict)
    is_provider_assisted: bool = Field(default=False)


class ReportMetadata(BaseModel):
    """Comprehensive execution, quality, and provenance audit metadata for a report."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    report_id: str = Field(
        default_factory=lambda: f"rep_{uuid.uuid4().hex[:12]}",
        min_length=1,
        description="Globally unique identifier for the research report.",
    )
    research_plan_id: Optional[uuid.UUID] = Field(
        default=None,
        description="Parent ResearchPlan UUID from Phase E3 if available.",
    )
    knowledge_id: Optional[str] = Field(
        default=None,
        description="Originating Phase E5 SynthesizedKnowledge identifier.",
    )
    topic: str = Field(
        ...,
        min_length=2,
        description="Original research topic string.",
    )
    research_objective: str = Field(
        ...,
        min_length=2,
        description="Core research objective that governed synthesis.",
    )
    overall_confidence: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Aggregated synthesis confidence score [0.0, 1.0].",
    )
    generation_mode: str = Field(
        default="deterministic_offline",
        description="Mode used: 'deterministic_offline' or 'provider_assisted'.",
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC timestamp of report construction.",
    )
    total_claims_count: int = Field(default=0, ge=0)
    supported_claims_count: int = Field(default=0, ge=0)
    contested_claims_count: int = Field(default=0, ge=0)
    unsupported_claims_count: int = Field(default=0, ge=0)
    total_sources_count: int = Field(default=0, ge=0)
    word_count: int = Field(default=0, ge=0)
    warnings: List[str] = Field(default_factory=list)
    limitations: List[str] = Field(default_factory=list)
    audit_metadata: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("created_at")
    @classmethod
    def ensure_utc(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            return v.replace(tzinfo=timezone.utc)
        return v


class ReportGenerationConfig(BaseModel):
    """Configuration governing report composition, citation styles, and bounding."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    citation_style: Literal["numeric", "brackets", "footnotes"] = Field(
        default="numeric",
        description="Citation marker and reference formatting style.",
    )
    include_abstract: bool = Field(default=True)
    include_executive_summary: bool = Field(default=True)
    include_methodology: bool = Field(default=True)
    include_perspective_sections: bool = Field(default=True)
    include_contested_section: bool = Field(default=True)
    include_hypotheses_section: bool = Field(default=True)
    include_unsupported_section: bool = Field(default=True)
    include_limitations_section: bool = Field(default=True)
    include_references_section: bool = Field(default=True)
    max_sections: int = Field(default=30, ge=3, le=100)
    max_paragraphs_per_section: int = Field(default=15, ge=1, le=50)
    is_offline: bool = Field(default=True)


class ReportValidationResult(BaseModel):
    """Validation report verifying structural, evidential, and citation integrity."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    is_valid: bool = Field(default=True)
    errors: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    total_sections: int = Field(default=0, ge=0)
    total_paragraphs: int = Field(default=0, ge=0)
    total_citations: int = Field(default=0, ge=0)
    missing_evidence_ids: List[str] = Field(default_factory=list)
    missing_claim_ids: List[str] = Field(default_factory=list)
    orphaned_citations: List[int] = Field(default_factory=list)
    missing_citation_markers: List[int] = Field(default_factory=list)


class ResearchReport(BaseModel):
    """AXIOM Native Research Report deliverable."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    report_id: str = Field(
        default_factory=lambda: f"rep_{uuid.uuid4().hex[:12]}",
        min_length=1,
        description="Globally unique identifier for this research report.",
    )
    title: str = Field(
        ...,
        min_length=2,
        max_length=500,
        description="Report title.",
    )
    abstract: str = Field(
        default="",
        description="Concise academic abstract summarizing the objective and core findings.",
    )
    executive_summary: str = Field(
        default="",
        description="High-level executive takeaways and decision-support briefing.",
    )
    methodology: str = Field(
        default="",
        description="Evidential basis, retrieval methods, and heuristic evaluation transparency notes.",
    )
    sections: List[ReportSection] = Field(
        default_factory=list,
        description="Ordered report sections.",
    )
    citations: List[ReportCitation] = Field(
        default_factory=list,
        description="Consolidated reference list items.",
    )
    metadata: ReportMetadata = Field(
        ...,
        description="Complete execution and audit provenance metadata.",
    )
    draft_article: Optional[str] = Field(
        default=None,
        description="Pre-polishing initial draft article markdown.",
    )

    def get_section_by_id(self, section_id: str) -> Optional[ReportSection]:
        """Find a section by its unique section_id."""
        for s in self.sections:
            if s.section_id == section_id:
                return s
            for sub in s.subsections:
                if sub.section_id == section_id:
                    return sub
        return None

    def get_citation_by_number(self, citation_number: int) -> Optional[ReportCitation]:
        """Find a citation entry by its sequential citation number."""
        for c in self.citations:
            if c.citation_number == citation_number:
                return c
        return None

    def to_markdown(self) -> str:
        """Render complete research report into standard GitHub Flavored Markdown."""
        parts: List[str] = []

        # Title
        parts.append(f"# {self.title}\n")

        # Conditional Mock Mode Validation Notice (omitted in production mode)
        audit_meta = self.metadata.audit_metadata if isinstance(self.metadata.audit_metadata, dict) else {}
        ev_diag = audit_meta.get("evidence_diagnostics") if isinstance(audit_meta, dict) else None
        if isinstance(ev_diag, dict) and ev_diag.get("mock_mode_enabled") and ev_diag.get("mock_mode_notice"):
            parts.append(f"> **Mock Mode Notice**: {ev_diag['mock_mode_notice']}\n")

        # Executive Summary Callout
        if self.executive_summary:
            parts.append(f"> **Executive Summary**: {self.executive_summary}\n")

        # Abstract
        if self.abstract:
            parts.append("## Abstract\n")
            parts.append(f"{self.abstract}\n")

        # Methodology
        if self.methodology:
            parts.append("## Research Methodology & Evidential Basis\n")
            parts.append(f"{self.methodology}\n")

        # Sections
        for sec in self.sections:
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
        if self.citations:
            parts.append("## References\n")
            for c in sorted(self.citations, key=lambda x: x.citation_number):
                parts.append(f"{c.format_reference()}\n")

        return "\n".join(parts)

    def to_draft_markdown(self) -> str:
        """Render initial unpolished draft article markdown.

        Falls back to to_markdown() if no explicit draft_article was stored.
        """
        if self.draft_article:
            return self.draft_article
        return self.to_markdown()
