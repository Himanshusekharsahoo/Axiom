"""Unit tests for honest empty-evidence reporting and diagnostics (Fix C)."""

from __future__ import annotations

import asyncio
import json
import uuid

import pytest

from app.db.models.research import ResearchJob
from app.engine.native.evidence.models import (
    EvaluatedEvidenceCollection,
    EvidencePassage,
    EvidenceSource,
    SourceType,
)
from app.engine.native.orchestrator.models import (
    NativeResearchRequest,
    ResearchExecutionContext,
)
from app.engine.native.orchestrator.orchestrator import NativeResearchOrchestrator
from app.engine.native.perspective_discovery.models import (
    DomainProfile,
    EpistemicStance,
    PerspectiveItem,
    PerspectiveProvenanceItem,
    PerspectiveSet,
    ResearchDomain,
)
from app.engine.native.planning.models import (
    ResearchPlan,
    ResearchTask,
    RetrievalBudget,
    RetrievalTarget,
)
from app.engine.native.reporting.report_builder import NativeReportBuilder
from app.engine.native.synthesis.models import (
    AtomicClaim,
    ClaimValidationStatus,
    SynthesizedKnowledge,
)
from app.modules.research.router import _serialize_job_response
from app.worker.tasks import _normalize_native_result


def _make_sample_perspectives(topic: str) -> PerspectiveSet:
    prov = PerspectiveProvenanceItem(source="test", generator_id="test_suite")
    return PerspectiveSet(
        topic=topic,
        domain_profile=DomainProfile(
            domain=ResearchDomain.TECHNOLOGY,
            confidence=0.9,
            description="Software Architecture",
            key_themes=["postgres", "mysql"],
            suggested_perspectives=["Database Architect"],
        ),
        perspectives=[
            PerspectiveItem(
                role_name="Database Architect",
                role_description="Evaluates transactions and concurrency.",
                epistemic_stance=EpistemicStance.EMPIRICAL,
                core_investigative_questions=["How are transactions isolated?"],
                suggested_search_keywords=["MVCC", "InnoDB"],
                provenance=prov,
                confidence_score=0.9,
            )
        ],
    )


def _make_sample_plan(topic: str) -> ResearchPlan:
    return ResearchPlan(
        plan_id=uuid.uuid4(),
        topic=topic,
        normalized_goal=topic,
        domain=ResearchDomain.TECHNOLOGY,
        budget=RetrievalBudget(max_queries=5, max_local_passages=5, max_web_results=0),
        tasks=[
            ResearchTask(
                task_id="task_01",
                title="Database Concurrency Analysis",
                objective="Compare transaction isolation models.",
                perspective_stance=EpistemicStance.EMPIRICAL,
                retrieval_target=RetrievalTarget.HYBRID,
                target_questions=["How do PostgreSQL and MySQL isolate transactions?"],
            )
        ],
    )


def test_zero_evidence_report_has_honest_warnings_and_no_fabricated_findings():
    empty_knowledge = SynthesizedKnowledge(
        research_objective="Compare PostgreSQL and MySQL",
        sections=[],
        claims=[],
        claim_validations={},
        evidence_links=[],
    )
    builder = NativeReportBuilder(is_offline=True)
    report = builder.build_report(
        knowledge=empty_knowledge,
        passages=[],
        evidence_diagnostics={
            "project_document_count": 0,
            "project_indexed_document_count": 0,
            "mock_mode_enabled": True,
            "is_offline": True,
        },
    )

    assert "Insufficient Evidence" in report.title
    assert "Research Report" in report.title
    assert "Research execution completed, but insufficient evidence was available to produce substantiated findings." in report.executive_summary
    assert report.sections == []
    assert report.citations == []
    assert report.metadata.overall_confidence == 0.0
    assert any("empty" in w.lower() or "insufficient evidence" in w.lower() for w in report.metadata.warnings)

    diag = report.metadata.audit_metadata.get("evidence_diagnostics")
    assert diag is not None
    assert diag["is_zero_evidence"] is True
    assert diag["evidence_status"] == "insufficient_evidence"
    assert diag["passages_count"] == 0
    assert diag["project_indexed_document_count"] == 0
    assert diag["mock_mode_enabled"] is True
    assert any("selected target project" in r.lower() for r in diag["reasons"])
    assert any("mock mode" in r.lower() for r in diag["reasons"])


