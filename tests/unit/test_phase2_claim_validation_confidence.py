"""Phase 2 (P1) Unit Tests: Claim Extraction, Evidence Validation & Confidence Calibration.

Covers:
1. P1-A: PDF text cleanup (wrapped sentences, hyphenation, table borders, TOC dot leaders,
   repeated headers/footers, page numbers, index entries, CLI prompts, zero DB mutation).
2. P1-B: Atomic claim extraction quality (noise filtering, technical number/negation/qualifier
   preservation, duplicate-chunk claim deduplication, provenance preservation).
3. P1-C: Removal of circular self-validation (originating passage excluded from independent
   corroboration, duplicate chunks excluded, intra-doc vs cross-source corroboration).
4. P1-D: Accurate contradiction detection (no self-contradiction on negative claims, no false
   contradictions from unrelated sentences or distinct PostgreSQL vs MySQL / version contexts,
   genuine contradictions preserved across ClaimValidator, Verifier, and Evaluator).
5. P1-E: Calibrated confidence model (single-source/weak retrieval cannot inflate
   overall_confidence; multi-source corroboration > single-source > uncorroborated > contested).
6. P1-F: Evidence quality assessment (LOCAL_DOCUMENT authority cannot produce 'high' scores
   on weak retrieval relevance or noisy/fragmented PDF chunks).
"""

from __future__ import annotations

import uuid

from app.engine.native.evidence.evaluator import NativeEvidenceEvaluator
from app.engine.native.evidence.models import (
    EvaluatedEvidenceCollection,
    EvidencePassage,
    EvidenceSource,
    SourceType,
)
from app.engine.native.evidence.quality_assessor import NativeEvidenceQualityAssessor
from app.engine.native.synthesis.claim_extractor import NativeClaimExtractor
from app.engine.native.synthesis.claim_validator import NativeClaimValidator
from app.engine.native.synthesis.knowledge_synthesizer import NativeKnowledgeSynthesizer
from app.engine.native.synthesis.models import (
    AtomicClaim,
    ClaimRelationship,
    ClaimType,
    ClaimValidationStatus,
)
from app.engine.native.synthesis.text_preprocessor import (
    detect_repeated_headers_footers,
    preprocess_evidence_text,
)
from app.engine.native.verification.models import EntailmentRelation, VerificationStatus
from app.engine.native.verification.verifier import NativeSemanticClaimVerifier


def _make_local_passage(
    evidence_id: str,
    text: str,
    doc_id: uuid.UUID | None = None,
    chunk_id: uuid.UUID | None = None,
    title: str = "PostgreSQL 18.0 Documentation",
    retrieval_score: float = 0.72,
    retrieval_method: str = "mock_lexical_overlap",
    query: str = "database concurrency mvcc",
) -> EvidencePassage:
    return EvidencePassage(
        evidence_id=evidence_id,
        text=text,
        source=EvidenceSource(
            source_type=SourceType.LOCAL_DOCUMENT,
            document_id=doc_id or uuid.uuid4(),
            chunk_id=chunk_id or uuid.uuid4(),
            workspace_id=uuid.uuid4(),
            project_id=uuid.uuid4(),
            title=title,
            domain="local_vault",
            publication_date="2025-09-01",
        ),
        retrieval_score=retrieval_score,
        retrieval_method=retrieval_method,
        query=query,
    )


# ===========================================================================
# 1. P1-A: PDF Text Cleanup
# ===========================================================================


def test_p1a_unwraps_broken_pdf_lines_and_strips_structural_noise():
    raw_pdf_chunk = (
        "PostgreSQL 18.0 Documentation\n"
        "Page 142\n"
        "13.2. Transaction Isolation\n"
        "13.2.1. Read Committed .............. 142\n"
        "+------------+------------+\n"
        "| col1       | 123        |\n"
        "+------------+------------+\n"
        "PostgreSQL uses Multi-Version Con-\n"
        "currency Control (MVCC) so readers never\n"
        "block writers during concurrent\n"
        "transactions.\n"
        "\n"
        "mysql> SHOW ENGINE INNODB STATUS;\n"
        "vacuumdb, 501, 502\n"
        "- 142 -\n"
    )
    res = preprocess_evidence_text(raw_pdf_chunk)

    assert "Multi-Version Concurrency Control (MVCC) so readers never block writers during concurrent transactions." in res.cleaned_text
    assert "+---" not in res.cleaned_text
    assert "Page 142" not in res.cleaned_text
    assert "142" not in res.cleaned_text
    assert "mysql>" not in res.cleaned_text
    assert "vacuumdb" not in res.cleaned_text
    assert res.was_cleaned is True
    assert res.cleaning_stats["borders_stripped"] >= 2
    assert res.cleaning_stats["toc_stripped"] >= 1
    assert res.cleaning_stats["page_numbers_stripped"] >= 1
    assert res.headings_detected == ["13.2. Transaction Isolation"]


