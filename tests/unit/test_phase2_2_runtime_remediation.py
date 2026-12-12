"""Regression tests for Phase 2.2 Targeted Runtime Defect Remediation."""

import uuid

import pytest

from app.engine.native.coverage.assessor import NativeCoverageAssessor
from app.engine.native.coverage.models import CoverageStatus
from app.engine.native.evidence.evaluator import NativeEvidenceEvaluator
from app.engine.native.evidence.models import (
    EvaluatedEvidenceCollection,
    EvidencePassage,
    EvidenceSource,
    SourceType,
)
from app.engine.native.evidence.quality_assessor import NativeEvidenceQualityAssessor
from app.engine.native.evidence.semantics import (
    canonical_work_identity_key,
    document_identity_key,
    verify_sentence_opposition,
)
from app.engine.native.perspective_discovery import DomainAnalyzer
from app.engine.native.planning.models import RetrievalBudget
from app.engine.native.planning.planner import NativeResearchPlanner
from app.engine.native.perspective_discovery.adapter import PerspectiveProviderAdapter
from app.engine.native.perspective_discovery.engine import NativePerspectiveDiscoveryEngine
from app.engine.native.reporting.citation_renderer import NativeCitationRenderer
from app.engine.native.reporting.report_builder import NativeReportBuilder
from app.engine.native.synthesis.claim_extractor import NativeClaimExtractor
from app.engine.native.synthesis.claim_validator import NativeClaimValidator
from app.engine.native.synthesis.models import (
    AtomicClaim,
    ClaimType,
    ClaimValidationStatus,
    SynthesizedKnowledge,
)
from app.engine.native.synthesis.text_preprocessor import preprocess_evidence_text
from app.engine.native.verification.models import VerificationStatus
from app.engine.native.verification.verifier import NativeSemanticClaimVerifier
from app.worker.tasks import _build_native_research_request


def _make_passage(
    evidence_id: str,
    text: str,
    *,
    title: str = "PostgreSQL 19 Documentation",
    original_filename: str | None = None,
    domain: str = "local_vault",
    url: str | None = None,
    doc_id: uuid.UUID | None = None,
    chunk_id: uuid.UUID | None = None,
    retrieval_method: str = "vector_cosine",
    retrieval_score: float = 0.78,
    source_type: SourceType = SourceType.LOCAL_DOCUMENT,
) -> EvidencePassage:
    return EvidencePassage(
        evidence_id=evidence_id,
        text=text,
        source=EvidenceSource(
            source_type=source_type,
            title=title,
            original_filename=original_filename,
            domain=domain,
            url=url,
            document_id=doc_id or uuid.uuid4(),
            chunk_id=chunk_id or uuid.uuid4(),
            publication_date="2025-01-15",
            provenance_metadata={
                "original_filename": original_filename,
                "chunk_index": 0,
                "page_number": 12,
            }
            if original_filename
            else {"chunk_index": 0, "page_number": 12},
        ),
        query="Compare PostgreSQL and MySQL",
        retrieval_method=retrieval_method,
        retrieval_score=retrieval_score,
    )


# ===========================================================================
# P0-1: Scope-Aware Contradiction Elimination & Genuine Contradiction Detection
# ===========================================================================


