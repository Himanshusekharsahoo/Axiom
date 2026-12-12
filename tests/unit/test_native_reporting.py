"""Unit Tests for AXIOM Native Report Generation.

Verifies Phase 2P-E6 requirements across:
- Typed report contracts (ResearchReport, ReportSection, ReportParagraph, ReportCitation, ReportMetadata, ReportValidationResult)
- Evidence-grounded generation from Phase E5 SynthesizedKnowledge
- Section hierarchy: Executive summary, Methodology, Findings, Perspectives, Contested, Hypotheses, Limitations, References
- Citation rendering, sequential numbering, inline marker resolution, and validation
- Strict rejection of unknown evidence IDs, claim IDs, or fabricated sources
- Deterministic offline generation and provider-assisted polishing with mocks and fallbacks
- Serialization and round-trip fidelity
- Resource limits, cancellation tokens, timeout handling, and metadata sanitization
- Zero forbidden imports of Stanford STORM, Co-STORM, DSPy, or LangChain
"""

import ast
from datetime import datetime, timezone
import json
import pathlib
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
from unittest.mock import AsyncMock, MagicMock
import uuid

import pytest

from app.engine.native.evidence.models import (
    ContradictionGroup,
    EvaluatedEvidenceCollection,
    EvidenceEvaluation,
    EvidencePassage,
    EvidenceSource,
    SourceType,
)
from app.engine.native.perspective_discovery.models import EpistemicStance, ResearchDomain
from app.engine.native.planning.models import (
    ResearchPlan,
    ResearchTask,
    RetrievalBudget,
    RetrievalTarget,
)
from app.engine.native.reporting import (
    NativeCitationRenderer,
    NativeReportBuilder,
    NativeReportValidator,
    NativeSectionGenerator,
    ReportCancelledError,
    ReportCitation,
    ReportError,
    ReportExecutionError,
    ReportGenerationConfig,
    ReportMetadata,
    ReportParagraph,
    ReportSection,
    ReportTimeoutError,
    ReportValidationError,
    ReportValidationResult,
    ResearchReport,
)
from app.engine.native.synthesis import (
    AtomicClaim,
    ClaimEvidenceLink,
    ClaimRelationship,
    ClaimType,
    ClaimValidationResult,
    ClaimValidationStatus,
    KnowledgeSection,
    NativeKnowledgeSynthesizer,
    SynthesizedKnowledge,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def sample_sources() -> Tuple[EvidenceSource, EvidenceSource]:
    local_src = EvidenceSource(
        source_type=SourceType.LOCAL_DOCUMENT,
        document_id=uuid.uuid4(),
        chunk_id=uuid.uuid4(),
        title="Phase 3 Clinical Trial Drug-X Report",
        domain="local_vault",
        provenance_metadata={"chunk_index": 1, "filename": "drug_x_trial.pdf"},
    )
    web_src = EvidenceSource(
        source_type=SourceType.WEB,
        url="https://nejm.org/article/drug-x-safety-study",
        title="NEJM: Drug-X Multicenter Safety Evaluation",
        domain="nejm.org",
        publication_date="2025-06-12",
        provenance_metadata={"search_engine": "tavily"},
    )
    return local_src, web_src


@pytest.fixture
def sample_passages(sample_sources: Tuple[EvidenceSource, EvidenceSource]) -> List[EvidencePassage]:
    local_src, web_src = sample_sources
    p1 = EvidencePassage(
        evidence_id="ev_01",
        text="In Phase 3 clinical trials involving 1,200 patients, Drug-X was safe and highly effective, reducing mortality by 24% (p < 0.01).",
        source=local_src,
        retrieval_score=0.92,
        retrieval_method="vector_cosine",
        perspective_stance=EpistemicStance.EMPIRICAL,
        query="Drug-X clinical trial mortality reduction",
    )
    p2 = EvidencePassage(
        evidence_id="ev_02",
        text="Drug-X demonstrated significant clinical efficacy in multi-center observational studies with minimal adverse effects.",
        source=web_src,
        retrieval_score=0.88,
        retrieval_method="tavily_web",
        perspective_stance=EpistemicStance.ANALYTICAL,
        query="Drug-X clinical efficacy observational studies",
    )
    p3 = EvidencePassage(
        evidence_id="ev_03",
        text="Contrasting clinical surveillance revealed Drug-X was ineffective and unsafe, causing severe liver toxicity in 14% of patients.",
        source=web_src,
        retrieval_score=0.85,
        retrieval_method="tavily_web",
        perspective_stance=EpistemicStance.SKEPTICAL,
        query="Drug-X adverse events toxicity surveillance",
    )
    p4 = EvidencePassage(
        evidence_id="ev_04",
        text="We hypothesize that combination therapy with Drug-X and Compound-Y could potentially overcome secondary drug resistance in oncology.",
        source=local_src,
        retrieval_score=0.78,
        retrieval_method="vector_cosine",
        perspective_stance=EpistemicStance.THEORETICAL,
        query="Drug-X combination therapy resistance",
    )
    p5 = EvidencePassage(
        evidence_id="ev_05",
        text="In our opinion, clinicians ought to prioritize non-pharmacological lifestyle interventions before prescribing Drug-X.",
        source=web_src,
        retrieval_score=0.72,
        retrieval_method="tavily_web",
        perspective_stance=EpistemicStance.PRACTITIONER,
        query="Drug-X clinical guidelines practitioner opinions",
    )
    p6 = EvidencePassage(
        evidence_id="ev_06",
        text="Drug-X is a synthetic small-molecule kinase inhibitor formulated for oral administration once daily.",
        source=local_src,
        retrieval_score=0.65,
        retrieval_method="vector_cosine",
        perspective_stance=EpistemicStance.STRATEGIC,
        query="Drug-X chemical formulation",
    )
    return [p1, p2, p3, p4, p5, p6]


@pytest.fixture
def sample_synthesized_knowledge(sample_passages: List[EvidencePassage]) -> SynthesizedKnowledge:
    contradiction = ContradictionGroup(
        group_id="contra_01",
        topic_or_claim="Drug-X clinical efficacy and safety profile",
        passage_ids=["ev_01", "ev_03"],
        explanation="Passage ev_01 reports 24% mortality reduction while ev_03 reports severe liver toxicity.",
    )
    collection = EvaluatedEvidenceCollection(
        objective="Evaluate clinical efficacy, safety, and operational considerations of Drug-X",
        passages=sample_passages,
        contradictions=[contradiction],
    )
    synthesizer = NativeKnowledgeSynthesizer(is_offline=True)
    return synthesizer.synthesize(collection)


@pytest.fixture
def sample_plan() -> ResearchPlan:
    task1 = ResearchTask(
        task_id="task_01_empirical",
        perspective_stance=EpistemicStance.EMPIRICAL,
        objective="Assess quantitative mortality reduction and trial efficacy for Drug-X",
        target_questions=["What is the statistical mortality reduction of Drug-X in randomized clinical trials?"],
        retrieval_target=RetrievalTarget.HYBRID,
    )
    return ResearchPlan(
        topic="Drug-X Clinical Efficacy & Safety Evaluation",
        normalized_goal="Evaluate clinical efficacy, safety, and operational considerations of Drug-X",
        domain=ResearchDomain.HEALTHCARE_AND_MEDICINE,
        tasks=[task1],
    )


# ===========================================================================
# 1. Pydantic Contract Validation
# ===========================================================================


def test_01_contract_validation():
    """Verify construction and validation of all E6 reporting contracts."""
    cite = ReportCitation(
        citation_number=1,
        marker="[1]",
        evidence_id="ev_01",
        title="Phase 3 Clinical Trial",
        url="https://nejm.org/trial",
    )
    assert cite.citation_number == 1
    assert cite.marker == "[1]"
    assert cite.format_reference() == "[1] Phase 3 Clinical Trial - https://nejm.org/trial"

    p = ReportParagraph(
        text="Drug-X demonstrated efficacy in randomized trials [1].",
        claim_ids=["claim_01"],
        evidence_ids=["ev_01"],
        citation_numbers=[1],
    )
    assert p.citation_numbers == [1]

    sec = ReportSection(
        title="Clinical Efficacy",
        level=2,
        paragraphs=[p],
        claim_ids=["claim_01"],
        evidence_ids=["ev_01"],
    )
    assert sec.title == "Clinical Efficacy"

    meta = ReportMetadata(
        topic="Drug-X Evaluation",
        research_objective="Evaluate Drug-X",
        overall_confidence=0.85,
    )
    assert meta.overall_confidence == 0.85

    report = ResearchReport(
        title="Research Report: Drug-X",
        abstract="Summary abstract.",
        executive_summary="Summary executive.",
        methodology="Methodology description.",
        sections=[sec],
        citations=[cite],
        metadata=meta,
    )
    assert report.title == "Research Report: Drug-X"
    assert len(report.sections) == 1
    assert len(report.citations) == 1


# ===========================================================================
# 2. Valid Report Construction
# ===========================================================================


def test_02_valid_report_construction(
    sample_synthesized_knowledge: SynthesizedKnowledge,
    sample_passages: List[EvidencePassage],
    sample_plan: ResearchPlan,
):
    """Verify that NativeReportBuilder successfully constructs a valid ResearchReport."""
    builder = NativeReportBuilder(is_offline=True)
    report = builder.build_report(
        knowledge=sample_synthesized_knowledge,
        passages=sample_passages,
        plan=sample_plan,
    )

    assert report.report_id.startswith("rep_")
    assert report.title.startswith("Research Intelligence Report:")
    assert len(report.sections) >= 3
    assert len(report.citations) >= 1
    assert report.metadata.overall_confidence > 0.0
    assert report.metadata.total_claims_count > 0


# ===========================================================================
# 3. Empty Input Handling
# ===========================================================================


def test_03_empty_input_handling():
    """Verify graceful handling when SynthesizedKnowledge is empty."""
    empty_knowledge = SynthesizedKnowledge(
        research_objective="Empty Topic Investigation",
        sections=[],
        claims=[],
        claim_validations={},
        evidence_links=[],
    )
    builder = NativeReportBuilder(is_offline=True)
    report = builder.build_report(knowledge=empty_knowledge)

    assert report.metadata.total_claims_count == 0
    assert report.metadata.overall_confidence == 0.0
    assert len(report.sections) == 0
    assert len(report.citations) == 0
    assert any("empty" in w.lower() for w in report.metadata.warnings)


# ===========================================================================
# 4. Executive Summary Generation
# ===========================================================================


def test_04_executive_summary_generation(
    sample_synthesized_knowledge: SynthesizedKnowledge,
    sample_passages: List[EvidencePassage],
):
    """Verify that the executive summary highlights key substantiated findings and confidence."""
    builder = NativeReportBuilder(is_offline=True)
    report = builder.build_report(knowledge=sample_synthesized_knowledge, passages=sample_passages)

    assert report.executive_summary != ""
    assert "confidence" in report.executive_summary.lower()
    assert report.metadata.research_objective in report.executive_summary


# ===========================================================================
# 5. Findings Section Generation
# ===========================================================================


def test_05_findings_section_generation(
    sample_synthesized_knowledge: SynthesizedKnowledge,
    sample_passages: List[EvidencePassage],
):
    """Verify that Key Empirical Findings section contains substantiated claims with citations."""
    builder = NativeReportBuilder(is_offline=True)
    report = builder.build_report(knowledge=sample_synthesized_knowledge, passages=sample_passages)

    findings_sec = next((s for s in report.sections if s.section_type == "main_findings"), None)
    assert findings_sec is not None
    assert len(findings_sec.paragraphs) >= 1
    # Check that paragraphs contain inline citation markers like [1]
    assert any("[" in p.text and "]" in p.text for p in findings_sec.paragraphs)
    assert len(findings_sec.claim_ids) >= 1
    assert len(findings_sec.evidence_ids) >= 1


# ===========================================================================
# 6. Multi-Perspective Section Generation
# ===========================================================================


def test_06_multi_perspective_section_generation(
    sample_synthesized_knowledge: SynthesizedKnowledge,
    sample_passages: List[EvidencePassage],
):
    """Verify that distinct sections are generated for active epistemic perspectives."""
    builder = NativeReportBuilder(is_offline=True)
    report = builder.build_report(knowledge=sample_synthesized_knowledge, passages=sample_passages)

    perspective_secs = [s for s in report.sections if s.section_type == "perspective_analysis"]
    assert len(perspective_secs) >= 1
    stances = {s.perspective_stance for s in perspective_secs}
    assert any(s in (EpistemicStance.EMPIRICAL, EpistemicStance.SKEPTICAL, EpistemicStance.ANALYTICAL) for s in stances)


# ===========================================================================
# 7. Contested Findings Preservation
# ===========================================================================


def test_07_contested_findings_preservation(
    sample_synthesized_knowledge: SynthesizedKnowledge,
    sample_passages: List[EvidencePassage],
):
    """Verify that contested findings explicitly cite both supporting and opposing evidence passages."""
    builder = NativeReportBuilder(is_offline=True)
    report = builder.build_report(knowledge=sample_synthesized_knowledge, passages=sample_passages)

    contested_sec = next((s for s in report.sections if s.section_type == "contested_findings"), None)
    assert contested_sec is not None
    assert len(contested_sec.paragraphs) >= 1

    # Check paragraph content discusses conflicting evidence
    contested_p = contested_sec.paragraphs[0]
    assert "conflicting evidence" in contested_p.text.lower() or "contested" in contested_p.text.lower()
    # Check both supporting and opposing evidence passages are preserved
    assert len(contested_p.evidence_ids) >= 2
    assert "ev_01" in contested_p.evidence_ids
    assert "ev_03" in contested_p.evidence_ids


# ===========================================================================
# 8. Hypothesis and Opinion Separation
# ===========================================================================


def test_08_hypothesis_opinion_separation(
    sample_synthesized_knowledge: SynthesizedKnowledge,
    sample_passages: List[EvidencePassage],
):
    """Verify that hypotheses and opinions are kept distinct and disclaimed from empirical facts."""
    builder = NativeReportBuilder(is_offline=True)
    report = builder.build_report(knowledge=sample_synthesized_knowledge, passages=sample_passages)

    hypo_sec = next((s for s in report.sections if s.section_type == "hypotheses"), None)
    assert hypo_sec is not None
    assert len(hypo_sec.paragraphs) >= 1

    for p in hypo_sec.paragraphs:
        assert (
            "hypothesis" in p.text.lower()
            or "practitioner" in p.text.lower()
            or "qualitative interpretation" in p.text.lower()
        )


# ===========================================================================
# 9. Unsupported Claims Handling
# ===========================================================================


def test_09_unsupported_claims_handling(sample_passages: List[EvidencePassage]):
    """Verify that unsupported claims are reported in a dedicated data deficit section."""
    unsupported_claim = AtomicClaim(
        claim_id="claim_unsup",
        claim_text="Drug-X cures all forms of metastatic solid tumors instantly.",
        topic="Solid Tumors",
        validation_status=ClaimValidationStatus.UNSUPPORTED,
        evidence_ids=[],
    )
    knowledge = SynthesizedKnowledge(
        research_objective="Drug-X oncology investigation",
        sections=[],
        claims=[unsupported_claim],
        claim_validations={
            "claim_unsup": ClaimValidationResult(
                claim_id="claim_unsup",
                validation_status=ClaimValidationStatus.UNSUPPORTED,
                confidence=0.05,
                uncertainty=0.95,
            )
        },
    )
    builder = NativeReportBuilder(is_offline=True)
    report = builder.build_report(knowledge=knowledge, passages=sample_passages)

    unsup_sec = next((s for s in report.sections if s.section_type == "unsupported_areas"), None)
    assert unsup_sec is not None
    assert len(unsup_sec.paragraphs) >= 1
    assert "evidence deficit" in unsup_sec.paragraphs[0].text.lower()


# ===========================================================================
# 10. Evidence ID Preservation
# ===========================================================================


def test_10_evidence_id_preservation(
    sample_synthesized_knowledge: SynthesizedKnowledge,
    sample_passages: List[EvidencePassage],
):
    """Verify that every evidence ID in the report originates from the valid input pool."""
    builder = NativeReportBuilder(is_offline=True)
    report = builder.build_report(knowledge=sample_synthesized_knowledge, passages=sample_passages)

    known_ids = {p.evidence_id for p in sample_passages}
    for sec in report.sections:
        for p in sec.paragraphs:
            for eid in p.evidence_ids:
                assert eid in known_ids, f"Unknown evidence ID '{eid}' found in paragraph"

    for cite in report.citations:
        assert cite.evidence_id in known_ids, f"Unknown evidence ID '{cite.evidence_id}' in citation"


# ===========================================================================
# 11. Claim ID Preservation
# ===========================================================================


def test_11_claim_id_preservation(
    sample_synthesized_knowledge: SynthesizedKnowledge,
    sample_passages: List[EvidencePassage],
):
    """Verify that all claim IDs in report paragraphs originate from the SynthesizedKnowledge claims."""
    builder = NativeReportBuilder(is_offline=True)
    report = builder.build_report(knowledge=sample_synthesized_knowledge, passages=sample_passages)

    known_cids = {c.claim_id for c in sample_synthesized_knowledge.claims}
    for sec in report.sections:
        for p in sec.paragraphs:
            for cid in p.claim_ids:
                assert cid in known_cids, f"Unknown claim ID '{cid}' found in paragraph"


# ===========================================================================
# 12. Citation Rendering
# ===========================================================================


def test_12_citation_rendering():
    """Verify sequential numbering and reference list rendering in NativeCitationRenderer."""
    renderer = NativeCitationRenderer(citation_style="numeric")
    num1 = renderer.register_evidence("ev_01", source_metadata={"title": "NEJM Study", "url": "https://nejm.org/1"})
    num2 = renderer.register_evidence("ev_02", source_metadata={"title": "Internal Doc", "domain": "local_vault"})

    assert num1 == 1
    assert num2 == 2

    # Duplicate registration returns existing index
    assert renderer.register_evidence("ev_01") == 1

    refs = renderer.render_references_section()
    assert "[1] NEJM Study - https://nejm.org/1" in refs
    assert "[2] Internal Doc (local_vault)" in refs


# ===========================================================================
# 13. Invalid Citation Rejection
# ===========================================================================


def test_13_invalid_citation_rejection():
    """Verify that malformed citation markers are rejected."""
    with pytest.raises((ReportValidationError, ValueError)):
        ReportCitation(
            citation_number=1,
            marker="invalid_marker",  # Not enclosed in brackets
            evidence_id="ev_01",
        )


# ===========================================================================
# 14. Unknown Evidence ID Rejection
# ===========================================================================


def test_14_unknown_evidence_id_rejection(sample_synthesized_knowledge: SynthesizedKnowledge):
    """Verify that validating a report with an unknown evidence ID fails validation."""
    validator = NativeReportValidator()
    # Inject unknown evidence ID into paragraph
    bad_paragraph = ReportParagraph(
        text="A statement citing ghost evidence [1].",
        claim_ids=[],
        evidence_ids=["ev_ghost_999"],
        citation_numbers=[1],
    )
    bad_section = ReportSection(
        title="Bad Section",
        paragraphs=[bad_paragraph],
    )
    report = ResearchReport(
        title="Test",
        executive_summary="Summary",
        methodology="Methodology",
        sections=[bad_section],
        citations=[ReportCitation(citation_number=1, marker="[1]", evidence_id="ev_ghost_999")],
        metadata=ReportMetadata(topic="Test Topic", research_objective="Test Objective"),
    )
    res = validator.validate_report(report, sample_synthesized_knowledge, known_evidence_ids={"ev_01"})
    assert not res.is_valid
    assert "ev_ghost_999" in res.missing_evidence_ids


# ===========================================================================
# 15. Missing Reference Detection
# ===========================================================================


def test_15_missing_reference_detection(sample_synthesized_knowledge: SynthesizedKnowledge):
    """Verify detection of missing citation mappings when paragraph cites nonexistent citation index."""
    validator = NativeReportValidator()
    p = ReportParagraph(
        text="Statement citing unregistered index [99].",
        claim_ids=[],
        evidence_ids=[],
        citation_numbers=[99],  # Index 99 is not in citations list
    )
    sec = ReportSection(title="Sec", paragraphs=[p])
    report = ResearchReport(
        title="Test",
        executive_summary="Summary",
        methodology="Methodology",
        sections=[sec],
        citations=[],
        metadata=ReportMetadata(topic="Test Topic", research_objective="Test Objective"),
    )
    res = validator.validate_report(report, sample_synthesized_knowledge)
    assert not res.is_valid
    assert any("[99]" in err for err in res.errors)


# ===========================================================================
# 16. Serialization Round-Trip
# ===========================================================================


def test_16_serialization_round_trip(
    sample_synthesized_knowledge: SynthesizedKnowledge,
    sample_passages: List[EvidencePassage],
):
    """Verify complete JSON serialization and deserialization round-trip."""
    builder = NativeReportBuilder(is_offline=True)
    report = builder.build_report(knowledge=sample_synthesized_knowledge, passages=sample_passages)

    json_str = report.model_dump_json()
    restored = ResearchReport.model_validate_json(json_str)

    assert restored.report_id == report.report_id
    assert restored.title == report.title
    assert len(restored.sections) == len(report.sections)
    assert len(restored.citations) == len(report.citations)
    assert restored.metadata.overall_confidence == report.metadata.overall_confidence


# ===========================================================================
# 17. Deterministic Offline Generation
# ===========================================================================


def test_17_deterministic_offline_generation(
    sample_synthesized_knowledge: SynthesizedKnowledge,
    sample_passages: List[EvidencePassage],
):
    """Verify that offline generation produces deterministic sections and text for identical inputs."""
    builder = NativeReportBuilder(is_offline=True)
    report1 = builder.build_report(knowledge=sample_synthesized_knowledge, passages=sample_passages)
    report2 = builder.build_report(knowledge=sample_synthesized_knowledge, passages=sample_passages)

    assert report1.title == report2.title
    assert report1.abstract == report2.abstract
    assert len(report1.sections) == len(report2.sections)
    for s1, s2 in zip(report1.sections, report2.sections):
        assert s1.title == s2.title
        assert len(s1.paragraphs) == len(s2.paragraphs)
        for p1, p2 in zip(s1.paragraphs, s2.paragraphs):
            assert p1.text == p2.text
            assert p1.citation_numbers == p2.citation_numbers


# ===========================================================================
# 18. Provider-Assisted Generation Using Mocks
# ===========================================================================


def test_18_provider_assisted_generation_with_mocks(
    sample_synthesized_knowledge: SynthesizedKnowledge,
    sample_passages: List[EvidencePassage],
):
    """Verify provider-assisted polishing using a mocked LLM provider."""
    mock_provider = MagicMock()
    mock_provider.is_configured = True
    mock_provider.generate_text.return_value = json.dumps({
        "polished_executive_summary": "Polished executive summary highlighting key clinical milestones.",
        "polished_abstract": "Polished academic abstract summarizing comprehensive trial findings.",
    })

    builder = NativeReportBuilder(provider=mock_provider, is_offline=False)
    report = builder.build_report(knowledge=sample_synthesized_knowledge, passages=sample_passages)

    assert report.metadata.generation_mode == "provider_assisted"
    assert report.executive_summary.startswith("Polished executive summary highlighting key clinical milestones.")
    assert "contested" in report.executive_summary.lower()
    assert report.abstract == "Polished academic abstract summarizing comprehensive trial findings."


# ===========================================================================
# 19. Malformed Provider Response Fallback
# ===========================================================================


def test_19_malformed_provider_response_fallback(
    sample_synthesized_knowledge: SynthesizedKnowledge,
    sample_passages: List[EvidencePassage],
):
    """Verify graceful fallback to deterministic text when provider returns non-JSON text."""
    mock_provider = MagicMock()
    mock_provider.is_configured = True
    mock_provider.generate_text.return_value = "Unparseable garbage response."

    builder = NativeReportBuilder(provider=mock_provider, is_offline=False)
    report = builder.build_report(knowledge=sample_synthesized_knowledge, passages=sample_passages)

    # Successfully built report via deterministic fallback
    assert report.executive_summary != ""
    assert report.metadata.generation_mode == "deterministic_offline"


# ===========================================================================
# 20. Provider Timeout Handling
# ===========================================================================


def test_20_provider_timeout_handling(
    sample_synthesized_knowledge: SynthesizedKnowledge,
    sample_passages: List[EvidencePassage],
):
    """Verify graceful handling when provider raises a timeout exception."""
    mock_provider = MagicMock()
    mock_provider.is_configured = True
    mock_provider.generate_text.side_effect = TimeoutError("Provider connection timed out.")

    builder = NativeReportBuilder(provider=mock_provider, is_offline=False)
    report = builder.build_report(knowledge=sample_synthesized_knowledge, passages=sample_passages)

    assert report.metadata.generation_mode == "deterministic_offline"
    assert len(report.sections) >= 1


# ===========================================================================
# 21. Cancellation Handling
# ===========================================================================


def test_21_cancellation_handling(
    sample_synthesized_knowledge: SynthesizedKnowledge,
    sample_passages: List[EvidencePassage],
):
    """Verify that an active cancellation token immediately aborts generation with ReportCancelledError."""
    builder = NativeReportBuilder(is_offline=True)
    cancelled_token = lambda: True

    with pytest.raises(ReportCancelledError):
        builder.build_report(
            knowledge=sample_synthesized_knowledge,
            passages=sample_passages,
            cancellation_token=cancelled_token,
        )


# ===========================================================================
# 22. Resource Limits
# ===========================================================================


def test_22_resource_limits(
    sample_synthesized_knowledge: SynthesizedKnowledge,
    sample_passages: List[EvidencePassage],
):
    """Verify that max_sections and max_paragraphs budgets are respected and warnings logged."""
    config = ReportGenerationConfig(max_sections=3, max_paragraphs_per_section=1)
    builder = NativeReportBuilder(config=config, is_offline=True)
    report = builder.build_report(knowledge=sample_synthesized_knowledge, passages=sample_passages)

    assert any("exceed" in w.lower() for w in report.metadata.warnings)


# ===========================================================================
# 23. No Fabricated Source Metadata
# ===========================================================================


def test_23_no_fabricated_source_metadata(
    sample_synthesized_knowledge: SynthesizedKnowledge,
    sample_passages: List[EvidencePassage],
):
    """Verify that report citations strictly mirror authentic source URLs, domains, and dates."""
    builder = NativeReportBuilder(is_offline=True)
    report = builder.build_report(knowledge=sample_synthesized_knowledge, passages=sample_passages)

    valid_urls = {p.source.url for p in sample_passages if p.source.url}
    valid_domains = {p.source.domain for p in sample_passages if p.source.domain}

    for cite in report.citations:
        if cite.url:
            assert cite.url in valid_urls, f"Fabricated URL '{cite.url}' found in citation"
        if cite.domain:
            assert cite.domain in valid_domains, f"Fabricated domain '{cite.domain}' found in citation"


# ===========================================================================
# 24. No Forbidden Stanford/DSPy/LangChain Imports
# ===========================================================================


def test_24_no_forbidden_imports():
    """Verify zero imports of knowledge_storm, Stanford STORM, Co-STORM, DSPy, or LangChain."""
    reporting_dir = pathlib.Path(__file__).parent.parent.parent / "app" / "engine" / "native" / "reporting"
    forbidden_modules = {"knowledge_storm", "dspy", "langchain"}

    for py_file in reporting_dir.glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_pkg = alias.name.split(".")[0].lower()
                    assert root_pkg not in forbidden_modules, f"Forbidden import '{alias.name}' in {py_file}"
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    root_pkg = node.module.split(".")[0].lower()
                    assert root_pkg not in forbidden_modules, f"Forbidden import from '{node.module}' in {py_file}"


# ===========================================================================
# 25. Security and Metadata Sanitization
# ===========================================================================


def test_25_security_and_metadata_sanitization(
    sample_synthesized_knowledge: SynthesizedKnowledge,
    sample_passages: List[EvidencePassage],
):
    """Verify that generated reports and metadata do not leak API keys or sensitive credentials."""
    builder = NativeReportBuilder(is_offline=True)
    report = builder.build_report(knowledge=sample_synthesized_knowledge, passages=sample_passages)

    serialized = report.model_dump_json()
    assert "sk-" not in serialized
    assert "api_key" not in serialized.lower()


# ===========================================================================
# 26. Markdown Rendering Verification
# ===========================================================================


def test_26_markdown_rendering_verification(
    sample_synthesized_knowledge: SynthesizedKnowledge,
    sample_passages: List[EvidencePassage],
):
    """Verify that to_markdown() generates clean Markdown compatible with frontend report reader."""
    builder = NativeReportBuilder(is_offline=True)
    report = builder.build_report(knowledge=sample_synthesized_knowledge, passages=sample_passages)
    md = report.to_markdown()

    assert md.startswith(f"# {report.title}")
    assert "## Abstract" in md
    assert "## Research Methodology & Evidential Basis" in md
    assert "## References" in md
    assert "[1]" in md
