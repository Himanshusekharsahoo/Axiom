"""Regression tests for Research Phase 2.3 — Evidence Identity, Contradiction & PDF Noise Remediation."""

from __future__ import annotations

import uuid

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
from app.engine.native.perspective_discovery.models import EpistemicStance, ResearchDomain
from app.engine.native.planning.models import ResearchPlan, ResearchTask
from app.engine.native.synthesis.claim_extractor import (
    NativeClaimExtractor,
    _is_meaningful_claim_sentence,
)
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


MYSQL_PART1_DOC_ID = uuid.UUID("00c6d6a9-d01b-4996-9f81-d6e11ee4d42e")
MYSQL_PART2_DOC_ID = uuid.UUID("dd266c30-4c70-44ab-b52c-e4a3ac686a63")
PG19_DOC_ID = uuid.UUID("64b2d858-a9f5-47e0-aff4-fac4568e5428")

MYSQL_PART1_FILE = "refman-8.4-en.a4_compressed_compressed2-0001-3000.pdf"
MYSQL_PART2_FILE = "refman-8.4-en.a4_compressed_compressed2-3001-6056.pdf"
PG19_FILE = "postgresql-19-A4.pdf"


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
    retrieval_method: str = "lexical_bm25",
    retrieval_score: float = 0.78,
    source_type: SourceType = SourceType.LOCAL_DOCUMENT,
    extra_meta: dict | None = None,
) -> EvidencePassage:
    meta = {"chunk_index": 0, "page_number": 12}
    if original_filename is not None:
        meta["original_filename"] = original_filename
    if extra_meta:
        meta.update(extra_meta)
    return EvidencePassage(
        evidence_id=evidence_id,
        text=text,
        source=EvidenceSource(
            source_type=source_type,
            title=title,
            domain=domain,
            url=url,
            document_id=doc_id or uuid.uuid4(),
            chunk_id=chunk_id or uuid.uuid4(),
            publication_date="2025-01-15",
            provenance_metadata=meta,
        ),
        query="Compare PostgreSQL and MySQL",
        retrieval_method=retrieval_method,
        retrieval_score=retrieval_score,
    )


# ===========================================================================
# Defect H3: EvidenceSource Provenance Metadata Fallback & Canonical Identity
# ===========================================================================


def test_h3_pydantic_and_dict_provenance_fallback_unifies_mysql_parts_and_separates_pg():
    """EvidenceSource Pydantic models & dicts read nested provenance_metadata safely."""
    src_m1 = EvidenceSource(
        source_type=SourceType.LOCAL_DOCUMENT,
        document_id=MYSQL_PART1_DOC_ID,
        chunk_id=uuid.uuid4(),
        title="refman-8.4-en.a4_compressed_compressed2-0001-3000",
        domain="local_vault",
        provenance_metadata={"original_filename": MYSQL_PART1_FILE},
    )
    src_m2 = EvidenceSource(
        source_type=SourceType.LOCAL_DOCUMENT,
        document_id=MYSQL_PART2_DOC_ID,
        chunk_id=uuid.uuid4(),
        title="MySQL 8.4 Reference Manual - Including MySQL NDB Cluster 8.4",
        domain="local_vault",
        provenance_metadata={"original_filename": MYSQL_PART2_FILE},
    )
    src_pg = EvidenceSource(
        source_type=SourceType.LOCAL_DOCUMENT,
        document_id=PG19_DOC_ID,
        chunk_id=uuid.uuid4(),
        title="postgresql-19-A4",
        domain="local_vault",
        provenance_metadata={"original_filename": PG19_FILE},
    )

    # Top-level EvidenceSource model does not expose original_filename directly,
    # so provenance_metadata fallback must unify Part 1 & Part 2 cleanly.
    key_m1 = canonical_work_identity_key(src_m1)
    key_m2 = canonical_work_identity_key(src_m2)
    key_pg = canonical_work_identity_key(src_pg)

    assert key_m1 == key_m2 == "work:refman-8.4-en_compressed_compressed2"
    assert key_pg == "work:postgresql-19"
    assert key_m1 != key_pg

    # Document-level provenance keys stay distinct for Part 1 vs Part 2
    assert document_identity_key(src_m1) != document_identity_key(src_m2)
    assert str(MYSQL_PART1_DOC_ID) in document_identity_key(src_m1)
    assert str(MYSQL_PART2_DOC_ID) in document_identity_key(src_m2)

    # Same behavior for dictionary representations (nested & top-level)
    dict_m1 = {
        "source_type": "local_document",
        "document_id": str(MYSQL_PART1_DOC_ID),
        "title": src_m1.title,
        "domain": "local_vault",
        "provenance_metadata": {"original_filename": MYSQL_PART1_FILE},
    }
    dict_m2 = {
        "source_type": "local_document",
        "document_id": str(MYSQL_PART2_DOC_ID),
        "title": src_m2.title,
        "domain": "local_vault",
        "provenance_metadata": {"original_filename": MYSQL_PART2_FILE},
    }
    assert canonical_work_identity_key(dict_m1) == key_m1
    assert canonical_work_identity_key(dict_m2) == key_m2

    # Top-level non-empty value must NOT be overwritten by nested metadata
    dict_top_wins = {
        "document_id": str(PG19_DOC_ID),
        "original_filename": PG19_FILE,
        "title": "PostgreSQL 19",
        "domain": "local_vault",
        "provenance_metadata": {"original_filename": MYSQL_PART2_FILE},
    }
    assert canonical_work_identity_key(dict_top_wins) == "work:postgresql-19"
    assert dict_top_wins["provenance_metadata"]["original_filename"] == MYSQL_PART2_FILE


