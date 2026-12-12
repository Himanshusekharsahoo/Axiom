"""Unit tests for Research Phase 3 — Workstream P3-C: Balanced Multi-Perspective Synthesis & Comparative Reporting."""

import uuid

from app.engine.native.evidence.models import (
    EvaluatedEvidenceCollection,
    EvidencePassage,
    EvidenceSource,
    SourceType,
)
from app.engine.native.perspective_discovery.models import EpistemicStance, ResearchDomain
from app.engine.native.planning.models import ResearchPlan, ResearchTask
from app.engine.native.reporting.report_builder import NativeReportBuilder
from app.engine.native.synthesis.claim_extractor import (
    NativeClaimExtractor,
    balance_passages_by_stance,
)
from app.engine.native.synthesis.knowledge_synthesizer import NativeKnowledgeSynthesizer
from app.engine.native.synthesis.models import (
    AtomicClaim,
    ClaimType,
    ClaimValidationStatus,
    SynthesizedKnowledge,
)


def _doc_passage(
    eid: str,
    text: str,
    title: str,
    doc_id: uuid.UUID,
    stance: EpistemicStance,
    score: float = 0.70,
    query: str = "postgres mysql database",
) -> EvidencePassage:
    return EvidencePassage(
        evidence_id=eid,
        text=text,
        source=EvidenceSource(
            source_type=SourceType.LOCAL_DOCUMENT,
            title=title,
            domain="local_vault",
            document_id=doc_id,
            chunk_id=uuid.uuid4(),
        ),
        retrieval_score=score,
        retrieval_method="lexical_bm25",
        perspective_stance=stance,
        query=query,
    )


def test_stratified_perspective_balancing_preserves_skeptical_across_overflow() -> None:
    """When >50 passages are ordered practitioner/analytical-first then skeptical-last, skeptical still reaches extraction & report."""
    doc_pg = uuid.uuid4()
    doc_my = uuid.uuid4()
    passages = []

    for i in range(30):
        passages.append(
            _doc_passage(
                f"ev_p_{i}",
                f"PostgreSQL operational tuning guideline {i} configures connection pooling and checkpoint intervals for throughput.",
                "PostgreSQL 19.0 Manual",
                doc_pg,
                EpistemicStance.PRACTITIONER,
            )
        )
    for i in range(25):
        passages.append(
            _doc_passage(
                f"ev_a_{i}",
                f"MySQL analytical query planner note {i} describes B-tree index cardinality estimation during joins.",
                "MySQL 8.4 Manual",
                doc_my,
                EpistemicStance.ANALYTICAL,
            )
        )
    for i in range(10):
        passages.append(
            _doc_passage(
                f"ev_s_{i}",
                f"PostgreSQL lock contention risk {i} causes transaction serialization failures and write amplification under heavy load.",
                "PostgreSQL 19.0 Manual",
                doc_pg,
                EpistemicStance.SKEPTICAL,
            )
        )

    balanced = balance_passages_by_stance(passages, max_passages=50)
    stances = {p.perspective_stance for p in balanced}
    assert stances == {EpistemicStance.PRACTITIONER, EpistemicStance.ANALYTICAL, EpistemicStance.SKEPTICAL}

    plan = ResearchPlan(
        topic="Compare PostgreSQL 19.0 and MySQL 8.4 across concurrency and security",
        normalized_goal="Compare PostgreSQL 19.0 and MySQL 8.4 across concurrency and security",
        domain=ResearchDomain.TECHNOLOGY,
        tasks=[
            ResearchTask(
                task_id="t1",
                perspective_stance=EpistemicStance.PRACTITIONER,
                objective="Evaluate operational tuning",
                target_questions=["How are connection pools tuned?"],
            ),
            ResearchTask(
                task_id="t2",
                perspective_stance=EpistemicStance.ANALYTICAL,
                objective="Evaluate indexing",
                target_questions=["How does B-tree cardinality behave?"],
            ),
            ResearchTask(
                task_id="t3",
                perspective_stance=EpistemicStance.SKEPTICAL,
                objective="Evaluate failure modes and risks",
                target_questions=["What lock contention failures occur?"],
            ),
        ],
    )

    synth = NativeKnowledgeSynthesizer(max_passages=50, max_total_claims=60, is_offline=True)
    collection = EvaluatedEvidenceCollection(objective=plan.topic, passages=passages)
    knowledge = synth.synthesize(evidence=collection, plan=plan)

    claim_stances = {c.perspective_stance for c in knowledge.claims}
    assert EpistemicStance.SKEPTICAL in claim_stances

    report = NativeReportBuilder(is_offline=True).build_report(
        knowledge=knowledge,
        passages=passages,
        plan=plan,
    )
    persp_titles = [s.title.lower() for s in report.sections if s.section_type == "perspective_analysis"]
    assert any("skeptical" in t for t in persp_titles)


