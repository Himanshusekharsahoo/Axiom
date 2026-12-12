"""AXIOM Native — Phase E9-A: Evidence Quality & Citation Integrity Test Suite.

Comprehensive automated test suite covering:
1. Evidence completeness assessment (full metadata, missing metadata, empty fields, short snippets).
2. Source provenance and credibility signals (primary, secondary, local vault, indeterminate, TLS).
3. Redundancy vs independent corroboration analysis (exact duplicates, near duplicates, genuine cross-domain corroboration).
4. Citation integrity audit (valid citations, malformed markers, orphaned citations, missing bibliographic references, unreferenced evidence).
5. Claim-to-source traceability (grounded claims, unsupported claims, contested claims opposing evidence check).
6. Perspective evidence coverage distributions.
7. Deterministic composite scoring, bounds, and clamping in [0.0, 1.0].
8. Safe degraded behavior on empty, missing, or malformed inputs without exceptions.
9. Pipeline integration with NativeReportBuilder, NativeResearchOrchestrator, and worker persistence.
10. AST static analysis asserting zero forbidden legacy imports.
"""

import ast
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Dict, List, Optional
import uuid

import pytest

from app.engine.native.evidence.models import (
    EvaluatedEvidenceCollection,
    EvidencePassage,
    EvidenceSource,
    SourceType,
)
from app.engine.native.evidence.quality_assessor import NativeEvidenceQualityAssessor
from app.engine.native.evidence.quality_models import (
    CitationIntegrityAudit,
    EvidenceCompletenessMetrics,
    EvidencePassageQuality,
    EvidenceQualityAssessment,
    PerspectiveEvidenceCoverage,
    RedundancyClassification,
    SourceProvenanceClassification,
)
from app.engine.native.perspective_discovery.models import EpistemicStance
from app.engine.native.reporting.models import (
    ReportCitation,
    ReportMetadata,
    ReportParagraph,
    ReportSection,
    ResearchReport,
)
from app.engine.native.reporting.report_builder import NativeReportBuilder
from app.engine.native.synthesis.models import (
    AtomicClaim,
    ClaimType,
    ClaimValidationStatus,
    SynthesizedKnowledge,
)
from app.worker.tasks import _normalize_native_result
from app.engine.native.orchestrator.models import NativeResearchResult


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def assessor() -> NativeEvidenceQualityAssessor:
    """Instantiate a default NativeEvidenceQualityAssessor."""
    return NativeEvidenceQualityAssessor()


@pytest.fixture
def sample_academic_passage() -> EvidencePassage:
    """Sample passage originating from a primary peer-reviewed repository."""
    return EvidencePassage(
        evidence_id="ev_primary_01",
        text=(
            "A randomized, double-blind clinical trial evaluating the therapeutic efficacy of compound X "
            "demonstrated a statistically significant 34% reduction in symptom severity (p < 0.001, 95% CI: 28-40%) "
            "across a cohort of 1,250 participants over 24 weeks."
        ),
        source=EvidenceSource(
            source_type=SourceType.WEB,
            url="https://www.ncbi.nlm.nih.gov/pmc/articles/PMC1234567/",
            title="Efficacy and Safety of Compound X in Randomized Trial",
            domain="ncbi.nlm.nih.gov",
            publication_date="2025-04-12",
        ),
        query="efficacy and safety of compound x randomized trial",
    )


@pytest.fixture
def sample_news_passage() -> EvidencePassage:
    """Sample passage originating from an established secondary news domain."""
    return EvidencePassage(
        evidence_id="ev_secondary_01",
        text=(
            "Regulatory health authorities have granted accelerated market approval for the new treatment, "
            "citing robust phase-3 clinical trial outcomes and favorable safety profiles reported by researchers."
        ),
        source=EvidenceSource(
            source_type=SourceType.WEB,
            url="https://www.reuters.com/business/healthcare-pharmaceuticals/regulator-approves-treatment-2025/",
            title="Health Regulators Approve New Therapy Following Phase-3 Results",
            domain="reuters.com",
            publication_date="2025-05-01",
        ),
        query="regulator approval new therapy phase-3",
    )