def test_p1a_detects_repeated_headers_across_passages():
    pages = [
        "MySQL 8.4 Reference Manual\nInnoDB supports row-level locking for OLTP concurrency.\n101",
        "MySQL 8.4 Reference Manual\nThe InnoDB buffer pool caches table and index data in memory.\n102",
        "MySQL 8.4 Reference Manual\nRedo logs guarantee crash recovery for committed transactions.\n103",
    ]
    repeated = detect_repeated_headers_footers(pages, min_occurrences=3)
    assert "MySQL 8.4 Reference Manual" in repeated

    cleaned = preprocess_evidence_text(pages[0], repeated_lines=repeated)
    assert "MySQL 8.4 Reference Manual" not in cleaned.cleaned_text
    assert "InnoDB supports row-level locking for OLTP concurrency." in cleaned.cleaned_text


# ===========================================================================
# 2. P1-B: Claim Extraction Quality & Deduplication
# ===========================================================================


def test_p1b_filters_pdf_noise_and_preserves_complete_technical_claims():
    raw_text = (
        "14.1 Performance Tips Overview\n"
        "+------+------+\n"
        "See Section 14.2 for details.\n"
        "and writers never block.\n"
        "PostgreSQL 18.0 achieves 24% higher\n"
        "throughput when parallel workers do not\n"
        "exceed available CPU cores.\n"
        "SELECT * FROM pg_stat_activity;\n"
    )
    passage = _make_local_passage("ev_pg_1", raw_text)
    extractor = NativeClaimExtractor(is_offline=True)
    claims = extractor.extract_claims([passage])

    assert len(claims) == 1
    claim = claims[0]
    assert "24%" in claim.claim_text
    assert "18.0" in claim.claim_text
    assert "do not" in claim.claim_text
    assert claim.evidence_ids == ["ev_pg_1"]
    assert claim.metadata["originating_passage_id"] == "ev_pg_1"
    assert claim.metadata["section_heading"] == "14.1 Performance Tips Overview"
    assert passage.text == raw_text.strip()  # Raw passage text stays untouched


def test_p1b_deduplicates_duplicate_claims_across_chunks():
    text = "PostgreSQL VACUUM reclaims storage occupied by dead tuples in heap pages."
    p1 = _make_local_passage("ev_a", text)
    p2 = _make_local_passage("ev_b", text)
    extractor = NativeClaimExtractor(is_offline=True)
    claims = extractor.extract_claims([p1, p2])

    assert len(claims) == 1
    assert claims[0].evidence_ids == ["ev_a"]
    assert "ev_b" in claims[0].metadata.get("duplicate_origin_passage_ids", [])


# ===========================================================================
# 3. P1-C: No Circular Self-Validation
# ===========================================================================


def test_p1c_originating_passage_does_not_self_validate_as_supported():
    p_single = _make_local_passage(
        "ev_single",
        "PostgreSQL MVCC maintains snapshot isolation so readers do not wait for writers.",
        retrieval_score=0.75,
    )
    extractor = NativeClaimExtractor(is_offline=True)
    claims = extractor.extract_claims([p_single])
    assert len(claims) == 1

    validator = NativeClaimValidator(is_offline=True)
    val_res, links = validator.validate_claim(claims[0], [p_single])

    # Originating passage is recorded via provenance_origin link, NOT SUPPORTS
    origin_links = [l for l in links if l.evidence_id == "ev_single"]
    assert len(origin_links) == 1
    assert origin_links[0].evaluation_method == "provenance_origin"
    assert origin_links[0].relationship == ClaimRelationship.CONTEXTUAL

    # Honest single-source classification (not falsely marked SUPPORTED, not discarded as UNSUPPORTED)
    assert val_res.validation_status == ClaimValidationStatus.PARTIALLY_SUPPORTED
    assert val_res.confidence <= 0.55
    assert val_res.uncertainty >= 0.45
    assert any("not independently corroborated" in lim.lower() for lim in val_res.limitations)


def test_p1c_duplicate_chunk_does_not_count_as_independent_corroboration():
    doc_id = uuid.uuid4()
    chunk_id = uuid.uuid4()
    text = "PostgreSQL VACUUM reclaims dead tuples without locking concurrent sequential scans."
    p_origin = _make_local_passage("ev_orig", text, doc_id=doc_id, chunk_id=chunk_id)
    p_dup = _make_local_passage("ev_dup", text, doc_id=doc_id, chunk_id=chunk_id)

    extractor = NativeClaimExtractor(is_offline=True)
    claims = extractor.extract_claims([p_origin])
    validator = NativeClaimValidator(is_offline=True)
    val_res, _ = validator.validate_claim(claims[0], [p_origin, p_dup])

    assert val_res.validation_status != ClaimValidationStatus.SUPPORTED
    assert val_res.confidence <= 0.62


