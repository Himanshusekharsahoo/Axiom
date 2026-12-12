"""Problem 2 regression tests: Security & Tenant-Isolation comparative evidence matching.

Covers Tests A through G:
- Test A: False transaction-isolation ("isolation") match rejection
- Test B: Valid Row-Level Security (RLS) policy evidence selection
- Test C: Valid RBAC and GRANT/REVOKE privilege evidence selection
- Test D: Valid tenant-boundary (schema/database/cross-tenant) evidence selection
- Test E: Mixed transaction isolation, RLS, RBAC, and concurrency evidence routing
- Test F: Missing & insufficient security evidence disclosure without fabrication
- Test G: No regression to ACID guarantees or concurrency/locking criteria
"""

from typing import Dict, List, Optional
import uuid

from app.engine.native.coverage.assessor import NativeCoverageAssessor
from app.engine.native.coverage.models import CoverageStatus
from app.engine.native.criterion_semantics import (
    has_security_tenant_concept,
    has_transaction_isolation_concept,
    is_security_tenant_criterion,
    is_transaction_acid_criterion,
)
from app.engine.native.evidence.models import (
    EvidencePassage,
    EvidenceSource,
    SourceType,
)
from app.engine.native.perspective_discovery.models import (
    EpistemicStance,
    ResearchDomain,
)
from app.engine.native.planning.models import (
    ResearchPlan,
    ResearchTask,
    RetrievalTarget,
)
from app.engine.native.reporting.citation_renderer import NativeCitationRenderer
from app.engine.native.reporting.report_builder import NativeReportBuilder
from app.engine.native.reporting.section_generator import NativeSectionGenerator
from app.engine.native.synthesis.models import (
    AtomicClaim,
    ClaimType,
    ClaimValidationStatus,
    KnowledgeSection,
    SynthesizedKnowledge,
)

SECURITY_CRITERION = "Security, Access Control & Tenant Isolation"
ACID_CRITERION = "Transactions, ACID Guarantees & Isolation Levels"
CONCURRENCY_CRITERION = "Concurrency Control, Locking & Deadlocks"


def _doc_passage(
    ev_id: str,
    text: str,
    title: str,
    doc_id: uuid.UUID,
    *,
    filename: str = "manual.pdf",
    page_number: int = 100,
    stance: EpistemicStance = EpistemicStance.ANALYTICAL,
    score: float = 0.85,
) -> EvidencePassage:
    return EvidencePassage(
        evidence_id=ev_id,
        text=text,
        source=EvidenceSource(
            source_id=f"src_{ev_id}",
            source_type=SourceType.LOCAL_DOCUMENT,
            title=title,
            domain="local_vault",
            provenance_metadata={
                "source_type": "local_document",
                "document_id": str(doc_id),
                "chunk_id": str(uuid.uuid4()),
                "original_filename": filename,
                "page_number": page_number,
            },
        ),
        retrieval_score=score,
        retrieval_method="lexical_bm25",
        perspective_stance=stance,
        query="Compare PostgreSQL and MySQL for multi-tenant SaaS",
    )


def _claim(
    cid: str,
    text: str,
    ev_id: str,
    *,
    status: ClaimValidationStatus = ClaimValidationStatus.PARTIALLY_SUPPORTED,
    stance: EpistemicStance = EpistemicStance.ANALYTICAL,
) -> AtomicClaim:
    supporting = (
        [ev_id]
        if status
        in (
            ClaimValidationStatus.SUPPORTED,
            ClaimValidationStatus.PARTIALLY_SUPPORTED,
            ClaimValidationStatus.CONTESTED,
        )
        else []
    )
    return AtomicClaim(
        claim_id=cid,
        claim_text=text,
        claim_type=ClaimType.DESCRIPTIVE,
        topic="Compare PostgreSQL and MySQL for a multi-tenant SaaS application",
        perspective_stance=stance,
        evidence_ids=[ev_id],
        supporting_evidence_ids=supporting,
        confidence=0.75,
        validation_status=status,
    )


def _plan(dimensions: List[str]) -> ResearchPlan:
    return ResearchPlan(
        topic=(
            "Compare PostgreSQL and MySQL for a multi-tenant SaaS application across "
            "ACID guarantees, concurrency and locking, security and tenant isolation."
        ),
        normalized_goal="Compare PostgreSQL and MySQL for multi-tenant SaaS",
        domain=ResearchDomain.TECHNOLOGY,
        tasks=[
            ResearchTask(
                task_id="t_analytical",
                perspective_stance=EpistemicStance.ANALYTICAL,
                objective="Analyze database guarantees",
                target_questions=["How do PostgreSQL and MySQL differ across criteria?"],
                retrieval_target=RetrievalTarget.HYBRID,
            ),
        ],
        metadata={"domain_detected_dimensions": dimensions},
    )