def test_p0_1_false_contradictions_eliminated_across_e4_e5_e9b():
    """SPATIAL exceptions, NDB/MyISAM scope, SQL walkthroughs, and MySQL vs Postgres never trigger false contradictions."""
    pg_doc = uuid.uuid4()
    mysql_doc = uuid.uuid4()

    p_general_iso = _make_passage(
        "ev_pg_iso",
        "PostgreSQL MVCC ensures readers never block writers during REPEATABLE READ transaction isolation.",
        title="postgresql-19-A4.pdf",
        original_filename="postgresql-19-A4.pdf",
        doc_id=pg_doc,
    )
    p_mysql_spatial = _make_passage(
        "ev_mysql_spatial",
        "To handle locking for operations involving SPATIAL indexes, next-key locking does not work well to support REPEATABLE READ or SERIALIZABLE transaction isolation.",
        title="refman-8.4-en.a4-0001-3000.pdf",
        original_filename="refman-8.4-en.a4-0001-3000.pdf",
        doc_id=mysql_doc,
    )
    p_mysql_walkthrough = _make_passage(
        "ev_mysql_walk",
        "Then, the second transaction executes: UPDATE accounts SET balance = balance + 100.00 WHERE acctnum = 22222.",
        title="refman-8.4-en.a4-0001-3000.pdf",
        original_filename="refman-8.4-en.a4-0001-3000.pdf",
        doc_id=mysql_doc,
    )
    p_mysql_ndb = _make_passage(
        "ev_mysql_ndb",
        "NDB storage engine does not support foreign keys under the same locking semantics as InnoDB.",
        title="refman-8.4-en.a4-3001-6056.pdf",
        original_filename="refman-8.4-en.a4-3001-6056.pdf",
        doc_id=uuid.uuid4(),
    )
    p_innodb = _make_passage(
        "ev_innodb_fk",
        "InnoDB supports foreign keys and row-level locking during concurrent ACID transactions.",
        title="refman-8.4-en.a4-0001-3000.pdf",
        original_filename="refman-8.4-en.a4-0001-3000.pdf",
        doc_id=mysql_doc,
    )

    passages = [p_general_iso, p_mysql_spatial, p_mysql_walkthrough, p_mysql_ndb, p_innodb]
    evaluator = NativeEvidenceEvaluator()
    eval_coll = evaluator.evaluate_collection(
        EvaluatedEvidenceCollection(objective="Compare PostgreSQL and MySQL", passages=passages)
    )
    assert eval_coll.contradictions == []

    validator = NativeClaimValidator(is_offline=True)
    claim_iso = AtomicClaim(
        claim_id="cl_iso",
        claim_text="InnoDB supports next-key locking for REPEATABLE READ transaction isolation.",
        topic="Locking",
        claim_type=ClaimType.DESCRIPTIVE,
        evidence_ids=["ev_innodb_fk"],
        metadata={"originating_passage_id": "ev_innodb_fk"},
    )
    val_res, links = validator.validate_claim(claim_iso, passages, contradiction_groups=eval_coll.contradictions)
    assert val_res.validation_status != ClaimValidationStatus.CONTESTED
    assert val_res.opposing_evidence_ids == []

    verifier = NativeSemanticClaimVerifier(is_offline=True)
    ver_rec = verifier.verify_claim(
        claim_id="cl_iso",
        claim_text=claim_iso.claim_text,
        evidence_passages=passages,
        originating_evidence_id="ev_innodb_fk",
        opposing_evidence_ids=val_res.opposing_evidence_ids,
        e5_validation_status=val_res.validation_status.value,
    )
    assert ver_rec.status != VerificationStatus.CONTRADICTED


def test_p0_1_genuine_same_scope_contradiction_detected_end_to_end():
    """True propositional opposition within the same system and scope must still be flagged."""
    p_pos = _make_passage(
        "ev_pos",
        "PostgreSQL supports concurrent MVCC snapshots without read-write lock blocking.",
        title="postgresql-19-A4.pdf",
        original_filename="postgresql-19-A4.pdf",
        doc_id=uuid.uuid4(),
    )
    p_neg = _make_passage(
        "ev_neg",
        "PostgreSQL does not support concurrent MVCC snapshots without read-write lock blocking.",
        title="independent-db-audit-2025.pdf",
        original_filename="independent-db-audit-2025.pdf",
        doc_id=uuid.uuid4(),
    )
    is_opp, reason = verify_sentence_opposition(
        p_pos.text,
        p_neg.text,
        claim_source=p_pos.source,
        passage_source=p_neg.source,
    )
    assert is_opp is True
    assert "polarity" in reason.lower()

    evaluator = NativeEvidenceEvaluator()
    eval_coll = evaluator.evaluate_collection(
        EvaluatedEvidenceCollection(objective="PostgreSQL MVCC", passages=[p_pos, p_neg])
    )
    assert len(eval_coll.contradictions) == 1

    validator = NativeClaimValidator(is_offline=True)
    claim = AtomicClaim(
        claim_id="cl_mvcc_opp",
        claim_text=p_pos.text,
        topic="MVCC",
        claim_type=ClaimType.DESCRIPTIVE,
        evidence_ids=["ev_pos"],
        metadata={"originating_passage_id": "ev_pos"},
    )
    val_res, _ = validator.validate_claim(claim, [p_pos, p_neg], contradiction_groups=eval_coll.contradictions)
    assert val_res.validation_status == ClaimValidationStatus.CONTESTED
    assert val_res.opposing_evidence_ids == ["ev_neg"]

    verifier = NativeSemanticClaimVerifier(is_offline=True)
    rec = verifier.verify_claim(
        claim_id=claim.claim_id,
        claim_text=claim.claim_text,
        evidence_passages=[p_pos, p_neg],
        originating_evidence_id="ev_pos",
        opposing_evidence_ids=val_res.opposing_evidence_ids,
        e5_validation_status=val_res.validation_status.value,
    )
    assert rec.status == VerificationStatus.CONTRADICTED
    assert len(rec.contradicted_aspects) >= 1


