"""Focused unit coverage for Native worker construction, normalization and cancellation."""

import asyncio
import json
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from app.engine.native.evidence.models import (
    EvaluatedEvidenceCollection,
    EvidencePassage,
    EvidenceSource,
    SourceType,
)
from app.engine.native.orchestrator import NativeResearchResult
from app.engine.native.reporting.models import (
    ReportCitation,
    ReportMetadata,
    ReportSection,
    ResearchReport,
)
from app.worker import tasks
from app.db.session import get_bound_worker_execution_capability, set_workspace_context


def _report() -> ResearchReport:
    return ResearchReport(
        title="Native test report",
        abstract="Synthetic test abstract.",
        executive_summary="Synthetic summary.",
        methodology="Synthetic unit test.",
        sections=[ReportSection(title="Findings")],
        citations=[
            ReportCitation(
                citation_number=1,
                marker="[1]",
                evidence_id="ev_local_1",
                title="Local source",
                source_type="local_document",
            ),
            ReportCitation(
                citation_number=2,
                marker="[2]",
                evidence_id="ev_web_1",
                title="Web source",
                url="https://example.org/source",
                source_type="web",
                snippet="A real URL citation.",
            ),
            ReportCitation(
                citation_number=3,
                marker="[3]",
                evidence_id="ev_bad_1",
                title="Synthetic URI",
                url="local://document/1",
                source_type="web",
            ),
        ],
        metadata=ReportMetadata(topic="Unit test", research_objective="Validate worker contracts"),
    )


def test_notification_delivery_uses_notification_database_context(monkeypatch):
    workspace_id, delivery_id, event_id, task_id = (uuid.uuid4() for _ in range(4))
    claims = SimpleNamespace(
        purpose="notification_delivery",
        delivery_id=delivery_id,
        workspace_id=workspace_id,
        task_id=task_id,
        origin="notification_delivery",
        activity_event_id=event_id,
        event_id=uuid.uuid4(),
        generation=3,
    )
    scope = {
        "purpose": claims.purpose,
        "delivery_id": str(delivery_id),
        "workspace_id": str(workspace_id),
        "task_id": str(task_id),
        "activity_event_id": str(event_id),
        "event_id": str(claims.event_id),
        "generation": claims.generation,
    }

    class Session:
        bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        def __init__(self):
            self.statements = []

        async def scalar(self, statement, params=None):
            sql = str(statement)
            self.statements.append(sql)
            if "establish_notification_delivery_context" in sql:
                return "renewed-test-ticket"
            if "current_authorized_workspace_id" in sql:
                return workspace_id
            if "notification_delivery_execution_scope" in sql:
                return scope
            if "claim_notification_delivery_operation" in sql:
                return {"id": str(delivery_id), "generation": claims.generation}
            if "complete_notification_delivery_operation" in sql:
                return {"status": "delivered"}
            raise AssertionError(f"Unexpected database function: {sql}")

        async def commit(self):
            pass

    class SessionFactory:
        def __init__(self):
            self.sessions = []

        @asynccontextmanager
        async def session(self):
            current = Session()
            self.sessions.append(current)
            yield current

        def __call__(self):
            return self.session()

    factory = SessionFactory()
    monkeypatch.setattr(
        tasks.WorkerExecutionCapability,
        "from_database_ticket",
        lambda _ticket: SimpleNamespace(claims=claims),
    )
    monkeypatch.setattr(tasks, "get_worker_session_factory", lambda: factory)

    asyncio.run(
        tasks._deliver_notification_async(
            delivery_id, workspace_id, "synthetic-ticket", str(task_id)
        )
    )

    statements = [statement for session in factory.sessions for statement in session.statements]
    assert len(factory.sessions) == 2
    assert sum("establish_notification_delivery_context" in sql for sql in statements) == 2
    assert not any("establish_worker_execution_context" in sql for sql in statements)
    assert any("claim_notification_delivery_operation" in sql for sql in statements)
    assert any("complete_notification_delivery_operation" in sql for sql in statements)
    assert get_bound_worker_execution_capability() is None


def test_notification_delivery_rejects_mismatched_claim_before_database_access(monkeypatch):
    workspace_id, delivery_id, task_id = (uuid.uuid4() for _ in range(3))
    claims = SimpleNamespace(
        purpose="research_job",
        delivery_id=delivery_id,
        workspace_id=workspace_id,
        task_id=task_id,
        origin="notification_delivery",
    )
    monkeypatch.setattr(
        tasks.WorkerExecutionCapability,
        "from_database_ticket",
        lambda _ticket: SimpleNamespace(claims=claims),
    )
    monkeypatch.setattr(
        tasks,
        "get_worker_session_factory",
        lambda: pytest.fail("invalid claims must be rejected before opening a database session"),
    )

    with pytest.raises(PermissionError, match="does not match its database-issued capability"):
        asyncio.run(
            tasks._deliver_notification_async(
                delivery_id, workspace_id, "synthetic-ticket", str(task_id)
            )
        )

    assert get_bound_worker_execution_capability() is None


