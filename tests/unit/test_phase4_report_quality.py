"""Unit tests for Research Phase 4: Report Quality Improvements.

Covers all five Phase 4 workstreams:
- Problem A: Claim deduplication with safeguards for distinct numbers, conditions, systems, negations, and opposing claims
- Problem B: Report structure, ordering, executive summary honesty, non-boilerplate perspectives, and grounded conclusions
- Problem C: Citation & claim attribution, substantive verbatim snippets, no duplicate markers, local provenance
- Problem D: Explicit handling across supported, partially_supported, insufficient_evidence, unverifiable, and contradicted/contested claims
- Problem E: Clear source labels, non-redundant titles, duplicate reference consolidation, and nullable-URL contract compatibility
"""

from __future__ import annotations

import re
import uuid

from app.engine.native.claim_dedup import (
    claims_are_near_duplicates,
    deduplicate_claims,
)
from app.engine.native.evidence.models import (
    EvaluatedEvidenceCollection,
    EvidencePassage,
    EvidenceSource,
    SourceType,
)
from app.engine.native.orchestrator.models import NativeResearchResult
from app.engine.native.perspective_discovery.models import EpistemicStance, ResearchDomain
from app.engine.native.planning.models import ResearchPlan, ResearchTask
from app.engine.native.reporting.citation_renderer import NativeCitationRenderer
from app.engine.native.reporting.models import ReportCitation, ReportGenerationConfig
from app.engine.native.reporting.report_builder import NativeReportBuilder
from app.engine.native.reporting.section_generator import NativeSectionGenerator
from app.engine.native.synthesis.claim_validator import NativeClaimValidator
from app.engine.native.synthesis.models import (
    AtomicClaim,
    ClaimType,
    ClaimValidationStatus,
    SynthesizedKnowledge,
)
from app.worker.tasks import _normalize_native_result


def _local_passage(
    ev_id: str,
    text: str,
    *,
    title: str = "PostgreSQL 19.0 Manual",
    filename: str = "postgresql-19-A4.pdf",
    doc_id: uuid.UUID | None = None,
    chunk_id: uuid.UUID | None = None,
    page_number: int | None = 548,
    stance: EpistemicStance = EpistemicStance.ANALYTICAL,
    score: float = 0.85,
    query: str = "database concurrency and security",
) -> EvidencePassage:
    return EvidencePassage(
        evidence_id=ev_id,
        text=text,
        source=EvidenceSource(
            source_type=SourceType.LOCAL_DOCUMENT,
            document_id=doc_id or uuid.uuid4(),
            chunk_id=chunk_id or uuid.uuid4(),
            title=title,
            domain="local_vault",
            provenance_metadata={
                "source_type": "local_document",
                "original_filename": filename,
                "page_number": page_number,
            }
            if page_number is not None
            else {"source_type": "local_document", "original_filename": filename},
        ),
        retrieval_score=score,
        retrieval_method="lexical_bm25",
        perspective_stance=stance,
        query=query,
    )


def _web_passage(
    ev_id: str,
    text: str,
    *,
    url: str = "https://example.org/research/acid-study",
    title: str = "Acid Transactions Study",
    domain: str = "example.org",
    stance: EpistemicStance = EpistemicStance.EMPIRICAL,
    query: str = "database concurrency and security",
) -> EvidencePassage:
    return EvidencePassage(
        evidence_id=ev_id,
        text=text,
        source=EvidenceSource(
            source_type=SourceType.WEB,
            url=url,
            title=title,
            domain=domain,
        ),
        retrieval_score=0.90,
        retrieval_method="tavily_search",
        perspective_stance=stance,
        query=query,
    )


# ---------------------------------------------------------------------------
# Problem A: Claim Deduplication & Safeguards
# ---------------------------------------------------------------------------


