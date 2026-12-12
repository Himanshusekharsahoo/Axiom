"""Phase 2.1 Regression Test Suite — Runtime Defect Remediation Verification.

Covers all six defects remediated in Phase 2.1:
1. P0 False contradiction detection (distinct engines/versions/isolation levels & neutral cross-refs).
2. P0 E9-B vs E5 consistency (originating passage vs cross-source corroboration, distinct local docs,
   duplicate clusters forwarded in report_builder, disagreement surfaced).
3. P1 PDF glossary & navigation noise filtering (long See Also lines, Please see/For more information,
   fused glossary headings, FAQ prompts, bare NP fragments).
4. P1 Cross-section deduplication (no verbatim claim duplication between Main Findings and Perspective Analysis).
5. P1 Technical domain classification & requested criteria propagation into planning & coverage gaps.
6. P2 Evidence quality low-retrieval cap (retrieval_score < 0.45 cannot score HIGH >= 0.70).
"""

import uuid

from app.engine.native.coverage.assessor import NativeCoverageAssessor
from app.engine.native.coverage.models import CoverageStatus
from app.engine.native.evidence.evaluator import NativeEvidenceEvaluator
from app.engine.native.evidence.models import (
    EvidencePassage,
    EvidenceSource,
    SourceType,
)
from app.engine.native.evidence.quality_assessor import NativeEvidenceQualityAssessor
from app.engine.native.perspective_discovery import DomainAnalyzer
from app.engine.native.perspective_discovery.models import EpistemicStance, ResearchDomain
from app.engine.native.planning.planner import NativeResearchPlanner
from app.engine.native.reporting.report_builder import NativeReportBuilder
from app.engine.native.synthesis.claim_extractor import (
    NativeClaimExtractor,
    _is_meaningful_claim_sentence,
)
from app.engine.native.synthesis.claim_validator import NativeClaimValidator
from app.engine.native.synthesis.models import (
    AtomicClaim,
    ClaimType,
    ClaimValidationStatus,
    ContradictionGroup,
    SynthesizedKnowledge,
)
from app.engine.native.synthesis.text_preprocessor import preprocess_evidence_text
from app.engine.native.verification.models import VerificationStatus
from app.engine.native.verification.verifier import NativeSemanticClaimVerifier


def _make_passage(
    eid: str,
    text: str,
    title: str = "Local Technical Doc",
    doc_id: str = "doc_a",
    chunk_id: str = "chunk_1",
    retrieval_score: float = 0.78,
    source_type: SourceType = SourceType.LOCAL_DOCUMENT,
    domain: str = "local_vault",
    query: str = "database architecture concurrency",
) -> EvidencePassage:
    return EvidencePassage(
        evidence_id=eid,
        text=text,
        source=EvidenceSource(
            source_type=source_type,
            title=title,
            domain=domain,
            document_id=uuid.uuid5(uuid.NAMESPACE_DNS, doc_id),
            chunk_id=uuid.uuid5(uuid.NAMESPACE_DNS, f"{doc_id}:{chunk_id}"),
        ),
        retrieval_score=retrieval_score,
        is_relevant=True,
        query=query,
    )


# ===========================================================================
# Defect 1 (P0): False Contradiction Detection
# ===========================================================================