def _security_para(section_text_list):
    return next(p for p in section_text_list if f"**{SECURITY_CRITERION}**" in p.text)


# ---------------------------------------------------------------------------
# Semantic Helper Unit Checks
# ---------------------------------------------------------------------------


def test_criterion_classification_separates_tenant_isolation_from_transaction_isolation() -> None:
    assert is_security_tenant_criterion(SECURITY_CRITERION) is True
    assert is_transaction_acid_criterion(SECURITY_CRITERION) is False
    assert is_transaction_acid_criterion(ACID_CRITERION) is True
    assert is_security_tenant_criterion(ACID_CRITERION) is False

    assert has_security_tenant_concept("PostgreSQL Row-Level Security (RLS) policies restrict tenant rows.")
    assert has_security_tenant_concept("MySQL GRANT and REVOKE enforce least-privilege access control.")
    assert has_security_tenant_concept("Schema-level isolation separates tenant data per customer.")
    assert has_security_tenant_concept("Database-level tenant isolation enforces cross-tenant access restrictions.")

    assert not has_security_tenant_concept(
        "In PostgreSQL, REPEATABLE READ and SERIALIZABLE transaction isolation levels use MVCC snapshots."
    )
    assert not has_security_tenant_concept(
        "Consistent read processes SELECT statements under READ COMMITTED isolation levels."
    )
    assert not has_security_tenant_concept(
        "Sequential index access paths avoid lock contention on replication standby roles."
    )
    assert not has_security_tenant_concept(
        "Row lock wait policies apply when replication roles transfer WAL blocks."
    )
    assert has_transaction_isolation_concept(
        "InnoDB supports SERIALIZABLE, REPEATABLE READ, READ COMMITTED, and READ UNCOMMITTED."
    )


# ---------------------------------------------------------------------------
# Test A — False isolation match rejection
# ---------------------------------------------------------------------------


def test_a_rejects_transaction_isolation_false_match_for_security_criterion() -> None:
    pg_doc = uuid.uuid4()
    my_doc = uuid.uuid4()
    p_pg_iso = _doc_passage(
        "ev_pg_iso",
        "In PostgreSQL, you can request any of the four standard transaction isolation levels, "
        "including REPEATABLE READ and SERIALIZABLE isolation.",
        "PostgreSQL 19 Manual",
        pg_doc,
        filename="postgresql-19-A4.pdf",
    )
    p_my_iso = _doc_passage(
        "ev_my_iso",
        "Consistent read is the default mode in which InnoDB processes SELECT statements in "
        "READ COMMITTED and REPEATABLE READ isolation levels.",
        "MySQL 8.4 Manual",
        my_doc,
        filename="refman-8.4.pdf",
    )
    claims = [
        _claim("c_pg_12", p_pg_iso.text, p_pg_iso.evidence_id),
        _claim("c_my_5", p_my_iso.text, p_my_iso.evidence_id),
    ]
    passages: Dict[str, EvidencePassage] = {
        p_pg_iso.evidence_id: p_pg_iso,
        p_my_iso.evidence_id: p_my_iso,
    }
    plan = _plan([SECURITY_CRITERION])
    knowledge = SynthesizedKnowledge(research_objective=plan.topic, claims=claims, overall_confidence=0.6)

    gen = NativeSectionGenerator(citation_renderer=NativeCitationRenderer())
    direct_toks, concepts = gen._criterion_concept_patterns(SECURITY_CRITERION)
    assert "isolation" not in direct_toks
    assert "repeatable read" not in concepts
    assert "serializable" not in concepts
    assert gen._score_claim_for_criterion(claims[0], direct_toks, concepts, dim_name=SECURITY_CRITERION) == 0
    assert gen._score_claim_for_criterion(claims[1], direct_toks, concepts, dim_name=SECURITY_CRITERION) == 0

    sec = gen._generate_comparative_synthesis_section(knowledge, passages, plan)
    assert sec is not None
    sec_para = _security_para(sec.paragraphs)
    assert sec_para.claim_ids == []
    assert sec_para.evidence_ids == []
    assert sec_para.paragraph_type == "limitation"
    assert "acceptable under the sql standard" not in sec_para.text.lower()
    assert "consistent read is the default mode" not in sec_para.text.lower()

    assessor = NativeCoverageAssessor(is_offline=True)
    cov = assessor.assess(knowledge=knowledge, plan=plan, passages=list(passages.values()))
    sec_dim = next(d for d in cov.dimensions if d.name == SECURITY_CRITERION)
    assert sec_dim.total_evidence_count == 0
    assert sec_dim.status == CoverageStatus.UNASSESSED