def test_problem_a_exact_and_near_duplicate_claims_merge_preferring_stronger_evidence() -> None:
    doc_a = uuid.uuid4()
    doc_b = uuid.uuid4()
    p_weak = _local_passage(
        "ev_dup_1",
        "InnoDB supports row-level locking without lock escalation to table locks.",
        doc_id=doc_a,
        page_number=100,
        score=0.55,
    )
    p_strong = _local_passage(
        "ev_dup_2",
        "InnoDB provides row-level locking without escalating locks to coarser table granularity.",
        doc_id=doc_b,
        page_number=101,
        score=0.92,
    )
    c_partial = AtomicClaim(
        claim_id="cl_partial",
        claim_text="InnoDB supports row-level locking without escalating to table locks.",
        topic="Locking",
        claim_type=ClaimType.DESCRIPTIVE,
        perspective_stance=EpistemicStance.ANALYTICAL,
        evidence_ids=["ev_dup_1"],
        supporting_evidence_ids=["ev_dup_1"],
        confidence=0.48,
        validation_status=ClaimValidationStatus.PARTIALLY_SUPPORTED,
    )
    c_supported = AtomicClaim(
        claim_id="cl_supported",
        claim_text="InnoDB supports row-level locks without escalating to table lock granularity.",
        topic="Locking",
        claim_type=ClaimType.DESCRIPTIVE,
        perspective_stance=EpistemicStance.PRACTITIONER,
        evidence_ids=["ev_dup_2"],
        supporting_evidence_ids=["ev_dup_1", "ev_dup_2"],
        confidence=0.81,
        validation_status=ClaimValidationStatus.SUPPORTED,
    )

    assert claims_are_near_duplicates(c_partial, c_supported)
    deduped = deduplicate_claims(
        [c_partial, c_supported],
        passages={"ev_dup_1": p_weak, "ev_dup_2": p_strong},
    )
    assert len(deduped) == 1
    winner = deduped[0]
    assert winner.claim_id == "cl_supported"
    assert winner.validation_status == ClaimValidationStatus.SUPPORTED
    # Confidence must never be inflated beyond the canonical winner, and evidence IDs stay deduplicated
    assert winner.confidence == 0.81
    assert winner.supporting_evidence_ids == ["ev_dup_1", "ev_dup_2"]
    assert "analytical" in (winner.metadata.get("co_observed_stances") or [])


def test_problem_a_preserves_distinct_numbers_conditions_systems_and_negations() -> None:
    base = AtomicClaim(
        claim_id="c_base",
        claim_text="InnoDB sets REPEATABLE READ as the default transaction isolation level.",
        topic="Isolation",
        validation_status=ClaimValidationStatus.SUPPORTED,
    )
    diff_system = AtomicClaim(
        claim_id="c_pg",
        claim_text="PostgreSQL sets READ COMMITTED as the default transaction isolation level.",
        topic="Isolation",
        validation_status=ClaimValidationStatus.SUPPORTED,
    )
    diff_num = AtomicClaim(
        claim_id="c_num1",
        claim_text="Replication lag stays below 15% under peak multi-tenant write throughput.",
        topic="Replication",
        validation_status=ClaimValidationStatus.PARTIALLY_SUPPORTED,
    )
    diff_num2 = AtomicClaim(
        claim_id="c_num2",
        claim_text="Replication lag stays below 35% under peak multi-tenant write throughput.",
        topic="Replication",
        validation_status=ClaimValidationStatus.PARTIALLY_SUPPORTED,
    )
    cond_unqualified = AtomicClaim(
        claim_id="c_cond1",
        claim_text="Row-level locks guarantee deterministic serial execution order across sessions.",
        topic="Locking",
        validation_status=ClaimValidationStatus.PARTIALLY_SUPPORTED,
    )
    cond_qualified = AtomicClaim(
        claim_id="c_cond2",
        claim_text="Row-level locks guarantee deterministic serial execution order only when SERIALIZABLE mode is enabled.",
        topic="Locking",
        validation_status=ClaimValidationStatus.PARTIALLY_SUPPORTED,
    )
    negated = AtomicClaim(
        claim_id="c_neg",
        claim_text="Row-level locks do not guarantee deterministic serial execution order across sessions.",
        topic="Locking",
        validation_status=ClaimValidationStatus.CONTESTED,
    )

    assert not claims_are_near_duplicates(base, diff_system)
    assert not claims_are_near_duplicates(diff_num, diff_num2)
    assert not claims_are_near_duplicates(cond_unqualified, cond_qualified)
    assert not claims_are_near_duplicates(cond_unqualified, negated)

    kept = deduplicate_claims(
        [base, diff_system, diff_num, diff_num2, cond_unqualified, cond_qualified, negated]
    )
    assert len(kept) == 7