# ===========================================================================
# P0-2: E9-B contradicted_aspects Non-Empty & opposing_evidence_ids Honored
# ===========================================================================


def test_p0_2_contradicted_with_support_disagreement_populates_contradicted_aspects():
    """has_disagreement (support + contradiction) must never leave contradicted_aspects empty."""
    p_orig = _make_passage(
        "ev_1",
        "PostgreSQL query planner uses parallel index scans and hash joins for large tables.",
        title="Doc A",
        doc_id=uuid.uuid4(),
    )
    p_sup = _make_passage(
        "ev_2",
        "PostgreSQL query planner uses parallel index scans and hash joins in OLAP benchmarks.",
        title="Doc B",
        doc_id=uuid.uuid4(),
    )
    p_opp = _make_passage(
        "ev_3",
        "PostgreSQL query planner does not use parallel index scans for encrypted heap blocks.",
        title="Doc C",
        doc_id=uuid.uuid4(),
    )
    verifier = NativeSemanticClaimVerifier(is_offline=True)
    rec = verifier.verify_claim(
        claim_id="cl_disagree",
        claim_text="PostgreSQL query planner uses parallel index scans and hash joins.",
        evidence_passages=[p_orig, p_sup, p_opp],
        originating_evidence_id="ev_1",
        opposing_evidence_ids=["ev_3"],
        e5_validation_status="contested",
    )
    assert rec.status == VerificationStatus.CONTRADICTED
    assert rec.has_source_disagreement is True
    assert len(rec.contradicted_aspects) >= 1


# ===========================================================================
# P1-3: Canonical Work Identity & Document Attribution
# ===========================================================================


def test_p1_3_multipart_pdf_collapsed_and_distinct_manuals_counted_separately():
    """MySQL 8.4 Part 1 & Part 2 merge to 1 canonical work; PostgreSQL 19 adds a 2nd independent work."""
    p_mysql_1 = _make_passage(
        "ev_m1",
        "MySQL InnoDB provides ACID transactions and row-level locking for concurrency control.",
        title="refman-8.4-en.a4-0001-3000.pdf",
        original_filename="refman-8.4-en.a4-0001-3000.pdf",
        doc_id=uuid.uuid4(),
    )
    p_mysql_2 = _make_passage(
        "ev_m2",
        "MySQL InnoDB supports ACID transaction isolation and deadlock detection for concurrency control.",
        title="refman-8.4-en.a4-3001-6056.pdf",
        original_filename="refman-8.4-en.a4-3001-6056.pdf",
        doc_id=uuid.uuid4(),
    )
    p_pg = _make_passage(
        "ev_pg",
        "PostgreSQL provides ACID transactions with MVCC concurrency control and deadlock detection.",
        title="postgresql-19-A4.pdf",
        original_filename="postgresql-19-A4.pdf",
        doc_id=uuid.uuid4(),
    )

    assert document_identity_key(p_mysql_1.source) != document_identity_key(p_mysql_2.source)
    assert canonical_work_identity_key(p_mysql_1.source) == canonical_work_identity_key(p_mysql_2.source)
    assert canonical_work_identity_key(p_mysql_1.source) != canonical_work_identity_key(p_pg.source)

    # E9-A Quality Assessor corroboration across independent local works
    qa = NativeEvidenceQualityAssessor()
    qa_multipart = qa.assess(passages=[p_mysql_1, p_mysql_2])
    assert qa_multipart.corroboration_index == 0.0

    qa_two_works = qa.assess(passages=[p_mysql_1, p_pg])
    assert qa_two_works.corroboration_index > 0.0

    # E9-B Verifier treats multi-part MySQL parts as same canonical work (no false cross-source confirmation)
    verifier = NativeSemanticClaimVerifier(is_offline=True)
    rec_same_work = verifier.verify_claim(
        claim_id="cl_same",
        claim_text="MySQL InnoDB provides ACID transactions and row-level locking.",
        evidence_passages=[p_mysql_1, p_mysql_2],
        originating_evidence_id="ev_m1",
    )
    assert rec_same_work.independent_supporting_sources_count <= 1
    assert rec_same_work.status == VerificationStatus.PARTIALLY_SUPPORTED