# ---------------------------------------------------------------------------
# Test B — Valid RLS evidence selection
# ---------------------------------------------------------------------------


def test_b_selects_valid_row_level_security_evidence() -> None:
    pg_doc = uuid.uuid4()
    my_doc = uuid.uuid4()
    p_pg_rls = _doc_passage(
        "ev_pg_rls",
        "PostgreSQL supports Row-Level Security (RLS) via CREATE POLICY and ENABLE ROW LEVEL SECURITY "
        "to restrict row visibility per application tenant.",
        "PostgreSQL 19 Manual",
        pg_doc,
        filename="postgresql-19-A4.pdf",
        page_number=412,
    )
    p_my_view = _doc_passage(
        "ev_my_priv",
        "MySQL privilege tables and GRANT permissions govern schema and table access control for database users.",
        "MySQL 8.4 Manual",
        my_doc,
        filename="refman-8.4.pdf",
        page_number=890,
    )
    claims = [
        _claim("c_pg_rls", p_pg_rls.text, p_pg_rls.evidence_id, status=ClaimValidationStatus.SUPPORTED),
        _claim("c_my_priv", p_my_view.text, p_my_view.evidence_id),
    ]
    plan = _plan([SECURITY_CRITERION])
    knowledge = SynthesizedKnowledge(research_objective=plan.topic, claims=claims, overall_confidence=0.75)

    report = NativeReportBuilder(is_offline=True).build_report(
        knowledge=knowledge,
        passages=[p_pg_rls, p_my_view],
        plan=plan,
    )
    comp = next(s for s in report.sections if s.section_type == "comparative_synthesis")
    sec_para = _security_para(comp.paragraphs)
    assert "row-level security" in sec_para.text.lower()
    assert "c_pg_rls" in sec_para.claim_ids
    assert set(sec_para.evidence_ids) == {"ev_pg_rls", "ev_my_priv"}
    assert len(report.citations) == 2


# ---------------------------------------------------------------------------
# Test C — Valid RBAC and privilege evidence
# ---------------------------------------------------------------------------


def test_c_selects_valid_rbac_and_privilege_evidence_and_rejects_generic_role_noise() -> None:
    pg_doc = uuid.uuid4()
    my_doc = uuid.uuid4()
    p_pg_rbac = _doc_passage(
        "ev_pg_rbac",
        "PostgreSQL database roles use GRANT and REVOKE privileges to enforce Role-Based Access Control (RBAC) "
        "and least-privilege authorization.",
        "PostgreSQL 19 Manual",
        pg_doc,
    )
    p_my_rbac = _doc_passage(
        "ev_my_rbac",
        "MySQL manages database roles, user permissions, and GRANT/REVOKE privilege checks for client authentication.",
        "MySQL 8.4 Manual",
        my_doc,
    )
    p_pg_noise = _doc_passage(
        "ev_pg_noise",
        "A standby server plays an operational role in streaming replication and sequential index access.",
        "PostgreSQL 19 Manual",
        pg_doc,
    )
    claims = [
        _claim("c_pg_noise", p_pg_noise.text, p_pg_noise.evidence_id),
        _claim("c_pg_rbac", p_pg_rbac.text, p_pg_rbac.evidence_id),
        _claim("c_my_rbac", p_my_rbac.text, p_my_rbac.evidence_id),
    ]
    passages = {p.evidence_id: p for p in (p_pg_rbac, p_my_rbac, p_pg_noise)}
    plan = _plan([SECURITY_CRITERION])
    knowledge = SynthesizedKnowledge(research_objective=plan.topic, claims=claims, overall_confidence=0.72)

    gen = NativeSectionGenerator(citation_renderer=NativeCitationRenderer())
    sec = gen._generate_comparative_synthesis_section(knowledge, passages, plan)
    assert sec is not None
    sec_para = _security_para(sec.paragraphs)
    assert "c_pg_rbac" in sec_para.claim_ids
    assert "c_my_rbac" in sec_para.claim_ids
    assert "c_pg_noise" not in sec_para.claim_ids


# ---------------------------------------------------------------------------
# Test D — Tenant-boundary evidence (plus explicit tx-isolation + tenant bridge)
# ---------------------------------------------------------------------------


