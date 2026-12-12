import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.core.exceptions import ProviderConfigurationError
from app.engine.native.backfilling.query_generator import TargetedQueryGenerator
from app.engine.native.coverage.models import GapCategory, GapSeverity, ResearchGapRecord
from app.engine.native.evidence.models import SourceType
from app.engine.native.orchestrator.models import NativeResearchRequest
from app.engine.native.orchestrator.checkpoint_contracts import (
    ResearchExecutionConfigSnapshot,
    sha256_hex,
)
from app.engine.native.planning.models import (
    ResearchSourceMode,
    ResearchTask,
    RetrievalBudget,
    RetrievalTarget,
)
from app.engine.native.reporting.models import ReportCitation
from app.modules.research.schemas import ResearchJobCreate
from app.services.providers.openai_provider import OpenAIProvider
from app.services.providers.tavily_provider import TavilySearchProvider


def test_research_source_mode_contract_defaults_and_rejects_unknown_values():
    assert ResearchJobCreate(project_id=uuid4(), topic="A topic").source_mode == ResearchSourceMode.HYBRID
    assert ResearchJobCreate(
        project_id=uuid4(), topic="A topic", source_mode="internet"
    ).source_mode == ResearchSourceMode.INTERNET
    with pytest.raises(ValidationError):
        ResearchJobCreate(project_id=uuid4(), topic="A topic", source_mode="automatic")


def test_native_request_preserves_the_source_mode():
    request = NativeResearchRequest(
        topic="A topic",
        workspace_id=uuid4(),
        project_id=uuid4(),
        job_id=uuid4(),
        source_mode="knowledge_base",
    )
    assert request.source_mode == ResearchSourceMode.KNOWLEDGE_BASE


def test_execution_snapshot_persists_mode_and_accepts_historical_hybrid_digest():
    snapshot = ResearchExecutionConfigSnapshot.create(
        workspace_id=uuid4(),
        project_id=uuid4(),
        research_job_id=uuid4(),
        topic="A topic",
        engine_type="native",
        request={
            "max_perspectives": 4,
            "budget": RetrievalBudget().model_dump(mode="json"),
            "is_offline": False,
            "source_mode": "internet",
        },
        provider_profile={
            "mock_mode": False,
            "openai_model": "model-id",
            "tavily_search_depth": "basic",
            "tavily_max_results": 5,
        },
    )
    assert snapshot.request.source_mode == ResearchSourceMode.INTERNET

    historical = snapshot.model_dump(mode="json")
    historical["request"].pop("source_mode")
    historical.pop("config_sha256")
    historical["config_sha256"] = sha256_hex(historical)
    assert ResearchExecutionConfigSnapshot.model_validate(historical).request.source_mode == ResearchSourceMode.HYBRID


def test_worker_builders_preserve_mode_from_dispatch_and_checkpoint_snapshot():
    from app.worker.tasks import _build_native_research_request, _checkpoint_execution_request

    workspace_id, project_id, job_id = uuid4(), uuid4(), uuid4()
    dispatched = _build_native_research_request(
        topic="A topic",
        workspace_id=workspace_id,
        project_id=project_id,
        job_id=job_id,
        is_offline=True,
        parameters={"source_mode": "internet"},
    )
    assert dispatched.source_mode == ResearchSourceMode.INTERNET

    snapshot = ResearchExecutionConfigSnapshot.create(
        workspace_id=workspace_id,
        project_id=project_id,
        research_job_id=job_id,
        topic="A topic",
        engine_type="native",
        request={
            "max_perspectives": 4,
            "budget": RetrievalBudget().model_dump(mode="json"),
            "is_offline": True,
            "source_mode": "knowledge_base",
        },
        provider_profile={
            "mock_mode": True,
            "openai_model": "model-id",
            "tavily_search_depth": "basic",
            "tavily_max_results": 5,
        },
    )
    assert _checkpoint_execution_request(snapshot).source_mode == ResearchSourceMode.KNOWLEDGE_BASE


def test_adaptive_web_query_does_not_include_private_evidence_or_gap_text():
    gap = ResearchGapRecord(
        gap_id="gap_private",
        category=GapCategory.MISSING_DIMENSION,
        severity=GapSeverity.HIGH,
        title="PRIVATE-CLAIM-92 is missing from the source",
        description="PRIVATE-DOCUMENT-DETAIL-441 must be validated",
        why_it_matters="PRIVATE-CLAIM-92 is material",
        suggested_direction="Search for PRIVATE-DOCUMENT-DETAIL-441",
    )
    queries = TargetedQueryGenerator().generate_queries_for_gap(
        gap=gap,
        topic="Public research subject",
        knowledge={"claims": ["PRIVATE-CLAIM-92"]},
        passages=["PRIVATE-DOCUMENT-DETAIL-441"],
        privacy_safe_topic_only=True,
    )
    assert queries
    assert all("Public research subject" in item.query_text for item in queries)
    assert all("PRIVATE-CLAIM-92" not in item.query_text for item in queries)
    assert all("PRIVATE-DOCUMENT-DETAIL-441" not in item.query_text for item in queries)