def test_p0_1_distinct_storage_engines_and_isolation_not_false_contradiction():
    """Distinct storage engines, versions, and isolation levels must not produce false contradictions."""
    p_innodb = _make_passage(
        "ev_innodb",
        "In MySQL 8.4, InnoDB is the default storage engine for transactional workloads.",
        title="MySQL 8.4 Reference Manual",
        doc_id="doc_mysql",
        chunk_id="c1",
    )
    p_ndb = _make_passage(
        "ev_ndb",
        "NDB Cluster does not provide foreign key optimizations identical to older standalone setups.",
        title="MySQL 8.4 Reference Manual",
        doc_id="doc_mysql",
        chunk_id="c2",
    )
    p_iso_rc = _make_passage(
        "ev_rc",
        "In READ COMMITTED isolation level, gap locking is disabled for index range scans.",
        title="MySQL 8.4 Reference Manual",
        doc_id="doc_mysql",
        chunk_id="c3",
    )
    p_iso_rr = _make_passage(
        "ev_rr",
        "In REPEATABLE READ isolation level, InnoDB enables gap locks to prevent phantom reads.",
        title="MySQL 8.4 Reference Manual",
        doc_id="doc_mysql",
        chunk_id="c4",
    )

    evaluator = NativeEvidenceEvaluator()
    assert evaluator._analyze_pair_contradiction(p_innodb, p_ndb) is None
    assert evaluator._analyze_pair_contradiction(p_iso_rc, p_iso_rr) is None

    validator = NativeClaimValidator(is_offline=True)
    claim = AtomicClaim(
        claim_id="cl_innodb",
        claim_text="In MySQL 8.4, InnoDB is the default storage engine.",
        topic="MySQL Storage Engines",
        claim_type=ClaimType.DESCRIPTIVE,
        evidence_ids=["ev_innodb"],
        metadata={"originating_passage_id": "ev_innodb"},
    )
    # Simulate an overly coarse E4 group touching shared passage tokens
    coarse_group = ContradictionGroup(
        group_id="cg_coarse",
        topic_or_claim="MySQL Storage Engines",
        passage_ids=["ev_innodb", "ev_ndb"],
        nature_of_conflict="polarity_contrast",
        explanation="Coarse term polarity contrast.",
    )
    results, _ = validator.validate_claims(
        [claim],
        [p_innodb, p_ndb],
        [coarse_group],
    )
    assert results["cl_innodb"].validation_status != ClaimValidationStatus.CONTESTED


def test_p0_1_neutral_see_also_not_contradiction_while_real_conflict_is_detected():
    """Neutral cross-refs must not conflict, while genuine same-subject contradictions do."""
    p_nav = _make_passage(
        "ev_nav",
        "See Also dirty read, repeatable read, read uncommitted, locking.",
        doc_id="doc_mysql",
        chunk_id="c5",
    )
    p_fact = _make_passage(
        "ev_fact",
        "InnoDB prevents dirty reads under READ COMMITTED isolation.",
        doc_id="doc_mysql",
        chunk_id="c6",
    )
    evaluator = NativeEvidenceEvaluator()
    assert evaluator._analyze_pair_contradiction(p_nav, p_fact) is None

    # Real same-engine contradiction must still trigger!
    p_yes = _make_passage(
        "ev_yes",
        "InnoDB supports savepoints within nested transactional blocks with default page size 16 KB.",
        doc_id="doc_pg",
        chunk_id="c7",
    )
    p_no = _make_passage(
        "ev_no",
        "InnoDB does not support savepoints within nested transactional blocks and default page size is 64 KB.",
        doc_id="doc_other",
        chunk_id="c8",
    )
    real_conflict_pair = evaluator._analyze_pair_contradiction(p_yes, p_no)
    assert real_conflict_pair is not None
    real_conflict = ContradictionGroup(
        group_id="cg_real",
        topic_or_claim="InnoDB Savepoints",
        passage_ids=["ev_yes", "ev_no"],
        nature_of_conflict=real_conflict_pair[0],
        explanation=real_conflict_pair[1],
    )

    validator = NativeClaimValidator(is_offline=True)
    claim = AtomicClaim(
        claim_id="cl_savepoint",
        claim_text="InnoDB supports savepoints within nested transactional blocks.",
        topic="InnoDB Savepoints",
        claim_type=ClaimType.EMPIRICAL,
        evidence_ids=["ev_yes"],
        metadata={"originating_passage_id": "ev_yes"},
    )
    results, _ = validator.validate_claims(
        [claim],
        [p_yes, p_no],
        [real_conflict],
    )
    assert results["cl_savepoint"].validation_status == ClaimValidationStatus.CONTESTED
    assert "ev_no" in results["cl_savepoint"].opposing_evidence_ids


# ===========================================================================
# Defect 2 (P0): E9-B vs E5 Consistency & Independent Source Counting
# ===========================================================================