# ---------------------------------------------------------------------------
# Problem B: Report Structure & Readability
# ---------------------------------------------------------------------------


def test_problem_b_report_structure_ordering_no_filler_and_honest_summary() -> None:
    doc_pg = uuid.uuid4()
    doc_my = uuid.uuid4()
    p1 = _local_passage(
        "ev_pg_mvcc",
        "PostgreSQL implements MVCC snapshots so readers never block writers during concurrent queries.",
        title="PostgreSQL Manual",
        doc_id=doc_pg,
        page_number=538,
        stance=EpistemicStance.ANALYTICAL,
    )
    p2 = _local_passage(
        "ev_my_lock",
        "MySQL InnoDB uses gap locking in REPEATABLE READ mode to prevent phantom rows.",
        title="MySQL Manual",
        doc_id=doc_my,
        page_number=3021,
        stance=EpistemicStance.EMPIRICAL,
    )

    claims = [
        AtomicClaim(
            claim_id="cl_pg",
            claim_text="PostgreSQL implements MVCC snapshots so readers never block writers during concurrent queries.",
            topic="MVCC",
            claim_type=ClaimType.DESCRIPTIVE,
            perspective_stance=EpistemicStance.ANALYTICAL,
            evidence_ids=["ev_pg_mvcc"],
            supporting_evidence_ids=["ev_pg_mvcc"],
            validation_status=ClaimValidationStatus.PARTIALLY_SUPPORTED,
        ),
        AtomicClaim(
            claim_id="cl_pg_dup",
            claim_text="PostgreSQL utilizes MVCC snapshots allowing readers to proceed without blocking concurrent writers.",
            topic="MVCC",
            claim_type=ClaimType.DESCRIPTIVE,
            perspective_stance=EpistemicStance.PRACTITIONER,
            evidence_ids=["ev_pg_mvcc"],
            supporting_evidence_ids=["ev_pg_mvcc"],
            validation_status=ClaimValidationStatus.PARTIALLY_SUPPORTED,
        ),
        AtomicClaim(
            claim_id="cl_my",
            claim_text="MySQL InnoDB uses gap locking in REPEATABLE READ mode to prevent phantom rows.",
            topic="Locking",
            claim_type=ClaimType.DESCRIPTIVE,
            perspective_stance=EpistemicStance.EMPIRICAL,
            evidence_ids=["ev_my_lock"],
            supporting_evidence_ids=["ev_my_lock"],
            validation_status=ClaimValidationStatus.SUPPORTED,
        ),
        AtomicClaim(
            claim_id="cl_insuff",
            claim_text="Cross-region failover latency under tenant spikes reaches sub-millisecond SLA.",
            topic="Failover Latency",
            claim_type=ClaimType.EMPIRICAL,
            evidence_ids=[],
            validation_status=ClaimValidationStatus.INSUFFICIENT_EVIDENCE,
        ),
    ]
    knowledge = SynthesizedKnowledge(
        research_objective="Compare PostgreSQL and MySQL for multi-tenant SaaS concurrency",
        claims=claims,
        overall_confidence=0.62,
        limitations=["Offline lexical mode.", "Offline lexical mode."],
        unresolved_questions=["What is measured cross-region failover latency under spike workloads?"],
    )

    report = NativeReportBuilder(is_offline=True).build_report(
        knowledge=knowledge,
        passages=[p1, p2],
    )
    md = report.to_markdown()

    # Executive summary highlights actual substantiated/qualified findings & deficits without fake certainty
    assert "preliminary" in report.executive_summary.lower() or "MySQL InnoDB uses gap locking" in report.executive_summary
    assert "previously detailed in the empirical, contested, or hypothesis sections" not in md

    # Duplicate limitations removed
    lim_sec = next(s for s in report.sections if s.section_type == "limitations")
    assert len(lim_sec.paragraphs) == 1

    # Logical section ordering: main_findings appears before unsupported_areas, limitations, conclusion
    sec_types = [s.section_type for s in report.sections]
    assert sec_types.index("main_findings") < sec_types.index("unsupported_areas")
    assert sec_types.index("unsupported_areas") < sec_types.index("limitations")
    assert sec_types.index("limitations") < sec_types.index("conclusion")

    # Near-duplicate MVCC claim was deduplicated cleanly
    main_sec = next(s for s in report.sections if s.section_type == "main_findings")
    assert len(main_sec.paragraphs) == 2