def test_h3_distinct_docs_without_publication_metadata_and_malformed_metadata_safe():
    """Docs lacking publication filename stay distinct; null/malformed metadata never crashes."""
    d_a = {
        "source_type": "local_document",
        "document_id": str(uuid.uuid4()),
        "title": "Untitled",
        "domain": "local_vault",
        "provenance_metadata": None,
    }
    d_b = {
        "source_type": "local_document",
        "document_id": str(uuid.uuid4()),
        "title": "Document",
        "domain": "local_vault",
        "provenance_metadata": ["unexpected", "list"],
    }
    assert canonical_work_identity_key(d_a) != canonical_work_identity_key(d_b)
    assert canonical_work_identity_key({"title": "   ", "provenance_metadata": 12345}) == "domain:unknown"


def test_h3_verifier_and_quality_assessor_collapse_mysql_part1_and_part2():
    """MySQL Part 1 + Part 2 corroboration alone yields <= 1 independent publication in E9-A and E9-B."""
    p_m1 = _make_passage(
        "ev_m1",
        "All current MySQL InnoDB versions support ACID transactions and row-level locking for concurrency control.",
        title="refman-8.4-en.a4_compressed_compressed2-0001-3000",
        original_filename=MYSQL_PART1_FILE,
        doc_id=MYSQL_PART1_DOC_ID,
    )
    p_m2 = _make_passage(
        "ev_m2",
        "All current MySQL InnoDB tables support ACID transactions, row-level locking, and deadlock detection for concurrency control.",
        title="MySQL 8.4 Reference Manual - Including MySQL NDB Cluster 8.4",
        original_filename=MYSQL_PART2_FILE,
        doc_id=MYSQL_PART2_DOC_ID,
    )
    p_pg = _make_passage(
        "ev_pg",
        "All current PostgreSQL versions support ACID transactions and row-level locking for concurrency control.",
        title="postgresql-19-A4",
        original_filename=PG19_FILE,
        doc_id=PG19_DOC_ID,
    )

    qa = NativeEvidenceQualityAssessor()
    assert qa.assess(passages=[p_m1, p_m2]).corroboration_index == 0.0
    assert qa.assess(passages=[p_m1, p_pg]).corroboration_index > 0.0

    verifier = NativeSemanticClaimVerifier(is_offline=True)
    rec = verifier.verify_claim(
        claim_id="cl_tx",
        claim_text="All current MySQL InnoDB versions support ACID transactions and row-level locking.",
        evidence_passages=[p_m1, p_m2],
        originating_evidence_id="ev_m1",
    )
    assert rec.independent_supporting_sources_count == 0
    assert rec.status == VerificationStatus.PARTIALLY_SUPPORTED