def test_d_selects_tenant_boundary_and_explicit_security_linked_evidence() -> None:
    pg_doc = uuid.uuid4()
    my_doc = uuid.uuid4()
    p_pg_tenant = _doc_passage(
        "ev_pg_tenant",
        "PostgreSQL schema-level isolation combined with RLS security policies enforces application-enforced "
        "tenant boundaries to prevent cross-tenant data access.",
        "PostgreSQL 19 Manual",
        pg_doc,
    )
    p_my_tenant = _doc_passage(
        "ev_my_tenant",
        "MySQL database-level tenant isolation assigns tenant-specific access restrictions per customer schema; "
        "transaction isolation alone does not prevent cross-tenant access without privilege boundaries.",
        "MySQL 8.4 Manual",
        my_doc,
    )
    claims = [
        _claim("c_pg_tenant", p_pg_tenant.text, p_pg_tenant.evidence_id),
        _claim("c_my_tenant", p_my_tenant.text, p_my_tenant.evidence_id),
    ]
    passages = {p_pg_tenant.evidence_id: p_pg_tenant, p_my_tenant.evidence_id: p_my_tenant}
    plan = _plan([SECURITY_CRITERION])
    knowledge = SynthesizedKnowledge(research_objective=plan.topic, claims=claims, overall_confidence=0.75)

    gen = NativeSectionGenerator(citation_renderer=NativeCitationRenderer())
    sec = gen._generate_comparative_synthesis_section(knowledge, passages, plan)
    assert sec is not None
    sec_para = _security_para(sec.paragraphs)
    assert set(sec_para.claim_ids) == {"c_pg_tenant", "c_my_tenant"}
    assert "cross-tenant" in sec_para.text.lower() or "tenant" in sec_para.text.lower()


# ---------------------------------------------------------------------------
# Test E & Test G — Mixed evidence & no regression to ACID / Concurrency criteria
# ---------------------------------------------------------------------------


def test_e_and_g_mixed_evidence_routes_security_vs_acid_and_concurrency_without_cross_leak() -> None:
    pg_doc = uuid.uuid4()
    my_doc = uuid.uuid4()
    passages_list = [
        _doc_passage(
            "ev_pg_acid",
            "PostgreSQL implements MVCC snapshots and REPEATABLE READ and SERIALIZABLE transaction isolation levels.",
            "PostgreSQL 19 Manual",
            pg_doc,
        ),
        _doc_passage(
            "ev_my_acid",
            "MySQL InnoDB supports ACID transactions with READ COMMITTED, REPEATABLE READ, and SERIALIZABLE isolation levels.",
            "MySQL 8.4 Manual",
            my_doc,
        ),
        _doc_passage(
            "ev_pg_lock",
            "PostgreSQL acquires predicate locks and row-level locking while automatically detecting deadlocks.",
            "PostgreSQL 19 Manual",
            pg_doc,
        ),
        _doc_passage(
            "ev_my_lock",
            "MySQL InnoDB performs row-level locking and deadlock detection during concurrent write transactions.",
            "MySQL 8.4 Manual",
            my_doc,
        ),
        _doc_passage(
            "ev_pg_rls",
            "PostgreSQL Row-Level Security (RLS) policies and RBAC database roles enforce tenant isolation.",
            "PostgreSQL 19 Manual",
            pg_doc,
        ),
        _doc_passage(
            "ev_my_rbac",
            "MySQL uses GRANT and REVOKE privileges and user roles to enforce least-privilege access control.",
            "MySQL 8.4 Manual",
            my_doc,
        ),
    ]
    claims = [
        _claim("c_pg_acid", passages_list[0].text, "ev_pg_acid"),
        _claim("c_my_acid", passages_list[1].text, "ev_my_acid"),
        _claim("c_pg_lock", passages_list[2].text, "ev_pg_lock"),
        _claim("c_my_lock", passages_list[3].text, "ev_my_lock"),
        _claim("c_pg_rls", passages_list[4].text, "ev_pg_rls", status=ClaimValidationStatus.SUPPORTED),
        _claim("c_my_rbac", passages_list[5].text, "ev_my_rbac"),
    ]
    plan = _plan([ACID_CRITERION, CONCURRENCY_CRITERION, SECURITY_CRITERION])
    knowledge = SynthesizedKnowledge(research_objective=plan.topic, claims=claims, overall_confidence=0.75)

    report = NativeReportBuilder(is_offline=True).build_report(
        knowledge=knowledge,
        passages=passages_list,
        plan=plan,
    )
    comp = next(s for s in report.sections if s.section_type == "comparative_synthesis")
    by_dim = {p.text.split(":", 1)[0]: p for p in comp.paragraphs}

    acid_p = by_dim[f"**{ACID_CRITERION}**"]
    conc_p = by_dim[f"**{CONCURRENCY_CRITERION}**"]
    sec_p = by_dim[f"**{SECURITY_CRITERION}**"]

    assert set(acid_p.claim_ids) == {"c_pg_acid", "c_my_acid"}
    assert set(conc_p.claim_ids) == {"c_pg_lock", "c_my_lock"}
    assert set(sec_p.claim_ids) == {"c_pg_rls", "c_my_rbac"}

    # Ensure coverage assessment also separates dimensions cleanly
    assessor = NativeCoverageAssessor(is_offline=True)
    cov = assessor.assess(knowledge=knowledge, plan=plan, passages=passages_list)
    dim_map = {d.name: d for d in cov.dimensions}
    sec_eids = {m.evidence_id for m in dim_map[SECURITY_CRITERION].evidence_mappings}
    acid_eids = {m.evidence_id for m in dim_map[ACID_CRITERION].evidence_mappings}
    assert "ev_pg_rls" in sec_eids or "ev_my_rbac" in sec_eids
    assert "ev_pg_acid" not in sec_eids and "ev_my_acid" not in sec_eids
    assert "ev_pg_acid" in acid_eids and "ev_my_acid" in acid_eids