def test_p0_2_originating_passage_only_is_partially_supported_and_distinct_docs_corroborate():
    """Self-originating provenance alone cannot score 1.0 full corroboration; distinct docs count."""
    p_orig = _make_passage(
        "ev_orig",
        "PostgreSQL MVCC allows readers to proceed without blocking concurrent writers.",
        title="PostgreSQL 17 Documentation",
        doc_id="doc_pg17",
        chunk_id="pg_10",
    )
    p_dup = _make_passage(
        "ev_dup",
        "PostgreSQL MVCC allows readers to proceed without blocking concurrent writers.",
        title="PostgreSQL 17 Documentation",
        doc_id="doc_pg17",
        chunk_id="pg_11",
    )
    p_indep = _make_passage(
        "ev_indep",
        "Independent benchmark testing confirms PostgreSQL MVCC allows readers to proceed without blocking concurrent writers.",
        title="Multi-Tenant DB Architecture Guide",
        doc_id="doc_arch",
        chunk_id="arch_4",
    )

    verifier = NativeSemanticClaimVerifier(is_offline=True)

    # Originating + same-doc duplicate cluster -> zero independent cross-source corroboration
    single_res = verifier.verify_claim(
        claim_id="cl_mvcc",
        claim_text="PostgreSQL MVCC allows readers to proceed without blocking concurrent writers.",
        evidence_passages=[p_orig, p_dup],
        originating_evidence_id="ev_orig",
        duplicate_clusters={"ev_orig": ["ev_dup"]},
        e5_validation_status="supported",
    )
    assert single_res.status == VerificationStatus.PARTIALLY_SUPPORTED
    assert single_res.independent_supporting_sources_count <= 1
    assert single_res.confidence <= 0.62
    assert any("cross-source" in lim.lower() or "originating" in lim.lower() for lim in single_res.limitations)

    # Distinct local documents (doc_pg17 vs doc_arch) -> real independent corroboration
    multi_res = verifier.verify_claim(
        claim_id="cl_mvcc",
        claim_text="PostgreSQL MVCC allows readers to proceed without blocking concurrent writers.",
        evidence_passages=[p_orig, p_indep],
        originating_evidence_id="ev_orig",
        e5_validation_status="supported",
    )
    assert multi_res.status == VerificationStatus.SUPPORTED
    assert multi_res.independent_supporting_sources_count == 2
    assert multi_res.confidence > single_res.confidence


def test_p0_2_verify_report_surfaces_e5_e9b_alignment_and_zero_corroboration_cap():
    """verify_report must cap grounding <= 0.55 when multi_corrob_count == 0 and surface E5 mismatches."""
    p_orig = _make_passage(
        "ev_1",
        "InnoDB uses clustered B-tree primary key indexes for fast lookups.",
        title="MySQL 8.4 Manual",
        doc_id="doc_mysql",
        chunk_id="c1",
    )
    p_opp = _make_passage(
        "ev_2",
        "InnoDB does not use clustered B-tree primary key indexes under custom layouts.",
        title="Alternative Engine Spec",
        doc_id="doc_alt",
        chunk_id="c2",
    )
    claim = AtomicClaim(
        claim_id="cl_1",
        claim_text="InnoDB uses clustered B-tree primary key indexes for fast lookups.",
        topic="Indexing",
        claim_type=ClaimType.DESCRIPTIVE,
        validation_status=ClaimValidationStatus.CONTESTED,
        evidence_ids=["ev_1"],
        supporting_evidence_ids=["ev_1"],
        opposing_evidence_ids=["ev_2"],
        metadata={"originating_passage_id": "ev_1"},
    )
    knowledge = SynthesizedKnowledge(
        research_objective="Compare InnoDB indexing",
        sections=[],
        claims=[claim],
        claim_validations={},
        evidence_links=[],
    )
    verifier = NativeSemanticClaimVerifier(is_offline=True)
    summary = verifier.verify_report(
        report=None,
        knowledge=knowledge,
        passages=[p_orig, p_opp],
    )
    assert summary.status_distribution.get("contradicted", 0) >= 1
    assert summary.multi_source_corroboration_rate == 0.0
    assert summary.overall_grounding_score <= 0.55


# ===========================================================================
# Defect 3 (P1): PDF Glossary & Navigation Noise Filtering
# ===========================================================================