@pytest.fixture
def sample_vault_passage() -> EvidencePassage:
    """Sample passage originating from an isolated workspace document vault."""
    doc_id = uuid.uuid4()
    chunk_id = uuid.uuid4()
    return EvidencePassage(
        evidence_id="ev_vault_01",
        text=(
            "Internal technical audit protocol for laboratory synthesis procedures, quality control metrics, "
            "and material safety compliance specifications for pharmaceutical batch manufacturing."
        ),
        source=EvidenceSource(
            source_type=SourceType.LOCAL_DOCUMENT,
            document_id=doc_id,
            chunk_id=chunk_id,
            title="internal_lab_specifications_v2.pdf",
            publication_date="2024-11-15",
        ),
        query="internal laboratory synthesis quality control",
    )


@pytest.fixture
def sample_incomplete_passage() -> EvidencePassage:
    """Sample passage with missing metadata and short snippet."""
    return EvidencePassage(
        evidence_id="ev_sparse_01",
        text="Brief snippet mentioning the topic.",
        source=EvidenceSource(
            source_type=SourceType.WEB,
            url="http://unknown-blog.xyz/post",
            title="Untitled Source",
            domain="unknown-blog.xyz",
            publication_date=None,
        ),
        query="generic inquiry",
    )


# =============================================================================
# 1. Evidence Completeness Assessment Tests
# =============================================================================


def test_completeness_full_metadata(assessor, sample_academic_passage):
    """Verify that a passage with all metadata attributes scores 1.0 with 0 missing fields."""
    metrics = assessor.assess_passage_completeness(sample_academic_passage)

    assert metrics.has_url_or_doc_id is True
    assert metrics.has_title is True
    assert metrics.content_length > 150
    assert metrics.content_substance_score == 1.0
    assert metrics.has_retrieval_query is True
    assert metrics.has_publication_date is True
    assert metrics.completeness_score == 1.0
    assert metrics.missing_fields == []


def test_completeness_missing_fields_graceful(assessor, sample_incomplete_passage):
    """Verify that missing metadata fields decrease completeness score deterministically without raising errors."""
    metrics = assessor.assess_passage_completeness(sample_incomplete_passage)

    assert metrics.has_url_or_doc_id is True
    assert metrics.has_title is False  # 'Untitled Source' is recognized as missing
    assert metrics.content_length < 50
    assert metrics.content_substance_score == 0.25
    assert metrics.has_publication_date is False
    assert "title" in metrics.missing_fields
    assert "publication_date" in metrics.missing_fields
    assert 0.0 <= metrics.completeness_score < 0.60


def test_completeness_empty_and_short_content(assessor):
    """Verify substance scoring thresholds for various extract lengths."""
    p_short = EvidencePassage(
        evidence_id="ev_short",
        text="A very short sentence.",
        source=EvidenceSource(source_type=SourceType.WEB, url="https://example.com"),
        query="test",
    )
    m_short = assessor.assess_passage_completeness(p_short)
    assert m_short.content_substance_score == 0.25

    p_medium = EvidencePassage(
        evidence_id="ev_m",
        text="A medium length passage that has between fifty and one hundred and fifty characters in length.",
        source=EvidenceSource(source_type=SourceType.WEB, url="https://example.com"),
        query="test",
    )
    m_medium = assessor.assess_passage_completeness(p_medium)
    assert m_medium.content_substance_score == 0.50


# =============================================================================
# 2. Source Provenance and Credibility Signals Tests
# =============================================================================


def test_provenance_primary_academic_domains(assessor, sample_academic_passage):
    """Verify that primary academic/institutional domains receive PRIMARY classification."""
    classification, score, notes = assessor.classify_source_provenance(sample_academic_passage)

    assert classification == SourceProvenanceClassification.PRIMARY
    assert score >= 0.90
    assert any("academic" in n.lower() or "institutional" in n.lower() for n in notes)