# ===========================================================================
# P1-4: Coverage Dimension Attribution & Explicit Evidence Gaps in article.md
# ===========================================================================


def test_p1_4_coverage_assessor_and_report_markdown_surface_explicit_evidence_gaps():
    """Coverage distinguishes 2 publications from 1, avoids dim_task_* prompt clones, and renders report gaps."""
    topic = (
        "Compare PostgreSQL and MySQL for a multi-tenant SaaS application. "
        "Evaluate ACID compliance, transaction isolation, locking and concurrency, "
        "indexing and query performance, security and row-level/tenant isolation, "
        "scalability, and operational maintainability."
    )
    profile = DomainAnalyzer().analyze(topic)
    plan = NativeResearchPlanner().plan_sync(topic, max_perspectives=3, domain_profile=profile)

    p_pg_acid = _make_passage(
        "ev_pg_acid",
        "PostgreSQL guarantees ACID compliance and transaction isolation using MVCC snapshots and row-level locking.",
        title="postgresql-19-A4.pdf",
        original_filename="postgresql-19-A4.pdf",
        doc_id=uuid.uuid4(),
        retrieval_score=0.82,
    )
    p_mysql_acid = _make_passage(
        "ev_my_acid",
        "MySQL InnoDB provides ACID compliance, repeatable read transaction isolation, and row-level locking.",
        title="refman-8.4-en.a4-0001-3000.pdf",
        original_filename="refman-8.4-en.a4-0001-3000.pdf",
        doc_id=uuid.uuid4(),
        retrieval_score=0.80,
    )
    passages = [p_pg_acid, p_mysql_acid]

    claim = AtomicClaim(
        claim_id="cl_acid",
        claim_text="Both PostgreSQL and MySQL InnoDB provide ACID compliance and row-level locking.",
        topic="ACID Compliance",
        claim_type=ClaimType.DESCRIPTIVE,
        validation_status=ClaimValidationStatus.SUPPORTED,
        evidence_ids=["ev_pg_acid", "ev_my_acid"],
        supporting_evidence_ids=["ev_pg_acid", "ev_my_acid"],
        metadata={"originating_passage_id": "ev_pg_acid"},
    )
    knowledge = SynthesizedKnowledge(
        research_plan_id=plan.plan_id,
        research_objective=topic,
        sections=[],
        claims=[claim],
        claim_validations={},
        evidence_links=[],
        overall_confidence=0.72,
    )

    builder = NativeReportBuilder(is_offline=True)
    report = builder.build_report(knowledge=knowledge, passages=passages, plan=plan)

    cov = report.metadata.audit_metadata.get("coverage_assessment", {})
    dim_ids = [d["dimension_id"] for d in cov.get("dimensions", [])]
    assert not any(did.startswith("dim_task_") for did in dim_ids)
    acid_dim = next(d for d in cov["dimensions"] if "acid" in d["name"].lower())
    assert acid_dim["independent_sources_count"] == 2
    assert acid_dim["status"] == CoverageStatus.INVESTIGATED.value

    md = report.to_markdown()
    assert "Evaluation Criteria Coverage & Evidence Gaps" in md
    assert "Insufficient or missing evidence criteria" in md
    assert "did not provide sufficient evidence" in md


# ===========================================================================
# P1-5: Residual PDF Fragment & Cross-Reference Noise Filtering
# ===========================================================================