def test_comparative_criterion_synthesis_preserves_status_and_distinct_citations() -> None:
    """Criterion comparison pairs PostgreSQL vs MySQL without false SUPPORTED promotion across distinct works."""
    doc_pg = uuid.uuid4()
    doc_my = uuid.uuid4()
    p_pg = _doc_passage(
        "ev_pg_acid",
        "PostgreSQL supports Multiversion Concurrency Control (MVCC) and strict serializable snapshot isolation.",
        "PostgreSQL 19.0 Manual",
        doc_pg,
        EpistemicStance.ANALYTICAL,
        score=0.78,
        query="ACID MVCC snapshot isolation",
    )
    p_my = _doc_passage(
        "ev_my_acid",
        "MySQL InnoDB implements MVCC with repeatable read as default isolation and clustered primary indexes.",
        "MySQL 8.4 Manual",
        doc_my,
        EpistemicStance.ANALYTICAL,
        score=0.76,
        query="ACID MVCC isolation",
    )

    c_pg = AtomicClaim(
        claim_id="c_pg_1",
        claim_text="PostgreSQL supports Multiversion Concurrency Control (MVCC) and strict serializable snapshot isolation.",
        claim_type=ClaimType.DESCRIPTIVE,
        topic="ACID Compliance & MVCC",
        perspective_stance=EpistemicStance.ANALYTICAL,
        evidence_ids=[p_pg.evidence_id],
        supporting_evidence_ids=[p_pg.evidence_id],
        validation_status=ClaimValidationStatus.PARTIALLY_SUPPORTED,
    )
    c_my = AtomicClaim(
        claim_id="c_my_1",
        claim_text="MySQL InnoDB implements MVCC with repeatable read as default isolation.",
        claim_type=ClaimType.DESCRIPTIVE,
        topic="ACID Compliance & MVCC",
        perspective_stance=EpistemicStance.ANALYTICAL,
        evidence_ids=[p_my.evidence_id],
        supporting_evidence_ids=[p_my.evidence_id],
        validation_status=ClaimValidationStatus.PARTIALLY_SUPPORTED,
    )

    plan = ResearchPlan(
        topic="Compare PostgreSQL 19.0 and MySQL 8.4 across ACID Compliance & MVCC",
        normalized_goal="Compare PostgreSQL 19.0 and MySQL 8.4 across ACID Compliance & MVCC",
        domain=ResearchDomain.TECHNOLOGY,
        tasks=[
            ResearchTask(
                task_id="t_ana",
                perspective_stance=EpistemicStance.ANALYTICAL,
                objective="Compare ACID MVCC",
                target_questions=["How do PostgreSQL and MySQL implement MVCC?"],
            ),
        ],
        metadata={"domain_detected_dimensions": ["ACID Compliance & MVCC"]},
    )
    knowledge = SynthesizedKnowledge(
        research_objective=plan.topic,
        claims=[c_pg, c_my],
        overall_confidence=0.48,
    )

    report = NativeReportBuilder(is_offline=True).build_report(
        knowledge=knowledge,
        passages=[p_pg, p_my],
        plan=plan,
    )

    comp_sec = next((s for s in report.sections if s.section_type == "comparative_synthesis"), None)
    assert comp_sec is not None
    comp_text = "\n".join(p.text for p in comp_sec.paragraphs)
    assert "PostgreSQL 19.0" in comp_text and "MySQL 8.4" in comp_text
    assert "partially_supported" in comp_text
    # Distinct canonical citations are both registered and neither claim was promoted to SUPPORTED
    assert len(report.citations) == 2
    assert all(c.validation_status == ClaimValidationStatus.PARTIALLY_SUPPORTED for c in knowledge.claims)


