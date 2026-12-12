from __future__ import annotations

import uuid

from app.engine.native.coverage.assessor import NativeCoverageAssessor
from app.engine.native.criterion_semantics import (
    has_security_tenant_concept,
    has_security_vulnerability_evidence,
    is_security_tenant_criterion,
)
from app.engine.native.evidence.models import EvidencePassage, EvidenceSource
from app.engine.native.evidence.semantics import (
    is_index_or_toc_noise,
    is_non_propositional_or_walkthrough,
)
from app.engine.native.reporting.citation_renderer import NativeCitationRenderer
from app.engine.native.reporting.models import ReportMetadata, ResearchReport
from app.engine.native.reporting.section_generator import NativeSectionGenerator
from app.engine.native.synthesis.claim_extractor import NativeClaimExtractor, _is_meaningful_claim_sentence
from app.engine.native.synthesis.models import AtomicClaim


def _passage(text: str, *, evidence_id: str = "ev_security") -> EvidencePassage:
    return EvidencePassage(
        evidence_id=evidence_id,
        text=text,
        source=EvidenceSource(
            source_type="local_document",
            document_id=uuid.UUID("8bbf02e4-e835-4e6e-b58e-4229590c8668"),
            chunk_id=uuid.UUID("ebafc53e-1e80-43ce-bedd-8718f92e44cb"),
            title="Database Manual",
            provenance_metadata={"page_number": 37},
        ),
        query="security vulnerabilities and failure modes",
        retrieval_method="lexical_bm25",
    )


def test_section_cross_reference_fragments_are_filtered_without_rejecting_prose() -> None:
    fragments = (
        'Section 20.5.5, “Support For IPv6...”',
        'Section 15.2.12, “REPLACE Statement”',
        "Selecting addresses Section 20.5.5 Support For IPv6",
        'Selecting addresses for distributed recovery endpoints Section 20.5.5, “Support For IPv6...”',
    )
    for text in fragments:
        assert is_index_or_toc_noise(text)
        assert is_non_propositional_or_walkthrough(text)
        assert not _is_meaningful_claim_sentence(text)

    substantive = (
        "To enable IPv6, configure the server listen address and permit the client network in the host rules."
    )
    replace_explanation = (
        "The REPLACE statement removes a conflicting row before inserting the new row, so it can invoke delete triggers."
    )
    section_citing_prose = (
        "PostgreSQL applies the policy to each row; Section 20.1 describes the host authentication configuration."
    )
    for text in (substantive, replace_explanation, section_citing_prose):
        assert not is_index_or_toc_noise(text)
        assert not is_non_propositional_or_walkthrough(text)
        assert _is_meaningful_claim_sentence(text)


def test_navigation_fragments_do_not_reenter_claim_extraction() -> None:
    passage = _passage(
        'LOAD DATA ... REPLACE Section 15.2.12, “REPLACE Statement”. '
        "The REPLACE statement removes a conflicting row before inserting the new row."
    )
    claims = NativeClaimExtractor(is_offline=True).extract_claims([passage])
    assert claims
    assert all("Section 15.2.12" not in claim.claim_text for claim in claims)
    assert any("removes a conflicting row" in claim.claim_text for claim in claims)


def test_citation_snippet_selects_verbatim_support_and_preserves_provenance() -> None:
    text = (
        "Table of Contents: Overview ........ 2. Indexing ........ 8. "
        "PostgreSQL row-level security policies restrict each query to rows belonging to the current tenant. "
        "The database applies these policies during normal row access."
    )
    passage = _passage(text, evidence_id="ev_citation")
    renderer = NativeCitationRenderer()
    number = renderer.register_evidence(
        evidence_id=passage.evidence_id,
        claim_id="claim_rls",
        passage=passage,
        claim_text="PostgreSQL row-level security policies restrict queries to the current tenant's rows.",
    )
    citation = renderer.get_all_citations()[0]

    assert number == 1
    assert citation.snippet
    assert "row-level security policies restrict each query" in citation.snippet
    assert "Table of Contents" not in citation.snippet
    assert citation.snippet in text
    assert citation.document_id == str(passage.source.document_id)
    assert citation.chunk_id == str(passage.source.chunk_id)
    assert citation.page_number == 37
    # Report/API serialization uses the same citation value; article references retain its marker.
    assert citation.model_dump(mode="json")["snippet"] == citation.snippet
    report = ResearchReport(
        title="Tenant isolation findings",
        citations=renderer.get_all_citations(),
        metadata=ReportMetadata(topic="tenant isolation", research_objective="Assess tenant isolation evidence"),
    )
    assert report.get_citation_by_number(1).snippet == citation.snippet
    assert citation.marker in report.to_markdown()