def test_nonzero_evidence_report_not_classified_as_zero_evidence():
    source = EvidenceSource(
        source_type=SourceType.LOCAL_DOCUMENT,
        document_id=uuid.uuid4(),
        chunk_id=uuid.uuid4(),
        title="PostgreSQL MVCC Guide",
        domain="local_vault",
    )
    passage = EvidencePassage(
        evidence_id="ev_pg_1",
        text="PostgreSQL implements Multiversion Concurrency Control so readers never block writers.",
        source=source,
        retrieval_score=0.91,
        retrieval_method="vector_cosine",
        perspective_stance=EpistemicStance.EMPIRICAL,
        query="PostgreSQL concurrency control",
    )
    claim = AtomicClaim(
        claim_id="claim_1",
        claim_text="PostgreSQL uses MVCC so readers do not block writers.",
        topic="Concurrency",
        evidence_ids=[passage.evidence_id],
        supporting_evidence_ids=[passage.evidence_id],
        validation_status=ClaimValidationStatus.SUPPORTED,
    )
    knowledge = SynthesizedKnowledge(
        research_objective="PostgreSQL Concurrency",
        claims=[claim],
        limitations=["Coverage incomplete on replication lag metrics."],
    )

    builder = NativeReportBuilder(is_offline=True)
    report = builder.build_report(knowledge=knowledge, passages=[passage])

    diag = report.metadata.audit_metadata.get("evidence_diagnostics")
    assert diag is not None
    assert diag["is_zero_evidence"] is False
    assert diag["evidence_status"] == "sufficient"
    assert diag["passages_count"] == 1
    assert "Insufficient Evidence" not in report.title
    assert len(report.citations) == 1
    assert len(report.sections) >= 1


@pytest.mark.asyncio
async def test_orchestrator_and_worker_normalization_preserve_completed_status_and_diagnostics(monkeypatch):
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()
    proj_id = uuid.uuid4()
    orchestrator = NativeResearchOrchestrator()

    monkeypatch.setattr(
        orchestrator.perspective_engine,
        "discover_async",
        lambda topic, **k: asyncio.sleep(0.01, _make_sample_perspectives(topic)),
    )
    monkeypatch.setattr(
        orchestrator.planner,
        "plan_async",
        lambda topic, **k: asyncio.sleep(0.01, _make_sample_plan(topic)),
    )
    monkeypatch.setattr(
        orchestrator.retriever,
        "retrieve_for_plan_async",
        lambda **k: asyncio.sleep(
            0.01,
            EvaluatedEvidenceCollection(objective="Empty Project Test", passages=[], warnings=[]),
        ),
    )

    req = NativeResearchRequest(
        topic="Empty Project Test",
        workspace_id=ws_id,
        project_id=proj_id,
        job_id=job_id,
        is_offline=True,
    )
    ctx = ResearchExecutionContext(workspace_id=ws_id, project_id=proj_id, job_id=job_id)

    res = await orchestrator.execute_async(req, ctx)
    assert res.status == "completed"
    assert res.report is not None

    article_text, outline, references, report_json, draft_article = _normalize_native_result(res)
    assert "Research execution completed, but insufficient evidence was available to produce substantiated findings." in article_text
    assert references == []
    assert outline["evidence_diagnostics"]["is_zero_evidence"] is True
    assert outline["evidence_diagnostics"]["evidence_status"] == "insufficient_evidence"

    parsed_report_json = json.loads(report_json.decode("utf-8"))
    assert parsed_report_json["evidence_diagnostics"]["is_zero_evidence"] is True

    # Verify API serializer compatibility both with diagnostics and legacy jobs without it
    job_with_diag = ResearchJob(
        id=job_id,
        project_id=proj_id,
        workspace_id=ws_id,
        idempotency_key="idem-1",
        topic="Empty Project Test",
        engine_type="native",
        status="completed",
        polished_article=article_text,
        draft_article=draft_article,
        outline=outline,
        attempt_count=1,
    )
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    job_with_diag.created_at = now
    job_with_diag.updated_at = now

    serialized = _serialize_job_response(job_with_diag)
    assert serialized.status == "completed"
    assert serialized.evidence_status == "insufficient_evidence"
    assert serialized.evidence_diagnostics is not None
    assert serialized.evidence_diagnostics["is_zero_evidence"] is True