# ---------------------------------------------------------------------------
# Problem C: Citation & Claim Attribution + Substantive Verbatim Snippets
# ---------------------------------------------------------------------------


def test_problem_c_citation_snippet_strips_toc_and_blocks_unrelated_same_doc_attachment() -> None:
    doc_id = uuid.uuid4()
    toc_prefixed_text = (
        "17.18 InnoDB Backup and Recovery ............................................... 3283\n"
        "Section 18.7, \"The MERGE Storage Engine\"\n"
        "InnoDB uses a multi-version storage engine that retains prior versions of changed rows for consistent reads.\n"
        "Old row versions are stored inside the undo tablespace."
    )
    p_substantive = _local_passage(
        "ev_subst",
        toc_prefixed_text,
        title="MySQL 8.4 Reference Manual",
        filename="refman-8.4-en.pdf",
        doc_id=doc_id,
        page_number=2986,
    )
    p_unrelated_same_doc = _local_passage(
        "ev_same_doc_unrelated",
        "The mysqlbackup command archives .ibd tablespace files and configuration manifests.",
        title="MySQL 8.4 Reference Manual",
        filename="refman-8.4-en.pdf",
        doc_id=doc_id,
        page_number=3100,
    )
    p_pure_toc = _local_passage(
        "ev_pure_toc",
        "Section 20.5.5, \"Support For IPv6\"\nSection 15.2.12, \"REPLACE Statement\"",
        title="MySQL 8.4 Reference Manual",
        filename="refman-8.4-en.pdf",
        doc_id=doc_id,
        page_number=2911,
    )

    claim = AtomicClaim(
        claim_id="cl_mvcc_undo",
        claim_text="InnoDB uses a multi-version storage engine retaining prior row versions for consistent reads.",
        topic="MVCC",
        claim_type=ClaimType.DESCRIPTIVE,
        evidence_ids=["ev_same_doc_unrelated", "ev_pure_toc", "ev_subst"],
        supporting_evidence_ids=["ev_subst"],
        validation_status=ClaimValidationStatus.PARTIALLY_SUPPORTED,
    )
    filtered = NativeSectionGenerator._filter_substantiating_evidence_ids(
        claim,
        {
            p_substantive.evidence_id: p_substantive,
            p_unrelated_same_doc.evidence_id: p_unrelated_same_doc,
            p_pure_toc.evidence_id: p_pure_toc,
        },
    )
    assert filtered == ["ev_subst"]

    # Also test claim validator directly: scattered whole-chunk words without local sentence support don't yield SUPPORTS
    claim_rls = AtomicClaim(
        claim_id="cl_rls_strict",
        claim_text="PostgreSQL row level security policies enforce tenant access predicates automatically.",
        topic="Security",
        metadata={"originating_passage_id": "other"},
    )
    unrelated_chunk = _local_passage(
        "ev_scattered",
        (
            "PostgreSQL documentation describes configuration files.\n"
            "Tenant applications require careful password policies.\n"
            "Security administrators review network access rules.\n"
            "Row counts automatically trigger vacuum thresholds at the row level."
        ),
        doc_id=uuid.uuid4(),
        page_number=42,
    )
    validator = NativeClaimValidator(is_offline=True)
    link = validator._evaluate_link(claim_rls, unrelated_chunk, is_source_passage=False, opposing_passage_ids=[])
    assert link.relationship.value != "supports"

    # Snippet must be verbatim prose from source text without leading TOC dot leaders
    renderer = NativeCitationRenderer()
    num = renderer.register_evidence(
        evidence_id=p_substantive.evidence_id,
        claim_id=claim.claim_id,
        passage=p_substantive,
        claim_text=claim.claim_text,
    )
    cite = renderer.get_all_citations()[0]
    assert num == 1
    assert cite.snippet is not None
    assert "multi-version storage engine" in cite.snippet
    assert "3283" not in cite.snippet
    assert "Section 18.7" not in cite.snippet
    assert cite.snippet in toc_prefixed_text
    assert renderer.deduplicate_inline_markers("Text [1][1] and [2, 2].") == "Text [1] and [2]."