def test_citation_snippet_falls_back_to_verbatim_substantive_sentence_without_offsets() -> None:
    text = (
        'Table of Contents: Overview ........ 2. Section 8.2.10, “Using Roles”. '
        "Database roles limit which users can read tenant-owned records."
    )
    passage = _passage(text, evidence_id="ev_fallback")
    renderer = NativeCitationRenderer()
    renderer.register_evidence(passage.evidence_id, passage=passage)
    citation = renderer.get_all_citations()[0]
    assert citation.snippet == "Database roles limit which users can read tenant-owned records."
    assert citation.snippet in text
    assert citation.page_number == 37


def test_security_failure_criterion_requires_concrete_risk_in_supporting_sentence() -> None:
    criterion = "Security Vulnerabilities & Failure Modes"
    unrelated = (
        "Security is discussed in the overview. Transaction serialization failures preserve guarantees, "
        "while monitoring models track ordinary concurrency behavior."
    )
    valid = (
        "A misconfigured authorization rule exposes tenant records to unauthorized users."
    )
    assert not has_security_vulnerability_evidence(unrelated)
    assert has_security_vulnerability_evidence(valid)

    dimension = {
        "dimension_id": "dim_req_security_failure",
        "name": criterion,
        "description": "Concrete security weaknesses, attack surfaces, misconfiguration, and privilege failures.",
        "category": "requested_criterion",
        "associated_questions": [],
        "suggested_keywords": [],
    }
    assessor = NativeCoverageAssessor(is_offline=True)
    records = assessor._map_evidence_to_dimensions(
        dimensions=[dimension],
        passages=[_passage(unrelated, evidence_id="ev_generic"), _passage(valid, evidence_id="ev_valid")],
        redundant_evidence_map={},
        evidence_quality_map={},
        evidence_authority_map={},
        contradicted_evidence_ids=set(),
        knowledge=None,
    )
    assert {m.evidence_id for m in records[0].evidence_mappings} == {"ev_valid"}
    missing_records = assessor._map_evidence_to_dimensions(
        dimensions=[dimension],
        passages=[_passage(unrelated, evidence_id="ev_generic_only")],
        redundant_evidence_map={},
        evidence_quality_map={},
        evidence_authority_map={},
        contradicted_evidence_ids=set(),
        knowledge=None,
    )
    assert missing_records[0].status.value == "unassessed"

    generator = NativeSectionGenerator(citation_renderer=NativeCitationRenderer())
    direct, concepts = generator._criterion_concept_patterns(criterion)
    generic_claim = AtomicClaim(
        claim_text="Transaction serialization failures preserve model guarantees during concurrency monitoring.",
        topic="database behavior",
        metadata={"section_heading": "Security Vulnerabilities and Failure Modes"},
    )
    valid_claim = AtomicClaim(
        claim_text="A security vulnerability occurs when a misconfigured authorization rule exposes tenant records to unauthorized users.",
        topic="database security",
    )
    assert generator._score_claim_for_criterion(generic_claim, direct, concepts, dim_name=criterion) == 0
    assert generator._score_claim_for_criterion(valid_claim, direct, concepts, dim_name=criterion) > 0
    navigation_claim = AtomicClaim(
        claim_text='Section 15.2.12, “REPLACE Statement”',
        topic="database security",
    )
    assert generator._score_claim_for_criterion(navigation_claim, direct, concepts, dim_name=criterion) == 0


def test_existing_security_architecture_and_access_control_matchers_remain_available() -> None:
    assert is_security_tenant_criterion("Security Architecture & Tenant Access Control")
    assert has_security_tenant_concept(
        "Row-level security policies enforce tenant-specific access restrictions."
    )
