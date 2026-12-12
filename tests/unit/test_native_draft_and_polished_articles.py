"""Unit and integration tests for AXIOM Native Dual-Stage Article Generation & Draft Preservation.

Verifies:
1. ResearchReport draft_article schema attribute and to_draft_markdown() method.
2. NativeReportBuilder deterministic offline dual-stage generation (draft vs polished).
3. NativeReportBuilder provider-assisted polishing with unpolished draft preservation.
4. NativeReportBuilder empty knowledge edge case dual-stage preservation.
5. NativeResearchOrchestrator propagation of draft_article into NativeResearchResult.
6. Worker normalization (_normalize_native_result) extraction of draft_article with fallback.
7. Worker async execution and persistence of draft_article to ResearchJob and durable storage.
"""

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import List, Tuple
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

import pytest

from app.core.config import settings
from app.db.models.research import ResearchJob
from app.engine.native.evidence.models import (
    EvaluatedEvidenceCollection,
    EvidenceEvaluation,
    EvidencePassage,
    EvidenceSource,
    SourceType,
)
from app.engine.native.orchestrator.models import (
    NativeResearchRequest,
    NativeResearchResult,
    ResearchExecutionContext,
)
from app.engine.native.perspective_discovery.models import EpistemicStance
from app.engine.native.reporting.models import (
    ReportCitation,
    ReportMetadata,
    ReportParagraph,
    ReportSection,
    ResearchReport,
)
from app.engine.native.reporting.report_builder import NativeReportBuilder
from app.engine.native.synthesis import (
    AtomicClaim,
    ClaimType,
    ClaimValidationResult,
    ClaimValidationStatus,
    NativeKnowledgeSynthesizer,
    SynthesizedKnowledge,
)
from app.worker import tasks
from app.worker.tasks import _execute_research_job_async, _normalize_native_result


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def sample_sources() -> Tuple[EvidenceSource, EvidenceSource]:
    local_src = EvidenceSource(
        source_type=SourceType.LOCAL_DOCUMENT,
        document_id=uuid.uuid4(),
        chunk_id=uuid.uuid4(),
        title="Local Clinical Dataset Document",
        domain="local_workspace",
    )
    web_src = EvidenceSource(
        source_type=SourceType.WEB,
        url="https://trials.example.org/biomarker-study",
        title="Biomarker Clinical Trial Journal",
        domain="trials.example.org",
    )
    return local_src, web_src


@pytest.fixture
def sample_passages(sample_sources: Tuple[EvidenceSource, EvidenceSource]) -> List[EvidencePassage]:
    local_src, web_src = sample_sources
    p1 = EvidencePassage(
        evidence_id="ev_pass_001",
        text="Clinical trials demonstrate 42% reduction in target biomarkers following protocol administration.",
        source=web_src,
        query="Biomarker protocol clinical trial reduction",
        retrieval_score=0.92,
        perspective_stance=EpistemicStance.EMPIRICAL,
        evaluation=EvidenceEvaluation(overall_score=0.92, credibility=0.95),
    )
    p2 = EvidencePassage(
        evidence_id="ev_pass_002",
        text="Longitudinal observational data indicate mild secondary side-effects in 3.1% of cohort.",
        source=local_src,
        query="Longitudinal observational secondary cohort tolerance",
        retrieval_score=0.88,
        perspective_stance=EpistemicStance.PRACTITIONER,
        evaluation=EvidenceEvaluation(overall_score=0.88, credibility=0.90),
    )
    return [p1, p2]


@pytest.fixture
def sample_knowledge(sample_passages: List[EvidencePassage]) -> SynthesizedKnowledge:
    collection = EvaluatedEvidenceCollection(
        objective="Evaluate efficacy and patient tolerance of biomarker protocols",
        passages=sample_passages,
    )
    synthesizer = NativeKnowledgeSynthesizer(is_offline=True)
    return synthesizer.synthesize(collection)


# ---------------------------------------------------------------------------
# 1. ResearchReport Model Unit Tests
# ---------------------------------------------------------------------------