# ===========================================================================
# Defect H5: False Intra-Manual Contradictions & E5/E9-B/E9-C Alignment
# ===========================================================================


def test_h5_negative_fixtures_no_false_contradictions():
    """FAQ/nav, different isolation levels, ACID vs AUTO-INC, walkthroughs, and line-wraps do not contradict."""
    mysql_src = EvidenceSource(
        source_type=SourceType.LOCAL_DOCUMENT,
        document_id=MYSQL_PART2_DOC_ID,
        title="MySQL 8.4 Reference Manual",
        domain="local_vault",
        provenance_metadata={"original_filename": MYSQL_PART2_FILE},
    )
    pg_src = EvidenceSource(
        source_type=SourceType.LOCAL_DOCUMENT,
        document_id=PG19_DOC_ID,
        title="postgresql-19-A4",
        domain="local_vault",
        provenance_metadata={"original_filename": PG19_FILE},
    )

    # Example A: FAQ vs See Also navigation
    opp_a, _ = verify_sentence_opposition(
        "Why do I see multiple processes for mysqld? mysqld is a single-process program, not a multi-process program.",
        "See Also mysqld, SQL.",
        claim_source=mysql_src,
        passage_source=mysql_src,
    )
    assert opp_a is False

    # Example B: Default isolation level vs Serializable behavior
    opp_b1, _ = verify_sentence_opposition(
        "Read Committed is the default isolation level in PostgreSQL.",
        "Under Serializable isolation, transactions acquire predicate locks and serialize concurrent writes.",
        claim_source=pg_src,
        passage_source=pg_src,
    )
    assert opp_b1 is False

    opp_b2, _ = verify_sentence_opposition(
        "When a transaction uses this isolation level, a SELECT query sees only data committed before the query began; it never sees uncommitted data.",
        "Eliminate explicit locks, SELECT FOR UPDATE, and SELECT FOR SHARE due to protections automatically provided by Serializable transactions.",
        claim_source=pg_src,
        passage_source=pg_src,
    )
    assert opp_b2 is False

    # Example C: InnoDB ACID row-level locking vs AUTO-INC / table-level locking performance
    opp_c1, _ = verify_sentence_opposition(
        "The InnoDB storage engine offers full ACID transactions with row-level locking and nonlocking repeatable reads.",
        "An AUTO-INC lock is a special table-level lock taken by transactions inserting into tables with AUTO_INCREMENT columns.",
        claim_source=mysql_src,
        passage_source=mysql_src,
    )
    assert opp_c1 is False

    opp_c2, _ = verify_sentence_opposition(
        "The InnoDB storage engine offers full ACID transactions with row-level locking and nonlocking repeatable reads.",
        "Table-level locking limits the performance in read/write workloads across multiple sessions.",
        claim_source=mysql_src,
        passage_source=mysql_src,
    )
    assert opp_c2 is False

    # Example D: SQL UPDATE walkthrough vs Table-Level Locks section / general explanation
    opp_d, _ = verify_sentence_opposition(
        "Now, transaction one executes: UPDATE accounts SET balance = balance - 100.00 WHERE acctnum = 22222.",
        "Table-Level Locks",
        claim_source=pg_src,
        passage_source=pg_src,
    )
    assert opp_d is False

    # Disjoint config options & incidental clause negation
    opp_cfg, _ = verify_sentence_opposition(
        "This feature is controlled by the innodb_adaptive_hash_index configuration option.",
        "When compression failures occur, you can adjust the innodb_compression_level and innodb_compression_pad_pct_max options.",
        claim_source=mysql_src,
        passage_source=mysql_src,
    )
    assert opp_cfg is False

    opp_sql_std, _ = verify_sentence_opposition(
        "This is acceptable under the SQL standard because the standard specifies which anomalies must not occur at certain isolation levels.",
        "The SQL standard defines four levels of transaction isolation.",
        claim_source=pg_src,
        passage_source=pg_src,
    )
    assert opp_sql_std is False