def test_native_retriever_target_override_enforces_source_mode():
    from app.engine.native.evidence.retriever import NativeHybridRetriever

    task = ResearchTask(
        task_id="task_source_mode",
        perspective_stance="empirical",
        objective="Investigate the evidence for this topic",
        target_questions=["What evidence exists?"],
        retrieval_target=RetrievalTarget.HYBRID,
    )
    retriever = NativeHybridRetriever(source_mode=ResearchSourceMode.KNOWLEDGE_BASE)
    assert retriever._task_for_source_mode(task).retrieval_target == RetrievalTarget.LOCAL_VECTOR
    retriever.set_source_mode(ResearchSourceMode.INTERNET)
    assert retriever._task_for_source_mode(task).retrieval_target == RetrievalTarget.WEB_SEARCH
    retriever.set_source_mode(ResearchSourceMode.HYBRID)
    assert retriever._task_for_source_mode(task).retrieval_target == RetrievalTarget.HYBRID


def test_source_mode_prevents_forbidden_retrieval_routes(monkeypatch):
    from app.engine.native.evidence.retriever import NativeHybridRetriever

    async def verify_mode(mode, *, offline=False):
        retriever = NativeHybridRetriever(
            web_provider=SimpleNamespace(is_configured=True, allow_live_execution=True),
            is_offline=offline,
            source_mode=mode,
        )
        calls = {"local": 0, "web": 0}

        async def local(**kwargs):
            calls["local"] += 1
            return [], None

        async def web(**kwargs):
            calls["web"] += 1
            return [], None

        monkeypatch.setattr(retriever, "_execute_local_retrieval", local)
        monkeypatch.setattr(retriever, "_execute_web_retrieval", web)
        task = ResearchTask(
            task_id="task_mode_route",
            perspective_stance="empirical",
            objective="Investigate evidence relevant to this topic",
            target_questions=["What evidence is available?"],
            retrieval_target=RetrievalTarget.HYBRID,
        )
        await retriever.retrieve_for_task_async(
            task,
            RetrievalBudget(max_queries=1),
            session=object(),
            workspace_id=uuid4(),
            project_id=uuid4(),
        )
        return calls

    assert asyncio.run(verify_mode(ResearchSourceMode.KNOWLEDGE_BASE)) == {"local": 1, "web": 0}
    assert asyncio.run(verify_mode(ResearchSourceMode.INTERNET)) == {"local": 0, "web": 1}
    assert asyncio.run(verify_mode(ResearchSourceMode.HYBRID)) == {"local": 1, "web": 1}
    assert asyncio.run(verify_mode(ResearchSourceMode.INTERNET, offline=True)) == {"local": 0, "web": 0}


def test_provider_credentials_do_not_authorize_external_execution(monkeypatch):
    monkeypatch.setattr("app.services.providers.tavily_provider.settings.STORM_MOCK_ENGINE", False)
    monkeypatch.setattr("app.services.providers.openai_provider.settings.STORM_MOCK_ENGINE", False)
    tavily = TavilySearchProvider(api_key="test-key", allow_live_execution=False)
    openai = OpenAIProvider(api_key="test-key", allow_live_execution=False)
    with pytest.raises(ProviderConfigurationError):
        tavily._require_configured()
    with pytest.raises(ProviderConfigurationError):
        openai.get_async_client()


def test_report_citation_retains_utc_retrieval_timestamp():
    stamp = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    citation = ReportCitation(
        citation_number=1,
        marker="[1]",
        evidence_id="ev_web_1",
        title="Public source",
        url="https://example.org/research",
        source_type=SourceType.WEB.value,
        publication_date="2025-12-31",
        retrieved_at=stamp,
    )
    assert citation.retrieved_at == stamp
    assert "2025-12-31" in citation.format_reference()
    assert "Retrieved 2026-01-02T03:04:05+00:00 UTC" in citation.format_reference()


def test_report_citation_normalizes_naive_retrieval_timestamp_to_utc():
    citation = ReportCitation(
        citation_number=1,
        marker="[1]",
        evidence_id="ev_web_2",
        title="Public source",
        retrieved_at=datetime(2026, 1, 2, 3, 4, 5),
    )
    assert citation.retrieved_at is not None
    assert citation.retrieved_at.tzinfo == timezone.utc


def test_tavily_publication_date_normalization_rejects_malformed_values():
    assert TavilySearchProvider._normalize_publication_date("2025-02-03") == "2025-02-03"
    assert TavilySearchProvider._normalize_publication_date("2025-02-03garbage") is None
    assert TavilySearchProvider._normalize_publication_date("not-a-date") is None
    assert TavilySearchProvider._normalize_publication_date(None) is None


def test_historical_edit_parameters_preserve_only_explicit_source_mode():
    from app.modules.research.service import ResearchService

    current = ResearchService._extract_recoverable_execution_parameters({
        "request": {"source_mode": "internet"},
    })
    historical = ResearchService._extract_recoverable_execution_parameters({
        "request": {},
    })
    assert current.source_mode == ResearchSourceMode.INTERNET
    assert historical.source_mode is None


def test_external_evidence_retrieval_metadata_survives_model_serialization():
    from app.engine.native.evidence.models import EvidenceSource

    retrieved_at = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    source = EvidenceSource(
        source_type=SourceType.WEB,
        title="Public source",
        url="https://example.org/article",
        retrieved_at=retrieved_at,
        publication_date="2025-12-31",
    )
    restored = EvidenceSource.model_validate(source.model_dump(mode="json"))
    assert restored.retrieved_at == retrieved_at
    assert restored.publication_date == "2025-12-31"