def test_p1c_distinct_independent_document_corroborates_claim():
    doc_pg = uuid.uuid4()
    doc_manual = uuid.uuid4()
    p_pg = _make_local_passage(
        "ev_pg",
        "Multi-Version Concurrency Control ensures readers never block concurrent write transactions.",
        doc_id=doc_pg,
        title="PostgreSQL Documentation",
        retrieval_score=0.82,
    )
    p_bench = _make_local_passage(
        "ev_bench",
        "Independent benchmark confirmed Multi-Version Concurrency Control ensures readers never block concurrent write transactions.",
        doc_id=doc_manual,
        title="Database Systems Benchmark",
        retrieval_score=0.84,
    )

    extractor = NativeClaimExtractor(is_offline=True)
    claims = extractor.extract_claims([p_pg])
    validator = NativeClaimValidator(is_offline=True)
    val_res, _ = validator.validate_claim(claims[0], [p_pg, p_bench])

    assert val_res.validation_status == ClaimValidationStatus.SUPPORTED
    assert "ev_bench" in val_res.supporting_evidence_ids
    assert val_res.confidence >= 0.66


# ===========================================================================
# 4. P1-D: Accurate Contradiction Detection (No Self / False Contradictions)
# ===========================================================================


def test_p1d_negative_claim_against_originating_passage_no_self_contradiction():
    text = (
        "VACUUM reclaims dead tuples cleanly. "
        "However, standard VACUUM does not return free disk space back to the operating system."
    )
    passage = _make_local_passage("ev_vac", text, retrieval_score=0.78)

    extractor = NativeClaimExtractor(is_offline=True)
    claims = extractor.extract_claims([passage])
    neg_claim = next(c for c in claims if "does not return" in c.claim_text)

    # 1. ClaimValidator must not flag self-opposition
    validator = NativeClaimValidator(is_offline=True)
    val_res, links = validator.validate_claim(neg_claim, [passage])
    assert val_res.opposing_evidence_ids == []
    assert val_res.validation_status != ClaimValidationStatus.CONTESTED
    assert not any(l.relationship == ClaimRelationship.OPPOSES for l in links)

    # 2. Semantic Verifier must recognize ENTAILS cleanly (no self-contradiction from negation)
    verifier = NativeSemanticClaimVerifier(is_offline=True)
    ver_rec = verifier.verify_claim(
        claim_id=neg_claim.claim_id,
        claim_text=neg_claim.claim_text,
        evidence_passages=[passage],
    )
    assert ver_rec.status == VerificationStatus.SUPPORTED
    assert ver_rec.contradicting_evidence_ids == []


def test_p1d_distinct_systems_or_versions_do_not_trigger_false_contradiction():
    p_pg = _make_local_passage(
        "ev_pg",
        "PostgreSQL 18.0 supports parallel index builds using shared worker memory.",
        title="PostgreSQL 18.0 Docs",
    )
    p_mysql = _make_local_passage(
        "ev_mysql",
        "MySQL 8.4 does not support parallel index builds using PostgreSQL shared worker memory syntax.",
        title="MySQL 8.4 Docs",
    )

    # 1. EvidenceEvaluator must not conflate PostgreSQL vs MySQL as self-contradictory
    evaluator = NativeEvidenceEvaluator()
    col = EvaluatedEvidenceCollection(objective="Parallel index builds", passages=[p_pg, p_mysql])
    evaluated = evaluator.evaluate_collection(col, deduplicate=False, detect_contradictions=True)
    assert evaluated.contradictions == []

    # 2. Verifier must classify differing system/version scope as neutral rather than CONTRADICTS
    verifier = NativeSemanticClaimVerifier(is_offline=True)
    detail = verifier.evaluate_passage_entailment(
        "PostgreSQL 18.0 supports parallel index builds using shared worker memory.",
        p_mysql,
    )
    assert detail.relation != EntailmentRelation.CONTRADICTS