def test_h5_line_wrapped_passage_never_self_contradicts_and_e5_e9b_align():
    """Line-wrapped PDF prose is unwrapped cleanly and aligns cleanly across E4, E5, and E9-B."""
    p_wrapped = _make_passage(
        "ev_wrap",
        (
            "Because a consistent read does not set any locks on the tables\n"
            "it accesses, other sessions are free to modify those tables while a consistent read is being performed."
        ),
        title="MySQL 8.4 Reference Manual",
        original_filename=MYSQL_PART2_FILE,
        doc_id=MYSQL_PART2_DOC_ID,
    )
    p_same_conc = _make_passage(
        "ev_conc",
        "InnoDB row-level locking and Oracle-style consistent nonlocking reads increase multi-user concurrency and performance.",
        title="MySQL 8.4 Reference Manual",
        original_filename=MYSQL_PART2_FILE,
        doc_id=MYSQL_PART2_DOC_ID,
    )
    claim = AtomicClaim(
        claim_id="cl_consistent",
        claim_text=(
            "Because a consistent read does not set any locks on the tables it accesses, "
            "other sessions are free to modify those tables while a consistent read is being performed."
        ),
        topic="Consistent Read",
        claim_type=ClaimType.DESCRIPTIVE,
        evidence_ids=["ev_wrap"],
        metadata={"originating_passage_id": "ev_wrap"},
    )
    ev_coll = NativeEvidenceEvaluator().evaluate_collection(
        EvaluatedEvidenceCollection(objective="Consistent read locking", passages=[p_wrapped, p_same_conc])
    )
    assert ev_coll.contradictions == []

    val_res, _ = NativeClaimValidator(is_offline=True).validate_claim(
        claim, [p_wrapped, p_same_conc], contradiction_groups=ev_coll.contradictions
    )
    assert val_res.validation_status != ClaimValidationStatus.CONTESTED
    assert val_res.opposing_evidence_ids == []

    rec = NativeSemanticClaimVerifier(is_offline=True).verify_claim(
        claim_id=claim.claim_id,
        claim_text=claim.claim_text,
        evidence_passages=[p_wrapped, p_same_conc],
        originating_evidence_id="ev_wrap",
        opposing_evidence_ids=val_res.opposing_evidence_ids,
        e5_validation_status=val_res.validation_status.value,
    )
    assert rec.status != VerificationStatus.CONTRADICTED
    assert rec.contradicting_evidence_ids == []