def test_main_findings_prefers_strong_relevance_passages() -> None:
    """Main findings prioritizes measured relevance >= 0.45 over weak < 0.45 passages while disclosing unique weak topics."""
    doc_id = uuid.uuid4()
    strong_eids = []
    weak_same_eid = "ev_weak_same"
    weak_unique_eid = "ev_weak_unique"

    passages = []
    claims = []
    for i in range(4):
        eid = f"ev_str_{i}"
        strong_eids.append(eid)
        passages.append(
            _doc_passage(
                eid,
                f"PostgreSQL B-tree indexing uses page-level locking for concurrency control metric {i}.",
                "PostgreSQL 19.0 Manual",
                doc_id,
                EpistemicStance.ANALYTICAL,
                score=0.80,
                query="Indexing Architecture",
            )
        )
        claims.append(
            AtomicClaim(
                claim_id=f"c_str_{i}",
                claim_text=f"PostgreSQL B-tree indexing supports concurrent page splits and scan metric {i}.",
                claim_type=ClaimType.DESCRIPTIVE,
                topic="Indexing Architecture",
                perspective_stance=EpistemicStance.ANALYTICAL,
                evidence_ids=[eid],
                supporting_evidence_ids=[eid],
                validation_status=ClaimValidationStatus.PARTIALLY_SUPPORTED,
            )
        )

    # Weak (<0.45) claim on SAME topic "Indexing Architecture" should be filtered in favor of strong >=0.45 claims
    passages.append(
        _doc_passage(
            weak_same_eid,
            "MySQL indexing glossary mentions incidental key lookups.",
            "MySQL 8.4 Manual",
            doc_id,
            EpistemicStance.ANALYTICAL,
            score=0.31,
            query="Indexing Architecture",
        )
    )
    claims.append(
        AtomicClaim(
            claim_id="c_weak_same",
            claim_text="MySQL indexing glossary mentions incidental key lookups under weak relevance.",
            claim_type=ClaimType.DESCRIPTIVE,
            topic="Indexing Architecture",
            perspective_stance=EpistemicStance.ANALYTICAL,
            evidence_ids=[weak_same_eid],
            supporting_evidence_ids=[weak_same_eid],
            validation_status=ClaimValidationStatus.PARTIALLY_SUPPORTED,
        )
    )

    # Weak (<0.45) claim on UNIQUE uncovered topic should still be disclosed after strong findings
    passages.append(
        _doc_passage(
            weak_unique_eid,
            "Audit logging enforces tamper-evident tracking for tenant privilege updates.",
            "PostgreSQL 19.0 Manual",
            doc_id,
            EpistemicStance.SKEPTICAL,
            score=0.38,
            query="Security Compliance",
        )
    )
    claims.append(
        AtomicClaim(
            claim_id="c_weak_unique",
            claim_text="Audit logging enforces tamper-evident tracking for tenant privilege updates.",
            claim_type=ClaimType.DESCRIPTIVE,
            topic="Security Compliance",
            perspective_stance=EpistemicStance.SKEPTICAL,
            evidence_ids=[weak_unique_eid],
            supporting_evidence_ids=[weak_unique_eid],
            validation_status=ClaimValidationStatus.PARTIALLY_SUPPORTED,
        )
    )

    knowledge = SynthesizedKnowledge(
        research_objective="Evaluate database indexing and security",
        claims=claims,
        overall_confidence=0.45,
    )

    report = NativeReportBuilder(is_offline=True).build_report(knowledge=knowledge, passages=passages)
    main_sec = next(s for s in report.sections if s.section_type == "main_findings")
    assert "c_str_0" in main_sec.claim_ids
    assert "c_weak_same" not in main_sec.claim_ids
    assert "c_weak_unique" in main_sec.claim_ids
    # Strong finding appears before weak unique disclosure
    assert main_sec.claim_ids.index("c_str_0") < main_sec.claim_ids.index("c_weak_unique")


def test_zero_claim_planned_stance_transparently_disclosed() -> None:
    """When a planned perspective yields zero distinct claims, report renders transparent limitation instead of dropping stance."""
    p_ana = _doc_passage(
        "ev_ana_only",
        "PostgreSQL MVCC keeps multiple row versions to isolate concurrent queries.",
        "PostgreSQL 19.0 Manual",
        uuid.uuid4(),
        EpistemicStance.ANALYTICAL,
        score=0.75,
        query="MVCC",
    )
    c_ana = AtomicClaim(
        claim_id="c_ana_only",
        claim_text="PostgreSQL MVCC keeps multiple row versions to isolate concurrent queries.",
        claim_type=ClaimType.DESCRIPTIVE,
        topic="MVCC",
        perspective_stance=EpistemicStance.ANALYTICAL,
        evidence_ids=[p_ana.evidence_id],
        supporting_evidence_ids=[p_ana.evidence_id],
        validation_status=ClaimValidationStatus.PARTIALLY_SUPPORTED,
    )
    plan = ResearchPlan(
        topic="Analyze PostgreSQL MVCC",
        normalized_goal="Analyze PostgreSQL MVCC",
        domain=ResearchDomain.TECHNOLOGY,
        tasks=[
            ResearchTask(
                task_id="t_ana",
                perspective_stance=EpistemicStance.ANALYTICAL,
                objective="Analyze MVCC",
                target_questions=["How does MVCC work?"],
            ),
            ResearchTask(
                task_id="t_skept",
                perspective_stance=EpistemicStance.SKEPTICAL,
                objective="Analyze risks of MVCC",
                target_questions=["What overhead risks exist?"],
            ),
        ],
    )
    knowledge = SynthesizedKnowledge(
        research_objective=plan.topic,
        claims=[c_ana],
        overall_confidence=0.45,
    )

    report = NativeReportBuilder(is_offline=True).build_report(
        knowledge=knowledge,
        passages=[p_ana],
        plan=plan,
    )
    persp_secs = [s for s in report.sections if s.section_type == "perspective_analysis"]
    assert {s.perspective_stance for s in persp_secs} == {EpistemicStance.ANALYTICAL, EpistemicStance.SKEPTICAL}
    skept_sec = next(s for s in persp_secs if s.perspective_stance == EpistemicStance.SKEPTICAL)
    assert skept_sec.paragraphs[0].paragraph_type == "limitation"
    assert skept_sec.claim_ids == []