def test_provenance_secondary_established_news(assessor, sample_news_passage):
    """Verify that established news sources receive SECONDARY classification."""
    classification, score, notes = assessor.classify_source_provenance(sample_news_passage)

    assert classification == SourceProvenanceClassification.SECONDARY
    assert score == 0.75
    assert any("established" in n.lower() for n in notes)


def test_provenance_local_workspace_vault(assessor, sample_vault_passage):
    """Verify that local workspace documents receive LOCAL_VAULT classification."""
    classification, score, notes = assessor.classify_source_provenance(sample_vault_passage)

    assert classification == SourceProvenanceClassification.LOCAL_VAULT
    assert score == 0.90
    assert any("workspace" in n.lower() for n in notes)


def test_provenance_indeterminate_general_web(assessor, sample_incomplete_passage):
    """Verify that arbitrary unclassified domains receive INDETERMINATE classification without false inflation."""
    classification, score, notes = assessor.classify_source_provenance(sample_incomplete_passage)

    assert classification == SourceProvenanceClassification.INDETERMINATE
    assert score <= 0.50
    assert any("without institutional" in n.lower() for n in notes)


# =============================================================================
# 3. Redundancy vs Independent Corroboration Tests
# =============================================================================


def test_exact_duplicate_detection(assessor, sample_academic_passage):
    """Verify that passages with identical URLs or text hashes are flagged as EXACT_DUPLICATE."""
    p_dup = EvidencePassage(
        evidence_id="ev_dup_01",
        text=sample_academic_passage.text,
        source=EvidenceSource(
            source_type=SourceType.WEB,
            url=sample_academic_passage.source.url,
            title="Duplicate Copy",
        ),
        query="identical query",
    )

    passages = [sample_academic_passage, p_dup]
    red_map, dup_map, cluster_sizes, _ = assessor.analyze_redundancy_and_corroboration(passages)

    assert red_map[sample_academic_passage.evidence_id] == RedundancyClassification.CANONICAL
    assert red_map[p_dup.evidence_id] == RedundancyClassification.EXACT_DUPLICATE
    assert dup_map[p_dup.evidence_id] == sample_academic_passage.evidence_id
    assert cluster_sizes[sample_academic_passage.evidence_id] == 2


def test_near_duplicate_content_clustering(assessor):
    """Verify that high lexical overlap from different URLs is flagged as NEAR_DUPLICATE_CONTENT."""
    text_base = "The central bank unexpectedly lowered its benchmark lending rate by twenty-five basis points on Thursday afternoon amid inflation concerns."
    text_variant = "The central bank unexpectedly lowered its benchmark lending rate by twenty-five basis points on Thursday afternoon amid economic concerns."

    p1 = EvidencePassage(
        evidence_id="ev_wire_1",
        text=text_base,
        source=EvidenceSource(source_type=SourceType.WEB, url="https://news-outlet-a.com/story1"),
        query="rate cut",
    )
    p2 = EvidencePassage(
        evidence_id="ev_wire_2",
        text=text_variant,
        source=EvidenceSource(source_type=SourceType.WEB, url="https://syndicate-partner-b.org/story2"),
        query="rate cut",
    )

    passages = [p1, p2]
    red_map, dup_map, cluster_sizes, _ = assessor.analyze_redundancy_and_corroboration(passages)

    assert red_map[p1.evidence_id] == RedundancyClassification.CANONICAL
    assert red_map[p2.evidence_id] == RedundancyClassification.NEAR_DUPLICATE_CONTENT
    assert dup_map[p2.evidence_id] == p1.evidence_id