def test_h5_positive_contradiction_and_e5_e9b_alignment_with_scoped_e9c_propagation():
    """Genuine same-scope contradictions remain detected across E4/E5/E9-B without poisoning unrelated E9-C dimensions."""
    p_orig = _make_passage(
        "ev_pg_save_yes",
        "PostgreSQL 19 supports nested subtransaction savepoints within OLTP write transactions.",
        title=PG19_FILE,
        original_filename=PG19_FILE,
        doc_id=uuid.uuid4(),
        retrieval_score=0.84,
    )
    p_opp = _make_passage(
        "ev_pg_save_no",
        "PostgreSQL 19 does not support nested subtransaction savepoints inside multi-tenant security policies or write transactions.",
        title="independent-pg19-audit.pdf",
        original_filename="independent-pg19-audit.pdf",
        doc_id=uuid.uuid4(),
        retrieval_score=0.81,
    )
    p_sec_1 = _make_passage(
        "ev_sec_pg",
        "PostgreSQL enforces row-level security policies and strict tenant isolation via role-based access control.",
        title=PG19_FILE,
        original_filename=PG19_FILE,
        doc_id=PG19_DOC_ID,
        retrieval_score=0.85,
    )
    p_sec_2 = _make_passage(
        "ev_sec_my",
        "MySQL enforces privilege grant tables and access control for tenant isolation across schemas.",
        title="mysql-security-audit.pdf",
        original_filename="mysql-security-audit.pdf",
        doc_id=uuid.uuid4(),
        retrieval_score=0.82,
    )
    passages = [p_orig, p_opp, p_sec_1, p_sec_2]

    claim_contra = AtomicClaim(
        claim_id="cl_savepoints",
        claim_text="PostgreSQL 19 supports nested subtransaction savepoints within OLTP write transactions.",
        topic="Transactions & Savepoints",
        claim_type=ClaimType.DESCRIPTIVE,
        evidence_ids=["ev_pg_save_yes"],
        metadata={"originating_passage_id": "ev_pg_save_yes"},
    )
    ev_coll = NativeEvidenceEvaluator().evaluate_collection(
        EvaluatedEvidenceCollection(objective="Savepoints and Security", passages=passages)
    )
    assert any(set(cg.passage_ids) == {"ev_pg_save_yes", "ev_pg_save_no"} for cg in ev_coll.contradictions)

    val_res, _ = NativeClaimValidator(is_offline=True).validate_claim(
        claim_contra, passages, contradiction_groups=ev_coll.contradictions
    )
    assert val_res.validation_status == ClaimValidationStatus.CONTESTED
    assert "ev_pg_save_no" in val_res.opposing_evidence_ids

    verifier = NativeSemanticClaimVerifier(is_offline=True)
    rec = verifier.verify_claim(
        claim_id=claim_contra.claim_id,
        claim_text=claim_contra.claim_text,
        evidence_passages=passages,
        originating_evidence_id="ev_pg_save_yes",
        opposing_evidence_ids=val_res.opposing_evidence_ids,
        e5_validation_status=val_res.validation_status.value,
    )
    assert rec.status == VerificationStatus.CONTRADICTED
    assert "ev_pg_save_no" in rec.contradicting_evidence_ids
    assert len(rec.contradicted_aspects) >= 1

    # E9-C: Even when a contradicting passage mentions multiple topics ("security policies"),
    # only the Transaction/Savepoint dimension owning the contradicted claim should be UNRESOLVED,
    # NOT Security & Access Control which has two clean uncontradicted claims/passages.
    plan = ResearchPlan(
        plan_id=uuid.uuid4(),
        topic="Evaluate savepoints and tenant security isolation",
        normalized_goal="Evaluate savepoints and tenant security isolation",
        domain=ResearchDomain.TECHNOLOGY,
        tasks=[
            ResearchTask(
                task_id="task_savepoints",
                objective="Evaluate nested savepoints transaction behavior",
                perspective_stance=EpistemicStance.ANALYTICAL,
                target_questions=["How does PostgreSQL handle nested subtransaction savepoints?"],
                suggested_keywords=["savepoints", "subtransaction", "transactions"],
            ),
            ResearchTask(
                task_id="task_security",
                objective="Evaluate security access control and tenant isolation",
                perspective_stance=EpistemicStance.SKEPTICAL,
                target_questions=["How are tenant isolation and row-level security enforced?"],
                suggested_keywords=["security", "tenant", "isolation", "access"],
            ),
        ],
    )
    knowledge = SynthesizedKnowledge(
        research_plan_id=plan.plan_id,
        research_objective=plan.topic,
        claims=[
            claim_contra.model_copy(update={"validation_status": val_res.validation_status, "opposing_evidence_ids": val_res.opposing_evidence_ids}),
        ],
    )
    scv_summary = verifier.verify_report(report=None, knowledge=knowledge, passages=passages)
    cov = NativeCoverageAssessor(is_offline=True).assess(
        plan=plan,
        knowledge=knowledge,
        passages=passages,
        claim_verification=scv_summary,
    )
    savepoint_dim = next(d for d in cov.dimensions if "savepoints" in d.name.lower())
    security_dim = next(d for d in cov.dimensions if "security" in d.name.lower())
    assert savepoint_dim.status == CoverageStatus.UNRESOLVED
    assert savepoint_dim.has_conflicting_evidence is True
    assert security_dim.status != CoverageStatus.UNRESOLVED
    assert security_dim.has_conflicting_evidence is False