def test_research_report_draft_article_field_and_fallback():
    """Verify draft_article attribute and to_draft_markdown() behavior."""
    meta = ReportMetadata(topic="Topic", research_objective="Objective")
    report_with_draft = ResearchReport(
        title="Sample Report",
        abstract="Polished Abstract",
        executive_summary="Polished Summary",
        methodology="Methodology",
        sections=[ReportSection(title="Section 1", paragraphs=[ReportParagraph(text="Paragraph 1")])],
        metadata=meta,
        draft_article="# Sample Report [Draft]\n\n> **Working Draft**: Unpolished text.\n",
    )

    assert report_with_draft.draft_article is not None
    assert "Working Draft" in report_with_draft.to_draft_markdown()
    assert report_with_draft.to_draft_markdown() == report_with_draft.draft_article
    assert report_with_draft.to_markdown() != report_with_draft.to_draft_markdown()

    # Fallback behavior when draft_article is omitted
    report_without_draft = ResearchReport(
        title="Fallback Report",
        abstract="Abstract text",
        metadata=meta,
    )
    assert report_without_draft.draft_article is None
    assert report_without_draft.to_draft_markdown() == report_without_draft.to_markdown()


# ---------------------------------------------------------------------------
# 2. NativeReportBuilder Offline Deterministic Dual-Stage Tests
# ---------------------------------------------------------------------------


def test_native_report_builder_offline_deterministic_generates_both_draft_and_polished(
    sample_knowledge: SynthesizedKnowledge,
    sample_passages: List[EvidencePassage],
):
    """Verify that deterministic offline generation produces both draft_article and polished to_markdown()."""
    builder = NativeReportBuilder(is_offline=True)
    report = builder.build_report(knowledge=sample_knowledge, passages=sample_passages)

    # 1. Polished article checks
    polished_md = report.to_markdown()
    assert polished_md.startswith(f"# {report.title}")
    assert "## Abstract" in polished_md
    assert "## Research Methodology & Evidential Basis" in polished_md
    assert "## References" in polished_md
    assert "[1]" in polished_md

    # 2. Draft article checks
    draft_md = report.draft_article
    assert draft_md is not None
    assert f"# {report.title} [Draft]" in draft_md
    assert "> **Working Draft**: Initial evidential compilation prior to narrative polishing." in draft_md
    assert "> **Draft Executive Summary**:" in draft_md
    assert "## Abstract (Draft)" in draft_md
    assert "## Research Methodology & Evidential Basis" in draft_md
    assert "## References" in draft_md
    assert "[1]" in draft_md

    # 3. Structural distinction
    assert draft_md != polished_md
    assert report.metadata.generation_mode == "deterministic_offline"


# ---------------------------------------------------------------------------
# 3. NativeReportBuilder Provider-Assisted Polishing Tests
# ---------------------------------------------------------------------------


def test_native_report_builder_provider_assisted_polishing_preserves_unpolished_draft(
    sample_knowledge: SynthesizedKnowledge,
    sample_passages: List[EvidencePassage],
):
    """Verify provider polishing updates executive summary & abstract while preserving unpolished draft."""
    mock_provider = MagicMock()
    mock_provider.is_configured = True
    mock_provider.generate_text.return_value = json.dumps({
        "polished_executive_summary": "Elegantly refined executive briefing on biomarker efficacy.",
        "polished_abstract": "Rigorous academic abstract summarizing therapeutic reduction milestones.",
    })

    builder = NativeReportBuilder(provider=mock_provider, is_offline=False)
    report = builder.build_report(knowledge=sample_knowledge, passages=sample_passages)

    assert report.metadata.generation_mode == "provider_assisted"

    # Polished version has polished text
    assert report.executive_summary == "Elegantly refined executive briefing on biomarker efficacy."
    assert report.abstract == "Rigorous academic abstract summarizing therapeutic reduction milestones."
    polished_md = report.to_markdown()
    assert "Elegantly refined executive briefing on biomarker efficacy." in polished_md
    assert "Rigorous academic abstract summarizing therapeutic reduction milestones." in polished_md

    # Draft article retains the unpolished original draft text
    draft_md = report.draft_article
    assert draft_md is not None
    assert "Elegantly refined executive briefing on biomarker efficacy." not in draft_md
    assert "Rigorous academic abstract summarizing therapeutic reduction milestones." not in draft_md
    assert "Working Draft" in draft_md
    assert "Draft Executive Summary" in draft_md
    # Citations intact in both
    assert "[1]" in draft_md
    assert "[1]" in polished_md