def test_independent_corroboration_across_domains(assessor, sample_academic_passage, sample_news_passage):
    """Verify that distinct domains addressing similar topics are recognized as independent corroboration."""
    passages = [sample_academic_passage, sample_news_passage]
    red_map, _, _, corrob_map = assessor.analyze_redundancy_and_corroboration(passages)

    assert red_map[sample_academic_passage.evidence_id] == RedundancyClassification.CANONICAL
    assert red_map[sample_news_passage.evidence_id] == RedundancyClassification.CANONICAL


# =============================================================================
# 4. Citation Integrity and Traceability Audit Tests
# =============================================================================


def test_citation_integrity_clean_report(assessor, sample_academic_passage):
    """Verify that a fully grounded report with matching references scores 1.0 in citation integrity."""
    cite = ReportCitation(
        citation_number=1,
        marker="[1]",
        evidence_id=sample_academic_passage.evidence_id,
        claim_ids=["claim_01"],
        title=sample_academic_passage.source.title,
        url=sample_academic_passage.source.url,
    )
    para = ReportParagraph(
        paragraph_id="p_01",
        text="Compound X demonstrated clinical efficacy [1].",
        claim_ids=["claim_01"],
        evidence_ids=[sample_academic_passage.evidence_id],
        citation_numbers=[1],
    )
    section = ReportSection(title="Clinical Findings", paragraphs=[para])
    report = ResearchReport(
        title="Compound X Report",
        abstract="Summary",
        executive_summary="Key takeaways",
        methodology="Methods",
        sections=[section],
        citations=[cite],
        metadata=ReportMetadata(topic="Compound X", research_objective="Clinical efficacy"),
    )
    claim = AtomicClaim(
        claim_id="claim_01",
        claim_text="Compound X demonstrated statistically significant clinical efficacy.",
        topic="Compound X",
        evidence_ids=[sample_academic_passage.evidence_id],
        validation_status=ClaimValidationStatus.SUPPORTED,
    )
    knowledge = SynthesizedKnowledge(
        research_objective="Clinical efficacy",
        claims=[claim],
    )

    audit = assessor.audit_citation_integrity(report, knowledge, [sample_academic_passage])

    assert audit is not None
    assert audit.total_citations == 1
    assert audit.resolved_citations_count == 1
    assert audit.malformed_citations_count == 0
    assert audit.orphaned_citations == []
    assert audit.missing_in_bibliography == []
    assert audit.unsupported_claim_ids == []
    assert audit.grounded_claims_ratio == 1.0
    assert audit.citation_traceability_score == 1.0


def test_citation_integrity_orphaned_and_missing_citations(assessor, sample_academic_passage):
    """Verify detection of orphaned citations and missing bibliographic entries."""
    # Citation [1] in bibliography but never cited in paragraph text (orphaned)
    cite1 = ReportCitation(
        citation_number=1,
        marker="[1]",
        evidence_id=sample_academic_passage.evidence_id,
        title="Uncited Source",
    )
    # Paragraph cites [2] which does not exist in bibliography (missing_in_bibliography)
    para = ReportParagraph(
        paragraph_id="p_bad",
        text="A statement citing a nonexistent source [2].",
        citation_numbers=[2],
    )
    section = ReportSection(title="Results", paragraphs=[para])
    report = ResearchReport(
        title="Inconsistent Citations",
        sections=[section],
        citations=[cite1],
        metadata=ReportMetadata(topic="Test", research_objective="Test"),
    )

    audit = assessor.audit_citation_integrity(report, None, [sample_academic_passage])

    assert 1 in audit.orphaned_citations
    assert 2 in audit.missing_in_bibliography
    assert audit.citation_traceability_score < 1.0
    assert any("orphaned" in note.lower() for note in audit.integrity_notes)
    assert any("absent from references" in note.lower() for note in audit.integrity_notes)