def test_p1_5_residual_pdf_pointers_fragments_and_walkthroughs_filtered():
    """Cross-reference pointers, bare clause fragments, acronym filler, unpunctuated FAQs, and walkthroughs are dropped."""
    noisy_text = (
        "InnoDB is covered in Chapter 17, The InnoDB Storage Engine.\n"
        "NDB is covered in Chapter 25, MySQL NDB Cluster 8.4.\n"
        "LOCK IN SHARE MODE clauses.\n"
        "Isolation is the I in the acronym ACID.\n"
        "Have any storage engines been removed in MySQL\n"
        "Then, the second transaction executes: UPDATE accounts SET balance = balance - 100 WHERE acctnum = 1.\n"
        "That is because these operations are not really “atomic”.\n"
        "PostgreSQL implements Multiversion Concurrency Control to allow non-blocking consistent reads.\n"
        "InnoDB supports row-level locking and foreign key constraints for relational integrity."
    )
    pre = preprocess_evidence_text(noisy_text)
    assert "Chapter 17" not in pre.cleaned_text
    assert "Chapter 25" not in pre.cleaned_text

    passage = _make_passage("ev_noise", noisy_text)
    extractor = NativeClaimExtractor()
    claims = extractor.extract_claims(
        EvaluatedEvidenceCollection(objective="Concurrency control", passages=[passage])
    )
    extracted_texts = [c.claim_text for c in claims]
    joined = " | ".join(extracted_texts)

    for bad in (
        "Chapter 17",
        "Chapter 25",
        "LOCK IN SHARE MODE clauses",
        "I in the acronym ACID",
        "Have any storage engines been removed",
        "second transaction executes",
        "That is because these operations",
    ):
        assert bad not in joined, f"Unexpected residual noise extracted: {bad}"

    assert any("Multiversion Concurrency Control" in t for t in extracted_texts)
    assert any("row-level locking" in t for t in extracted_texts)


# ===========================================================================
# P2-6: Evidence Quality Calibration for Low Retrieval Relevance
# ===========================================================================


def test_p2_6_low_retrieval_score_calibrated_to_marginal_or_insufficient():
    """Passages with retrieval_score 0.43/0.44 must score < 0.50 (marginal/insufficient), never adequate/high."""
    qa = NativeEvidenceQualityAssessor()
    for score in (0.43, 0.44):
        p = _make_passage(
            f"ev_{score}",
            "Detailed PostgreSQL MVCC tuple visibility documentation describing snapshot xmin and xmax boundaries.",
            title="postgresql-19-A4.pdf",
            original_filename="postgresql-19-A4.pdf",
            retrieval_score=score,
        )
        res = qa.assess_passage(p)
        assert res.passage_quality_score < 0.50
        assert res.quality_tier in ("marginal", "insufficient")

    p_high = _make_passage(
        "ev_high",
        "Detailed PostgreSQL MVCC tuple visibility documentation describing snapshot xmin and xmax boundaries.",
        title="postgresql-19-A4.pdf",
        original_filename="postgresql-19-A4.pdf",
        retrieval_score=0.82,
    )
    res_high = qa.assess_passage(p_high)
    assert res_high.passage_quality_score >= 0.75
    assert res_high.quality_tier == "high"


# ===========================================================================
# P2-7: Top-Level Citation retrieval_method & Job Parameter Forwarding
# ===========================================================================


def test_p2_7_citation_retrieval_method_and_parameter_forwarding():
    """ReportCitation exposes retrieval_method and worker builds NativeResearchRequest with job parameters."""
    renderer = NativeCitationRenderer()
    p = _make_passage(
        "ev_cit",
        "PostgreSQL enforces row-level security policies cleanly.",
        title="postgresql-19-A4.pdf",
        original_filename="postgresql-19-A4.pdf",
        retrieval_method="vector_cosine",
    )
    num = renderer.register_evidence(evidence_id="ev_cit", claim_id="cl_1", passage=p)
    cit = next((c for c in renderer.get_all_citations() if c.citation_number == num), None)
    assert cit is not None
    assert cit.retrieval_method == "vector_cosine"
    assert cit.provenance_metadata["retrieval_method"] == "vector_cosine"

    ws_id, proj_id, job_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    req_custom = _build_native_research_request(
        topic="Compare PostgreSQL and MySQL",
        workspace_id=ws_id,
        project_id=proj_id,
        job_id=job_id,
        is_offline=True,
        parameters={"max_perspective_count": 3, "max_search_results": 10},
    )
    assert req_custom.max_perspectives == 3
    assert req_custom.budget == RetrievalBudget(max_local_passages=10, max_web_results=10)

    req_default = _build_native_research_request(
        topic="Compare PostgreSQL and MySQL",
        workspace_id=ws_id,
        project_id=proj_id,
        job_id=job_id,
        is_offline=True,
        parameters=None,
    )
    assert req_default.max_perspectives == 4

    # Verify E2 perspective discovery honors max_perspectives=3
    engine = NativePerspectiveDiscoveryEngine(
        provider_adapter=PerspectiveProviderAdapter(provider=None)
    )
    pset = engine.discover_sync("Compare PostgreSQL and MySQL", max_perspectives=3)
    assert len(pset.perspectives) == 3