# ---------------------------------------------------------------------------
# 4. Empty Knowledge Dual-Stage Tests
# ---------------------------------------------------------------------------


def test_native_report_builder_empty_knowledge_preserves_draft():
    """Verify empty knowledge generates both draft_article and polished article."""
    empty_knowledge = SynthesizedKnowledge(
        knowledge_id="empty_synth_01",
        research_objective="Empty Investigation Topic",
        claims=[],
        claim_validations={},
        overall_confidence=0.0,
    )
    builder = NativeReportBuilder(is_offline=True)
    report = builder.build_report(knowledge=empty_knowledge)

    assert report.draft_article is not None
    assert "[Draft]" in report.draft_article
    assert "Working Draft" in report.draft_article
    assert "Empty evidence collection" in report.draft_article
    assert "Empty evidence collection" in report.to_markdown()


# ---------------------------------------------------------------------------
# 5. NativeResearchOrchestrator Propagation Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_native_orchestrator_returns_draft_article_in_result(
    sample_knowledge: SynthesizedKnowledge,
    sample_passages: List[EvidencePassage],
):
    """Verify orchestrator execute_async populates draft_article on NativeResearchResult."""
    orchestrator = tasks._build_native_orchestrator(offline=True)

    workspace_id = uuid.uuid4()
    job_id = uuid.uuid4()
    request = NativeResearchRequest(
        topic="Biomarker verification run",
        workspace_id=workspace_id,
        job_id=job_id,
        is_offline=True,
    )
    context = ResearchExecutionContext(
        workspace_id=workspace_id,
        job_id=job_id,
        total_timeout_seconds=30.0,
    )

    result = await orchestrator.execute_async(request, context)

    assert result.status == "completed"
    assert result.report is not None
    assert result.draft_article is not None
    assert result.draft_article == result.report.draft_article
    assert result.draft_article != result.report.to_markdown()
    assert "[Draft]" in result.draft_article
    assert "Working Draft" in result.draft_article


# ---------------------------------------------------------------------------
# 6. Worker Normalization Tests
# ---------------------------------------------------------------------------


def test_normalize_native_result_extracts_and_validates_draft_article():
    """Verify _normalize_native_result extracts draft_article with safe fallback."""
    meta = ReportMetadata(topic="Worker Norm Test", research_objective="Validate normalization")
    report = ResearchReport(
        title="Worker Norm Test",
        abstract="Test Abstract",
        executive_summary="Test Summary",
        sections=[ReportSection(title="Section", paragraphs=[ReportParagraph(text="Paragraph")])],
        metadata=meta,
        draft_article="# Worker Norm Test [Draft]\n\n> **Working Draft**: Unpolished.\n",
    )
    result = NativeResearchResult(
        status="completed",
        job_id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        report=report,
        draft_article=report.draft_article,
    )

    article_text, outline, references, report_json, draft_article = _normalize_native_result(result)

    assert article_text == report.to_markdown()
    assert draft_article == report.draft_article
    assert "Working Draft" in draft_article

    # Verify fallback if draft_article is None or whitespace
    report_empty_draft = ResearchReport(
        title="Fallback Report",
        abstract="Abstract",
        metadata=meta,
        draft_article="   ",
    )
    result_empty = NativeResearchResult(
        status="completed",
        job_id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        report=report_empty_draft,
    )
    art2, out2, ref2, rj2, draft2 = _normalize_native_result(result_empty)
    assert draft2 == report_empty_draft.to_markdown()