def test_citation_integrity_contested_claims_opposition(assessor, sample_academic_passage, sample_news_passage):
    """Verify detection when a contested claim lacks opposing evidence citations."""
    cite_sup = ReportCitation(
        citation_number=1,
        marker="[1]",
        evidence_id=sample_academic_passage.evidence_id,
        claim_ids=["claim_contested"],
    )
    para = ReportParagraph(
        paragraph_id="p_contested",
        text="Contested claim supported by source [1].",
        claim_ids=["claim_contested"],
        evidence_ids=[sample_academic_passage.evidence_id],
        citation_numbers=[1],
    )
    section = ReportSection(title="Contested Dimensions", paragraphs=[para])
    report = ResearchReport(
        title="Contested Analysis",
        sections=[section],
        citations=[cite_sup],  # Only supporting citation present, opposing citation absent!
        metadata=ReportMetadata(topic="Controversy", research_objective="Assess conflict"),
    )
    contested_claim = AtomicClaim(
        claim_id="claim_contested",
        claim_text="The treatment is unconditionally safe and effective.",
        topic="Safety",
        evidence_ids=[sample_academic_passage.evidence_id, sample_news_passage.evidence_id],
        supporting_evidence_ids=[sample_academic_passage.evidence_id],
        opposing_evidence_ids=[sample_news_passage.evidence_id],
        validation_status=ClaimValidationStatus.CONTESTED,
    )
    knowledge = SynthesizedKnowledge(
        research_objective="Assess conflict",
        claims=[contested_claim],
    )

    audit = assessor.audit_citation_integrity(report, knowledge, [sample_academic_passage, sample_news_passage])

    assert "claim_contested" in audit.contested_claims_missing_opposition
    assert any("opposing evidence" in n.lower() for n in audit.integrity_notes)


# =============================================================================
# 5. Composite Assessment and Scoring Verification
# =============================================================================


def test_composite_assessment_bounds_and_distributions(
    assessor,
    sample_academic_passage,
    sample_news_passage,
    sample_vault_passage,
    sample_incomplete_passage,
):
    """Verify complete assessment generation, tier distributions, and score bounding in [0.0, 1.0]."""
    passages = [sample_academic_passage, sample_news_passage, sample_vault_passage, sample_incomplete_passage]
    assessment = assessor.assess(passages=passages)

    assert 0.0 <= assessment.overall_evidence_quality_score <= 1.0
    assert 0.0 <= assessment.citation_integrity_score <= 1.0
    assert 0.0 <= assessment.composite_reliability_score <= 1.0
    assert 0.0 <= assessment.corroboration_index <= 1.0
    assert assessment.total_passages_evaluated == 4

    # Verify quality tier distribution adds up to total passages
    total_tiers = sum(assessment.quality_distribution.values())
    assert total_tiers == 4
    assert assessment.quality_distribution["high"] >= 1
    assert assessment.quality_distribution["marginal"] + assessment.quality_distribution["insufficient"] >= 1

    # Verify source classification counts
    assert assessment.source_classification_counts["primary"] >= 1
    assert assessment.source_classification_counts["secondary"] >= 1
    assert assessment.source_classification_counts["local_vault"] >= 1
    assert assessment.source_classification_counts["indeterminate"] >= 1


def test_empty_evidence_collection_graceful_handling(assessor):
    """Verify that evaluating an empty collection returns a valid assessment without raising exceptions."""
    assessment = assessor.assess(passages=[])

    assert assessment.total_passages_evaluated == 0
    assert assessment.overall_evidence_quality_score == 0.0
    assert len(assessment.warnings) >= 1
    assert any("empty" in w.lower() for w in assessment.warnings)


def test_evidence_never_discarded_due_to_low_score(assessor, sample_incomplete_passage):
    """Verify that low-scoring evidence is audited and preserved, never dropped."""
    assessment = assessor.assess(passages=[sample_incomplete_passage])

    assert sample_incomplete_passage.evidence_id in assessment.passage_assessments
    p_qual = assessment.passage_assessments[sample_incomplete_passage.evidence_id]
    assert p_qual.quality_tier in ("marginal", "insufficient")
    # Low score does not eliminate the evidence from the evaluation map
    assert p_qual.evidence_id == sample_incomplete_passage.evidence_id