# ---------------------------------------------------------------------------
# Problem D: Presentation By Validation Status
# ---------------------------------------------------------------------------


def test_problem_d_presents_all_validation_statuses_accurately_and_honestly() -> None:
    p_sup_a = _local_passage("ev_a", "PostgreSQL supports row-level security policies per database table.", doc_id=uuid.uuid4(), page_number=110)
    p_sup_b = _web_passage("ev_b", "PostgreSQL row-level security restricts tenant rows per policy expression.")
    p_part = _local_passage("ev_part", "InnoDB gap locks protect index key ranges during serializable scans.", doc_id=uuid.uuid4(), page_number=412)
    p_snap_sup = _local_passage("ev_snap_sup", "Snapshot isolation executes concurrent read transactions without blocking serialization overhead.", doc_id=uuid.uuid4(), page_number=540)
    p_opp = _web_passage("ev_opp", "Serializable snapshot isolation avoids write skew by aborting conflicting concurrent transactions.", url="https://example.org/ssi")

    claims = [
        AtomicClaim(
            claim_id="cl_supported",
            claim_text="PostgreSQL enforces row-level security policies per table across tenants.",
            topic="RLS",
            claim_type=ClaimType.EMPIRICAL,
            evidence_ids=["ev_a", "ev_b"],
            supporting_evidence_ids=["ev_a", "ev_b"],
            validation_status=ClaimValidationStatus.SUPPORTED,
        ),
        AtomicClaim(
            claim_id="cl_partial",
            claim_text="InnoDB gap locks protect index key ranges during serializable scans.",
            topic="Locking",
            claim_type=ClaimType.DESCRIPTIVE,
            evidence_ids=["ev_part"],
            supporting_evidence_ids=["ev_part"],
            validation_status=ClaimValidationStatus.PARTIALLY_SUPPORTED,
        ),
        AtomicClaim(
            claim_id="cl_insuff",
            claim_text="Multi-region write latency under quorum sync remains under 5ms globally.",
            topic="Geo-Replication",
            claim_type=ClaimType.STATISTICAL,
            evidence_ids=["ev_part"],
            validation_status=ClaimValidationStatus.INSUFFICIENT_EVIDENCE,
        ),
        AtomicClaim(
            claim_id="cl_unverif",
            claim_text="Proprietary benchmark claims 10x throughput gain without hardware upgrades.",
            topic="Benchmarks",
            claim_type=ClaimType.EMPIRICAL,
            evidence_ids=["ev_part"],
            supporting_evidence_ids=["ev_part"],
            validation_status=ClaimValidationStatus.PARTIALLY_SUPPORTED,
            metadata={"verification_status": "unverifiable"},
        ),
        AtomicClaim(
            claim_id="cl_contra",
            claim_text="Snapshot isolation guarantees serialization without aborting concurrent transactions.",
            topic="Isolation",
            claim_type=ClaimType.EMPIRICAL,
            evidence_ids=["ev_snap_sup", "ev_opp"],
            supporting_evidence_ids=["ev_snap_sup"],
            opposing_evidence_ids=["ev_opp"],
            validation_status=ClaimValidationStatus.CONTESTED,
            uncertainty=0.82,
        ),
    ]
    knowledge = SynthesizedKnowledge(
        research_objective="Evaluate database security and concurrency guarantees",
        claims=claims,
        overall_confidence=0.55,
    )

    report = NativeReportBuilder(is_offline=True).build_report(
        knowledge=knowledge,
        passages=[p_sup_a, p_sup_b, p_part, p_snap_sup, p_opp],
    )

    main_sec = next(s for s in report.sections if s.section_type == "main_findings")
    main_text = "\n".join(p.text for p in main_sec.paragraphs)
    assert "row-level security policies per table" in main_text
    assert "gap locks protect index key ranges" in main_text
    assert "partially supported" in main_text.lower()
    # Insufficient & unverifiable & contested claims must NEVER be presented in main_findings
    assert "cl_insuff" not in main_sec.claim_ids
    assert "cl_unverif" not in main_sec.claim_ids
    assert "cl_contra" not in main_sec.claim_ids

    unsup_sec = next(s for s in report.sections if s.section_type == "unsupported_areas")
    unsup_text = "\n".join(p.text for p in unsup_sec.paragraphs)
    assert "Insufficient Evidence" in unsup_text
    assert "Unverifiable Claim" in unsup_text
    assert "absence of sufficient evidence does not establish" in unsup_text.lower()
    assert all(p.citation_numbers == [] and p.evidence_ids == [] for p in unsup_sec.paragraphs)

    contested_sec = next(s for s in report.sections if s.section_type == "contested_findings")
    assert "ev_snap_sup" in contested_sec.evidence_ids and "ev_opp" in contested_sec.evidence_ids
    assert ".." not in contested_sec.paragraphs[0].text

    concl_sec = next(s for s in report.sections if s.section_type == "conclusion")
    assert "unverified" in concl_sec.paragraphs[0].text.lower()