def test_notification_capability_context_is_cleared_after_database_rejection(monkeypatch):
    workspace_id, delivery_id, event_id, task_id = (uuid.uuid4() for _ in range(4))
    claims = SimpleNamespace(
        purpose="notification_delivery",
        delivery_id=delivery_id,
        workspace_id=workspace_id,
        task_id=task_id,
        origin="notification_delivery",
        activity_event_id=event_id,
    )

    class Session:
        bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        async def scalar(self, statement, params=None):
            assert "establish_notification_delivery_context" in str(statement)
            raise PermissionError("synthetic database rejection")

    class SessionFactory:
        @asynccontextmanager
        async def session(self):
            yield Session()

        def __call__(self):
            return self.session()

    monkeypatch.setattr(
        tasks.WorkerExecutionCapability,
        "from_database_ticket",
        lambda _ticket: SimpleNamespace(claims=claims),
    )
    monkeypatch.setattr(tasks, "get_worker_session_factory", lambda: SessionFactory())

    with pytest.raises(PermissionError, match="synthetic database rejection"):
        asyncio.run(
            tasks._deliver_notification_async(
                delivery_id, workspace_id, "synthetic-ticket", str(task_id)
            )
        )

    assert get_bound_worker_execution_capability() is None


def test_default_worker_capability_context_routing_is_unchanged():
    workspace_id, task_id = uuid.uuid4(), str(uuid.uuid4())

    class Session:
        bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        def __init__(self):
            self.statements = []

        async def scalar(self, statement, params=None):
            sql = str(statement)
            self.statements.append(sql)
            if "establish_worker_execution_context" in sql:
                return "renewed-test-ticket"
            if "current_authorized_workspace_id" in sql:
                return workspace_id
            raise AssertionError(f"Unexpected database function: {sql}")

    session = Session()
    token = tasks.bind_worker_execution_capability("synthetic-ticket", task_id)
    try:
        asyncio.run(set_workspace_context(session, workspace_id))
    finally:
        tasks.reset_worker_execution_capability(token)

    assert any("establish_worker_execution_context" in sql for sql in session.statements)
    assert not any("establish_notification_delivery_context" in sql for sql in session.statements)
    assert get_bound_worker_execution_capability() is None


def _native_result(status="completed", with_report=True) -> NativeResearchResult:
    workspace_id, job_id = uuid.uuid4(), uuid.uuid4()
    local_document_id, local_chunk_id = uuid.uuid4(), uuid.uuid4()
    evidence = EvaluatedEvidenceCollection(
        objective="Unit test objective",
        passages=[
            EvidencePassage(
                evidence_id="ev_local_1",
                text="Synthetic local evidence passage.",
                source=EvidenceSource(
                    source_type=SourceType.LOCAL_DOCUMENT,
                    document_id=local_document_id,
                    chunk_id=local_chunk_id,
                    workspace_id=workspace_id,
                    title="Local test document",
                ),
                query="local test query",
                metadata={},
            )
        ],
    )
    return NativeResearchResult(
        status=status,
        job_id=job_id,
        workspace_id=workspace_id,
        report=_report() if with_report else None,
        evidence=evidence,
        error_code="TEST_FAILURE" if status == "failed" else None,
    )


def test_native_builder_is_per_job_and_offline_disables_paid_clients(monkeypatch):
    def no_paid_openai(*args, **kwargs):
        raise AssertionError("Offline Native execution must not construct OpenAI clients")

    monkeypatch.setattr(tasks, "OpenAIProvider", no_paid_openai)
    first = tasks._build_native_orchestrator(offline=True)
    second = tasks._build_native_orchestrator(offline=True)

    assert first is not second
    assert first.report_builder is not second.report_builder
    assert first.report_builder.citation_renderer is not second.report_builder.citation_renderer
    assert first.planner.discovery_engine is first.perspective_engine
    assert second.planner.discovery_engine is second.perspective_engine
    assert first.retriever.is_offline and second.retriever.is_offline
    assert first.knowledge_synthesizer.is_offline and first.report_builder.is_offline


def test_native_result_normalization_preserves_report_and_real_provenance():
    result = _native_result()
    article, outline, citations, report_bytes, draft = tasks._normalize_native_result(result)
    payload = json.loads(report_bytes)

    assert article == result.report.to_markdown()
    assert draft == (result.report.draft_article or result.report.to_markdown())
    assert outline["title"] == result.report.title
    assert [citation["url"] for citation in citations] == [None, "https://example.org/source", None]
    assert [citation["source_type"] for citation in citations] == ["local_document", "web", "local_document"]
    assert [citation["citation_index"] for citation in citations] == [1, 2, 3]
    assert payload["report"] == result.report.model_dump(mode="json")
    source = payload["evidence_sources"]["ev_local_1"]
    assert source["document_id"] == str(result.evidence.passages[0].source.document_id)
    assert source["chunk_id"] == str(result.evidence.passages[0].source.chunk_id)
    assert "url" not in source


@pytest.mark.parametrize(
    "result, message",
    [
        (_native_result(status="cancelled"), "cancelled"),
        (_native_result(status="failed"), "failed"),
        (_native_result(with_report=False), "without a valid report"),
    ],
)
def test_native_result_rejects_non_success_or_missing_report(result, message):
    with pytest.raises(RuntimeError, match=message):
        tasks._normalize_native_result(result)