def test_p1_3_glossary_navigation_and_fragment_filtering():
    """Long See Also lines, nav links, fused glossary headwords, FAQ prompts, and NP fragments are filtered."""
    noisy_pdf = (
        "See Also ACID, concurrency, isolation level, locking, transaction.\n"
        "Please see Section 15.7 for detailed InnoDB gap locking behavior.\n"
        "For more information on MVCC snapshots, refer to Chapter 13.\n"
        "Can MySQL perform ACID transactions?\n"
        "Atomicity The property of a transaction that ensures all operations complete cleanly.\n"
        "Analyze (operation) The act of collecting statistical information about table indexes.\n"
        "The write buffer in a storage device that caches modified pages before flushing.\n"
        "A technique for quickly estimating the number of distinct values in a relation.\n"
        "PostgreSQL implements MVCC using tuple visibility metadata stored on heap pages.\n"
    )
    prep = preprocess_evidence_text(noisy_pdf)
    cleaned_lower = prep.cleaned_text.lower()
    assert "see also acid" not in cleaned_lower
    assert "please see section" not in cleaned_lower
    assert "can mysql perform" not in cleaned_lower
    assert "postgresql implements mvcc" in cleaned_lower

    # Direct claim sentence gatekeeper checks
    assert not _is_meaningful_claim_sentence("See Also ACID, concurrency, isolation level, locking, transaction.")
    assert not _is_meaningful_claim_sentence("Please see Section 15.7 for details on InnoDB locking.")
    assert not _is_meaningful_claim_sentence("Can MySQL perform ACID transactions?")
    assert not _is_meaningful_claim_sentence("Atomicity The property of a transaction that requires all modifications to succeed.")
    assert not _is_meaningful_claim_sentence("Analyze (operation) The act of collecting statistical information about tables.")
    assert not _is_meaningful_claim_sentence("The write buffer in a storage device that caches modified pages.")
    assert not _is_meaningful_claim_sentence("A technique for quickly estimating distinct values in an index.")

    # Genuine technical claims must pass
    assert _is_meaningful_claim_sentence("PostgreSQL implements MVCC using tuple visibility metadata stored on heap pages.")
    assert _is_meaningful_claim_sentence("In MySQL 8.4, InnoDB is the default storage engine.")

    extractor = NativeClaimExtractor(is_offline=True)
    claims = extractor.extract_claims(
        [_make_passage("ev_pdf", noisy_pdf, doc_id="doc_pg", chunk_id="p_clean")]
    )
    extracted_texts = [c.claim_text.lower() for c in claims]
    assert any("postgresql implements mvcc" in t for t in extracted_texts)
    assert not any("see also" in t or "can mysql" in t or "write buffer" in t or "the act of" in t for t in extracted_texts)


# ===========================================================================
# Defect 4 (P1): Cross-Section Claim Deduplication
# ===========================================================================


def test_p1_4_no_verbatim_claim_duplication_across_report_sections():
    """Factual claims shown in Main Findings must not be repeated verbatim in Perspective Analysis."""
    p1 = _make_passage("ev_1", "PostgreSQL enforces ACID transactions via write-ahead logging.")
    p2 = _make_passage("ev_2", "MySQL InnoDB supports row-level locking for concurrent updates.", doc_id="doc_mysql", chunk_id="c2")

    c1 = AtomicClaim(
        claim_id="cl_1",
        claim_text="PostgreSQL enforces ACID transactions via write-ahead logging.",
        topic="ACID",
        claim_type=ClaimType.EMPIRICAL,
        validation_status=ClaimValidationStatus.SUPPORTED,
        evidence_ids=["ev_1"],
        supporting_evidence_ids=["ev_1"],
        metadata={"originating_passage_id": "ev_1"},
        perspective_stance=EpistemicStance.ANALYTICAL,
    )
    c1_dup = AtomicClaim(
        claim_id="cl_1_dup",
        claim_text="PostgreSQL enforces ACID transactions via write-ahead logging.",
        topic="ACID",
        claim_type=ClaimType.EMPIRICAL,
        validation_status=ClaimValidationStatus.SUPPORTED,
        evidence_ids=["ev_1"],
        supporting_evidence_ids=["ev_1"],
        metadata={"originating_passage_id": "ev_1"},
        perspective_stance=EpistemicStance.ANALYTICAL,
    )
    c2 = AtomicClaim(
        claim_id="cl_2",
        claim_text="MySQL InnoDB supports row-level locking for concurrent updates.",
        topic="Locking",
        claim_type=ClaimType.EMPIRICAL,
        validation_status=ClaimValidationStatus.SUPPORTED,
        evidence_ids=["ev_2"],
        supporting_evidence_ids=["ev_2"],
        metadata={"originating_passage_id": "ev_2"},
        perspective_stance=EpistemicStance.ANALYTICAL,
    )
    knowledge = SynthesizedKnowledge(
        research_objective="PostgreSQL vs MySQL concurrency",
        sections=[],
        claims=[c1, c1_dup, c2],
        claim_validations={},
        evidence_links=[],
        overall_confidence=0.72,
    )

    builder = NativeReportBuilder(is_offline=True)
    report = builder.build_report(knowledge=knowledge, passages=[p1, p2])

    main_sec = next(s for s in report.sections if s.section_type == "main_findings")
    persp_secs = [s for s in report.sections if s.section_type == "perspective_analysis"]
    assert len(main_sec.paragraphs) == 2  # Deduplicated identical cl_1 / cl_1_dup
    assert len(persp_secs) >= 1

    persp_text = " ".join(p.text for s in persp_secs for p in s.paragraphs)
    assert "write-ahead logging" not in persp_text
    assert "row-level locking for concurrent updates" not in persp_text
    assert "analytical epistemic perspective" in persp_text.lower()