# ---------------------------------------------------------------------------
# 7. Worker Async Persistence Integration Test with Mock DB
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_worker_persists_draft_article_in_db_and_durable_storage(
    tmp_path: Path,
    monkeypatch,
):
    """Verify _execute_research_job_async stores draft_article in DB and durable draft_article.md."""
    monkeypatch.setattr(settings, "ARTIFACT_STORAGE_DIR", str(tmp_path))

    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()
    proj_id = uuid.uuid4()

    # Create dummy job object
    dummy_job = MagicMock()
    dummy_job.id = job_id
    dummy_job.workspace_id = ws_id
    dummy_job.project_id = proj_id
    dummy_job.topic = "Native Draft Persistence Test"
    dummy_job.engine_type = "native"
    dummy_job.status = "queued"
    dummy_job.requires_document_corpus = False
    dummy_job.created_at = datetime.now(timezone.utc)
    dummy_job.polished_article = None
    dummy_job.draft_article = None

    # Mock DB session and scalar return
    from sqlalchemy.sql.dml import Update

    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    mock_session.get = AsyncMock(return_value=None)
    mock_session.bind = MagicMock()
    mock_session.bind.dialect.name = "postgresql"
    mock_res = MagicMock()
    mock_res.rowcount = 1
    mock_res.scalar_one.return_value = dummy_job
    mock_res.scalar_one_or_none.return_value = dummy_job
    mock_session.scalars = AsyncMock(return_value=MagicMock(all=MagicMock(return_value=[])))

    async def mock_execute(stmt, *args, **kwargs):
        if isinstance(stmt, Update):
            params = stmt.compile().params
            for field in (
                "status",
                "polished_article",
                "draft_article",
                "completed_at",
                "outline",
                "execution_time_seconds",
                "updated_at",
            ):
                if field in params:
                    setattr(dummy_job, field, params[field])
        return mock_res

    mock_session.execute = AsyncMock(side_effect=mock_execute)
    mock_session.commit = AsyncMock()
    mock_session.rollback = AsyncMock()

    class MockSessionFactory:
        def __call__(self):
            return self
        async def __aenter__(self):
            return mock_session
        async def __aexit__(self, exc_type, exc_val, exc_tb):
            pass

    monkeypatch.setattr(tasks, "get_worker_session_factory", lambda: MockSessionFactory())

    # Mock Redis client
    mock_redis = AsyncMock()
    mock_redis.exists.return_value = 0
    mock_redis.get.return_value = None
    mock_redis.set.return_value = True
    monkeypatch.setattr(tasks, "get_async_redis_client", lambda: mock_redis)
    monkeypatch.setattr(tasks, "get_sync_redis_client", lambda: MagicMock())

    # Prepare Native report with draft article
    meta = ReportMetadata(topic=dummy_job.topic, research_objective=dummy_job.topic)
    report = ResearchReport(
        title=dummy_job.topic,
        abstract="Polished Executive Abstract",
        executive_summary="Polished Executive Summary",
        sections=[ReportSection(title="Main Findings", paragraphs=[ReportParagraph(text="Verified empirical finding.")])],
        metadata=meta,
        draft_article=f"# {dummy_job.topic} [Draft]\n\n> **Working Draft**: Unpolished evidential synthesis.\n\nRaw findings.",
    )
    mock_result = NativeResearchResult(
        status="completed",
        job_id=job_id,
        workspace_id=ws_id,
        report=report,
        draft_article=report.draft_article,
    )

    mock_orchestrator = MagicMock()
    mock_orchestrator.execute_async = AsyncMock(return_value=mock_result)

    with patch("app.worker.tasks._build_native_orchestrator", return_value=mock_orchestrator):
        await _execute_research_job_async(job_id, ws_id)

    # 1. Verify DB persistence on job model
    assert dummy_job.status == "completed"
    assert dummy_job.polished_article is not None
    assert "Polished Executive Abstract" in dummy_job.polished_article
    assert dummy_job.draft_article is not None
    assert "[Draft]" in dummy_job.draft_article
    assert "Working Draft" in dummy_job.draft_article
    assert "Raw findings." in dummy_job.draft_article
    assert dummy_job.draft_article != dummy_job.polished_article

    # 2. Verify Durable Storage persistence
    job_artifact_dir = tmp_path / str(ws_id) / str(job_id)
    article_file = job_artifact_dir / "article.md"
    draft_file = job_artifact_dir / "draft_article.md"
    report_json_file = job_artifact_dir / "report.json"

    assert article_file.exists()
    assert draft_file.exists()
    assert report_json_file.exists()

    saved_article_text = article_file.read_text(encoding="utf-8")
    saved_draft_text = draft_file.read_text(encoding="utf-8")

    assert saved_article_text == dummy_job.polished_article
    assert saved_draft_text == dummy_job.draft_article