def test_p1d_genuine_contradiction_still_detected():
    p_pos = _make_local_passage(
        "ev_pos",
        "Setting synchronous_commit off makes write transactions significantly faster and safe in benchmarks.",
        title="Study A",
    )
    p_neg = _make_local_passage(
        "ev_neg",
        "Independent testing found synchronous_commit off is unsafe and causes transaction data loss on crash.",
        title="Study B",
    )
    verifier = NativeSemanticClaimVerifier(is_offline=True)
    detail = verifier.evaluate_passage_entailment(
        "Setting synchronous_commit off is safe and makes write transactions faster.",
        p_neg,
    )
    assert detail.relation == EntailmentRelation.CONTRADICTS


# ===========================================================================
# 5. P1-E: Calibrated Confidence Score
# ===========================================================================


def test_p1e_overall_confidence_is_low_for_weak_uncorroborated_chunks():
    weak_single = _make_local_passage(
        "ev_weak",
        "PostgreSQL configuration files control runtime parameters for server processes.",
        retrieval_score=0.22,
        retrieval_method="mock_lexical_overlap",
        query="MVCC vs InnoDB crash recovery internals",
    )
    collection = EvaluatedEvidenceCollection(
        objective="Compare MVCC and InnoDB crash recovery internals",
        passages=[weak_single],
    )
    evaluated = NativeEvidenceEvaluator().evaluate_collection(collection)
    synthesizer = NativeKnowledgeSynthesizer(is_offline=True)
    knowledge = synthesizer.synthesize(evaluated)

    assert knowledge.claims
    assert all(c.validation_status != ClaimValidationStatus.SUPPORTED for c in knowledge.claims)
    # Must NOT inflate to ~0.68 without independent corroboration and strong retrieval relevance
    assert knowledge.overall_confidence <= 0.45


def test_p1e_multi_source_corroboration_exceeds_single_source_confidence():
    doc1, doc2 = uuid.uuid4(), uuid.uuid4()
    p1 = _make_local_passage(
        "ev_1",
        "In benchmark trials of 500 nodes, PostgreSQL WAL replication reduced failover latency by 35%.",
        doc_id=doc1,
        retrieval_score=0.88,
    )
    p2 = _make_local_passage(
        "ev_2",
        "Independent production telemetry confirmed PostgreSQL WAL replication reduced failover latency by 35% across 500 nodes.",
        doc_id=doc2,
        retrieval_score=0.86,
    )

    synthesizer = NativeKnowledgeSynthesizer(is_offline=True)
    single_eval = NativeEvidenceEvaluator().evaluate_collection(
        EvaluatedEvidenceCollection(objective="WAL replication latency", passages=[p1])
    )
    multi_eval = NativeEvidenceEvaluator().evaluate_collection(
        EvaluatedEvidenceCollection(objective="WAL replication latency", passages=[p1, p2])
    )

    k_single = synthesizer.synthesize(single_eval)
    k_multi = synthesizer.synthesize(multi_eval)
    assert k_multi.overall_confidence > k_single.overall_confidence


# ===========================================================================
# 6. P1-F: Evidence Quality Assessment
# ===========================================================================


def test_p1f_local_document_with_weak_retrieval_or_noise_does_not_score_high():
    assessor = NativeEvidenceQualityAssessor()

    # Noisy, fragmented PDF chunk + weak retrieval score despite valid LOCAL_DOCUMENT metadata
    noisy_weak = _make_local_passage(
        "ev_noisy",
        "+----+----+----+\n| id | x  | y  |\n+----+----+----+\nPage 12\n1.2 Overview ..... 12\n",
        retrieval_score=0.18,
        retrieval_method="mock_lexical_overlap",
    )
    clean_strong = _make_local_passage(
        "ev_clean",
        (
            "In randomized database benchmarks (n=200 workloads), write-ahead logging reduced recovery duration "
            "by 42% compared to unbuffered checkpoints while preserving strict ACID durability guarantees."
        ),
        retrieval_score=0.89,
        retrieval_method="mock_lexical_overlap",
    )

    assessment = assessor.assess(passages=[noisy_weak, clean_strong])
    q_noisy = assessment.passage_assessments["ev_noisy"]
    q_clean = assessment.passage_assessments["ev_clean"]

    assert q_noisy.quality_tier != "high"
    assert q_noisy.passage_quality_score < 0.70
    assert q_clean.passage_quality_score > q_noisy.passage_quality_score
    assert q_clean.quality_tier == "high"


def test_p1_no_forbidden_imports_in_text_preprocessor():
    import ast
    from pathlib import Path

    forbidden = {"knowledge_storm", "dspy", "langchain", "litellm", "wikipedia", "trafilatura"}
    target = Path(__file__).resolve().parent.parent.parent / "app" / "engine" / "native" / "synthesis" / "text_preprocessor.py"
    tree = ast.parse(target.read_text(encoding="utf-8"), filename=str(target))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0].lower() not in forbidden
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0].lower() not in forbidden