# ===========================================================================
# Defect 3: Residual PDF Noise Filtering & Legitimate Preservation
# ===========================================================================


def test_pdf_noise_filters_reject_noise_and_preserve_legitimate_technical_claims():
    """Every noisy PDF pattern is suppressed while valid technical propositions remain intact."""
    noisy_samples = [
        # 1. FAQ Q&A prefix
        "Why do I see multiple processes for mysqld? mysqld is a single-process program, not a multi-process program.",
        "5107 A.2.5 Is there an advantage to using the InnoDB storage engine exclusively?",
        # 2. Standalone chapter references
        "It does not cover the default InnoDB storage engine or the NDB storage engine which are covered in Chapter 17, The InnoDB Storage Engine.",
        # 3. Standalone section references
        "For locking details, see Section 18.11.",
        # 4. SQL walkthrough fragments
        "Now, transaction one executes: UPDATE accounts SET balance = balance - 100.00 WHERE acctnum = 22222.",
        "Transaction one attempts to acquire a row-level lock on the specified row, but transaction two holds it.",
        # 5. Incomplete / walkthrough UPDATE statements
        "The first UPDATE statement successfully acquires a row-level lock on the specified row, so it succeeds.",
        "However, the second UPDATE statement finds that the row it is attempting to update has already been locked.",
        # 6. Deictic sentence fragments
        "These terms are commonly used in information about the MySQL database server.",
        "This acquires a row-level lock on the row with the specified account number.",
        "It also discusses the use of autocommit, consistent non-locking reads, and locking reads.",
        # 7. Generic section/chapter introductions
        "This section describes lock types used by InnoDB.",
        "This chapter covers use cases for special-purpose MySQL storage engines.",
        # 8. Standalone glossary / processor definitions
        "A type of processor that can take advantage of multithreaded programs, such as the MySQL server.",
        "locking read A SELECT statement that also performs a locking operation on an InnoDB table.",
    ]

    legitimate_samples = [
        "PostgreSQL 19 guarantees full ACID durability using write-ahead logging (WAL) before commit.",
        "In PostgreSQL, SELECT ... FOR UPDATE acquires row-level locks on retrieved rows so concurrent updates wait until commit (see Section 13.3).",
        "InnoDB uses next-key locking under REPEATABLE READ isolation to prevent phantom reads in range scans.",
        "Row-level security policies in PostgreSQL restrict tenant rows natively per database session role.",
        "MySQL 8.4 supports full-text indexes on InnoDB tables with transaction-safe DML operations and 16 KB default pages.",
        "Standard VACUUM reclaims dead tuple storage without blocking concurrent sequential reads or writes.",
    ]

    combined_text = "\n\n".join(noisy_samples + legitimate_samples)
    pre = preprocess_evidence_text(combined_text)
    passage = _make_passage("ev_pdf_mix", combined_text)
    claims = NativeClaimExtractor(is_offline=True, max_claims_per_passage=30).extract_claims([passage])
    extracted = [c.claim_text for c in claims]
    joined = " | ".join(extracted)

    for frag in noisy_samples:
        # Check sentence-level filter directly as well as end-to-end extraction
        cleaned_frag = preprocess_evidence_text(frag).cleaned_text
        if cleaned_frag:
            assert _is_meaningful_claim_sentence(cleaned_frag) is False, f"Noisy fragment passed filter: {cleaned_frag}"
        assert frag[:45] not in joined, f"Noisy fragment leaked into extracted claims: {frag}"

    assert "Why do I see multiple processes" not in pre.cleaned_text
    assert "covered in Chapter 17" not in pre.cleaned_text

    # All substantive technical claims preserved intact with numbers, qualifiers, and negations
    assert len(extracted) == len(legitimate_samples)
    for leg in legitimate_samples:
        assert leg in extracted, f"Legitimate technical passage dropped: {leg}"