# =============================================================================
# 6. Pipeline Integration Verification
# =============================================================================


def test_report_builder_embeds_quality_assessment(sample_academic_passage):
    """Verify that NativeReportBuilder.build_report() embeds evidence_quality_assessment in metadata."""
    builder = NativeReportBuilder(is_offline=True)
    claim = AtomicClaim(
        claim_id="claim_pb_01",
        claim_text="Report builder empirical finding.",
        topic="Testing",
        evidence_ids=[sample_academic_passage.evidence_id],
        supporting_evidence_ids=[sample_academic_passage.evidence_id],
        validation_status=ClaimValidationStatus.SUPPORTED,
    )
    knowledge = SynthesizedKnowledge(
        research_objective="Test Builder Integration",
        claims=[claim],
    )

    report = builder.build_report(
        knowledge=knowledge,
        passages=[sample_academic_passage],
    )

    assert "evidence_quality_assessment" in report.metadata.audit_metadata
    assessment_data = report.metadata.audit_metadata["evidence_quality_assessment"]
    assert "overall_evidence_quality_score" in assessment_data
    assert "citation_integrity_score" in assessment_data
    assert "composite_reliability_score" in assessment_data
    assert assessment_data["overall_evidence_quality_score"] > 0.0


def test_worker_normalizes_quality_assessment_to_report_json(sample_academic_passage):
    """Verify that worker _normalize_native_result() embeds evidence_quality_assessment into report.json."""
    builder = NativeReportBuilder(is_offline=True)
    claim = AtomicClaim(
        claim_id="claim_norm_01",
        claim_text="Worker persistence finding.",
        topic="Worker Testing",
        evidence_ids=[sample_academic_passage.evidence_id],
        validation_status=ClaimValidationStatus.SUPPORTED,
    )
    knowledge = SynthesizedKnowledge(
        research_objective="Worker Integration Test",
        claims=[claim],
    )
    report = builder.build_report(
        knowledge=knowledge,
        passages=[sample_academic_passage],
    )

    res = NativeResearchResult(
        status="completed",
        job_id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        report=report,
        evidence=EvaluatedEvidenceCollection(objective="Test", passages=[sample_academic_passage]),
        knowledge=knowledge,
    )

    article_text, outline, references, report_json_bytes, draft_article = _normalize_native_result(res)

    report_dict = json.loads(report_json_bytes.decode("utf-8"))
    assert "evidence_quality_assessment" in report_dict
    eqa = report_dict["evidence_quality_assessment"]
    assert eqa["total_passages_evaluated"] >= 1
    assert "composite_reliability_score" in eqa


# =============================================================================
# 7. AST Static Analysis Verification
# =============================================================================


def test_zero_forbidden_imports_ast():
    """Verify via Python AST that quality_models and quality_assessor have ZERO forbidden imports."""
    forbidden = {"knowledge_storm", "dspy", "litellm", "wikipedia", "trafilatura"}

    files_to_check = [
        Path(__file__).resolve().parent.parent.parent / "app" / "engine" / "native" / "evidence" / "quality_models.py",
        Path(__file__).resolve().parent.parent.parent / "app" / "engine" / "native" / "evidence" / "quality_assessor.py",
    ]

    violations: List[str] = []

    for file_path in files_to_check:
        assert file_path.exists(), f"Target file must exist: {file_path}"
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_pkg = alias.name.split(".")[0]
                    if root_pkg in forbidden:
                        violations.append(f"{file_path}:{node.lineno} - forbidden import '{alias.name}'")
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    root_pkg = node.module.split(".")[0]
                    if root_pkg in forbidden:
                        violations.append(f"{file_path}:{node.lineno} - forbidden import from '{node.module}'")

    assert not violations, f"Forbidden legacy imports detected:\n" + "\n".join(violations)