# ---------------------------------------------------------------------------
# Test F — Missing & insufficient security evidence disclosure
# ---------------------------------------------------------------------------


def test_f_discloses_missing_and_insufficient_security_evidence_honestly() -> None:
    pg_doc = uuid.uuid4()
    my_doc = uuid.uuid4()
    p_pg_acid = _doc_passage(
        "ev_pg_acid",
        "PostgreSQL supports READ COMMITTED, REPEATABLE READ, and SERIALIZABLE isolation levels via MVCC.",
        "PostgreSQL 19 Manual",
        pg_doc,
    )
    p_my_acid = _doc_passage(
        "ev_my_acid",
        "MySQL InnoDB defaults to REPEATABLE READ isolation level with consistent nonlocking reads.",
        "MySQL 8.4 Manual",
        my_doc,
    )

    # Case 1: Only transaction isolation exists -> missing_evidence disclosure + explicit boundary note
    claims_only_tx = [
        _claim("c_pg_acid", p_pg_acid.text, p_pg_acid.evidence_id),
        _claim("c_my_acid", p_my_acid.text, p_my_acid.evidence_id),
    ]
    plan = _plan([ACID_CRITERION, SECURITY_CRITERION])
    k_missing = SynthesizedKnowledge(research_objective=plan.topic, claims=claims_only_tx, overall_confidence=0.6)
    report_missing = NativeReportBuilder(is_offline=True).build_report(
        knowledge=k_missing,
        passages=[p_pg_acid, p_my_acid],
        plan=plan,
    )
    comp = next(s for s in report_missing.sections if s.section_type == "comparative_synthesis")
    sec_para = _security_para(comp.paragraphs)
    low = sec_para.text.lower()
    assert sec_para.paragraph_type == "limitation"
    assert sec_para.claim_ids == []
    assert sec_para.evidence_ids == []
    assert "missing_evidence" in low
    assert "not documented in available evidence" in low
    assert "does not mean the feature does not exist" in low
    assert "do not by themselves establish" in low
    assert "mvcc" in low  # explicit boundary clarification against transaction isolation
    assert "(unsupported)" not in low

    # Case 2: Insufficient-evidence claim for PostgreSQL security vs missing evidence for MySQL
    p_pg_insuff = _doc_passage(
        "ev_pg_insuff",
        "PostgreSQL authentication and authorization settings are configured at deployment time.",
        "PostgreSQL 19 Manual",
        pg_doc,
    )
    claims_insuff = claims_only_tx + [
        _claim(
            "c_pg_insuff",
            p_pg_insuff.text,
            p_pg_insuff.evidence_id,
            status=ClaimValidationStatus.INSUFFICIENT_EVIDENCE,
        )
    ]
    k_insuff = SynthesizedKnowledge(research_objective=plan.topic, claims=claims_insuff, overall_confidence=0.5)
    report_insuff = NativeReportBuilder(is_offline=True).build_report(
        knowledge=k_insuff,
        passages=[p_pg_acid, p_my_acid, p_pg_insuff],
        plan=plan,
    )
    comp_insuff = next(s for s in report_insuff.sections if s.section_type == "comparative_synthesis")
    sec_para_insuff = _security_para(comp_insuff.paragraphs)
    low_insuff = sec_para_insuff.text.lower()
    assert "postgresql (insufficient_evidence)" in low_insuff
    assert "mysql (missing_evidence)" in low_insuff
    assert "postgresql (unsupported)" not in low_insuff
    assert "mysql (unsupported)" not in low_insuff