# ---------------------------------------------------------------------------
# Problem E: Source Presentation, Reference Consolidation & Contract Compatibility
# ---------------------------------------------------------------------------


def test_problem_e_consolidates_duplicate_page_and_url_references_and_keeps_0013_contract() -> None:
    shared_doc_id = uuid.uuid4()
    p_same_page_1 = _local_passage(
        "ev_p67_a",
        "InnoDB uses repeatable read isolation as the default consistent read level.",
        title="MySQL 8.4 Reference Manual",
        filename="refman-8.4.pdf",
        doc_id=shared_doc_id,
        chunk_id=uuid.uuid4(),
        page_number=67,
    )
    p_same_page_2 = _local_passage(
        "ev_p67_b",
        "Consistent nonlocking reads use undo log snapshots without setting table locks.",
        title="MySQL 8.4 Reference Manual",
        filename="refman-8.4.pdf",
        doc_id=shared_doc_id,
        chunk_id=uuid.uuid4(),
        page_number=67,
    )
    p_other_page = _local_passage(
        "ev_p550",
        "PostgreSQL SELECT FOR UPDATE acquires row-level locks on matched tuples.",
        title="postgresql-19-A4",
        filename="postgresql-19-A4.pdf",
        doc_id=uuid.uuid4(),
        chunk_id=uuid.uuid4(),
        page_number=550,
    )
    p_web_1 = _web_passage(
        "ev_w1",
        "Postgres 19 introduces asynchronous I/O improvements for sequential scans.",
        url="https://postgresql.org/docs/19/release",
        title="PostgreSQL 19 Release Notes",
    )
    p_web_2 = _web_passage(
        "ev_w2",
        "Release notes also summarize planner optimization enhancements.",
        url="https://postgresql.org/docs/19/release/",
        title="PostgreSQL 19 Release Notes",
    )

    renderer = NativeCitationRenderer()
    n1 = renderer.register_evidence("ev_p67_a", claim_id="c1", passage=p_same_page_1, claim_text=p_same_page_1.text)
    n2 = renderer.register_evidence("ev_p67_b", claim_id="c2", passage=p_same_page_2, claim_text=p_same_page_2.text)
    n3 = renderer.register_evidence("ev_p550", claim_id="c3", passage=p_other_page, claim_text=p_other_page.text)
    n4 = renderer.register_evidence("ev_w1", claim_id="c4", passage=p_web_1, claim_text=p_web_1.text)
    n5 = renderer.register_evidence("ev_w2", claim_id="c5", passage=p_web_2, claim_text=p_web_2.text)

    # Same document + same page consolidates cleanly into one reference; different pages stay separate; trailing slash URL consolidates
    assert n1 == n2 == 1
    assert n3 == 2
    assert n4 == n5 == 3

    cites = renderer.get_all_citations()
    assert len(cites) == 3

    ref_1 = cites[0].format_reference()
    ref_2 = cites[1].format_reference()
    ref_3 = cites[2].format_reference()

    assert ref_1 == "[1] MySQL 8.4 Reference Manual / refman-8.4.pdf — Page 67 (local_vault)"
    # Redundant stem 'postgresql-19-A4 / postgresql-19-A4.pdf' simplifies cleanly while keeping filename & page
    assert ref_2 == "[2] postgresql-19-A4.pdf — Page 550 (local_vault)"
    assert ref_3 == "[3] PostgreSQL 19 Release Notes - https://postgresql.org/docs/19/release"

    # Full report + worker persistence normalization preserves Migration 0013 local_document nullable URL contract
    knowledge = SynthesizedKnowledge(
        research_objective="Compare PostgreSQL 19 and MySQL 8.4 locking and replication",
        claims=[
            AtomicClaim(
                claim_id="c1",
                claim_text=p_same_page_1.text,
                topic="Isolation",
                evidence_ids=["ev_p67_a"],
                supporting_evidence_ids=["ev_p67_a"],
                validation_status=ClaimValidationStatus.SUPPORTED,
            ),
            AtomicClaim(
                claim_id="c3",
                claim_text=p_other_page.text,
                topic="Locking",
                evidence_ids=["ev_p550"],
                supporting_evidence_ids=["ev_p550"],
                validation_status=ClaimValidationStatus.SUPPORTED,
            ),
            AtomicClaim(
                claim_id="c4",
                claim_text=p_web_1.text,
                topic="Replication",
                evidence_ids=["ev_w1"],
                supporting_evidence_ids=["ev_w1"],
                validation_status=ClaimValidationStatus.SUPPORTED,
            ),
        ],
        overall_confidence=0.82,
    )
    report = NativeReportBuilder(is_offline=True).build_report(
        knowledge=knowledge,
        passages=[p_same_page_1, p_same_page_2, p_other_page, p_web_1, p_web_2],
    )
    _article_text, _outline, persisted_refs, _report_json, _draft_article = _normalize_native_result(
        NativeResearchResult(
            job_id=uuid.uuid4(),
            workspace_id=uuid.uuid4(),
            status="completed",
            report=report,
            evidence=EvaluatedEvidenceCollection(
                objective=knowledge.research_objective,
                passages=[p_same_page_1, p_other_page, p_web_1],
            ),
            knowledge=knowledge,
        )
    )
    local_refs = [r for r in persisted_refs if r["source_type"] == "local_document"]
    web_refs = [r for r in persisted_refs if r["source_type"] == "web"]
    assert len(local_refs) == 2
    assert len(web_refs) == 1
    assert all(r["url"] is None and r["document_id"] and r["chunk_id"] and r["page"] for r in local_refs)
    assert web_refs[0]["url"] == "https://postgresql.org/docs/19/release"