# ===========================================================================
# Defect 5 (P1): Technical Domain Classification & Criteria Coverage
# ===========================================================================


def test_p1_5_saas_db_comparison_domain_perspectives_planning_and_coverage_gaps():
    """Database SaaS comparison topic classifies as TECHNOLOGY and preserves all 5 evaluation criteria."""
    topic = (
        "Compare PostgreSQL and MySQL for a multi-tenant SaaS application across:\n"
        "1. Transactions, ACID guarantees and isolation.\n"
        "2. Concurrency control, locking and deadlocks.\n"
        "3. Indexing strategies and query performance.\n"
        "4. Security, access control and tenant isolation.\n"
        "5. Scalability, operations and maintainability."
    )
    analyzer = DomainAnalyzer()
    profile = analyzer.analyze(topic)
    assert profile.domain == ResearchDomain.TECHNOLOGY
    dims_joined = " | ".join(profile.detected_dimensions).lower()
    assert "acid" in dims_joined and "transactions" in dims_joined
    assert "concurrency" in dims_joined and "locking" in dims_joined
    assert "indexing" in dims_joined and "query performance" in dims_joined
    assert "tenant isolation" in dims_joined and "access control" in dims_joined
    assert "maintainability" in dims_joined and "scalability" in dims_joined

    planner = NativeResearchPlanner()
    plan = planner.plan_sync(topic, domain_profile=profile)
    all_questions = " ".join(q for t in plan.tasks for q in t.target_questions).lower()
    assert "acid" in all_questions or "transactions" in all_questions
    assert "indexing" in all_questions or "concurrency" in all_questions
    assert len(plan.metadata.get("domain_detected_dimensions") or []) >= 5

    # Coverage assessment with ONLY ACID/MVCC/locking passages must report Tenant Isolation / Maintainability gaps
    p_acid = _make_passage(
        "ev_acid",
        "PostgreSQL MVCC and transaction isolation levels prevent dirty reads during concurrent locking and deadlock resolution.",
        doc_id="doc_pg",
        chunk_id="c1",
    )
    p_idx = _make_passage(
        "ev_idx",
        "B-tree and GIN indexing strategies optimize relational query performance in PostgreSQL and InnoDB.",
        doc_id="doc_mysql",
        chunk_id="c2",
    )
    assessor = NativeCoverageAssessor(is_offline=True)
    cov = assessor.assess(knowledge=None, plan=plan, passages=[p_acid, p_idx])
    dim_by_name = {d.name.lower(): d for d in cov.dimensions}

    tenant_dim = next(d for name, d in dim_by_name.items() if "tenant isolation" in name)
    assert tenant_dim.status in (CoverageStatus.UNASSESSED, CoverageStatus.UNDER_INVESTIGATED)
    assert any("tenant isolation" in (g.title + " " + (g.related_dimension_name or "")).lower() for g in cov.gaps)


# ===========================================================================
# Defect 6 (P2): Low-Retrieval Evidence Quality Cap
# ===========================================================================


def test_p2_6_low_retrieval_passage_capped_below_high_quality_tier():
    """A passage with retrieval_score=0.39 must not be scored HIGH (>= 0.70)."""
    passage = _make_passage(
        "ev_low_ret",
        "PostgreSQL documentation reference explaining internal tuple header flags and transaction IDs across multiple indexed blocks.",
        title="PostgreSQL 17 Documentation",
        doc_id="doc_pg17",
        chunk_id="c_low",
        retrieval_score=0.39,
    )
    assessor = NativeEvidenceQualityAssessor()
    assessment = assessor.assess_passage(passage)
    assert assessment.passage_quality_score < 0.70
    assert assessment.quality_tier != "high"
    assert any("low retrieval score" in note.lower() for note in assessment.quality_notes)
