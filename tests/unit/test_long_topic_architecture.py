"""Tests for 100,000-character research topic architecture and overflow fixes."""

import logging
import uuid
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from app.engine.native.backfilling.backfiller import NativeGapBackfiller
from app.engine.native.coverage.models import (
    CoverageAssessmentSummary,
    CoverageMetrics,
    CoverageStatus,
    GapCategory,
    GapSeverity,
    ResearchGapRecord,
)
from app.engine.native.evidence.models import EvidencePassage, EvidenceSource, SourceType
from app.engine.native.orchestrator import (
    NativeResearchOrchestrator,
    NativeResearchRequest,
    ResearchExecutionContext,
)
from app.engine.native.perspective_discovery.adapter import PerspectiveProviderAdapter
from app.engine.native.perspective_discovery.engine import NativePerspectiveDiscoveryEngine
from app.engine.native.planning.models import InvestigativeQuestion
from app.engine.native.planning.planner import NativeResearchPlanner
from app.engine.native.planning.question_generator import NativeQuestionGenerator
from app.engine.native.reporting.report_builder import NativeReportBuilder
from app.engine.native.synthesis.claim_extractor import NativeClaimExtractor
from app.engine.native.synthesis.knowledge_synthesizer import NativeKnowledgeSynthesizer
from app.engine.native.topic_utils import (
    MAX_PROMPT_TOPIC_LENGTH,
    MAX_RESEARCH_TOPIC_LENGTH,
    MAX_SHORT_TOPIC_LABEL_LENGTH,
    build_prompt_topic_brief,
    summarize_topic_label,
)
from app.modules.research.schemas import ResearchJobCreate


FAILED_JOB_471_TOPIC = (
    "Using the uploaded PostgreSQL 17 and MySQL 8.4 documentation, compare both databases for a modern "
    "multi-tenant SaaS application. Analyze transactions, isolation, concurrency, locking, indexing, "
    "query performance, security, scalability, and operational complexity. Explain key strengths, "
    "weaknesses, and trade-offs. Cite uploaded documents for major findings, flag topics lacking "
    "sufficient evidence, and provide a structured comparison and justified final recommendation."
)


def _make_long_topic(length: int) -> str:
    """Build a deterministic multiline research brief of exact length."""
    header = "Compare PostgreSQL 17 and MySQL 8.4 for multi-tenant SaaS systems.\n\n"
    paragraph = (
        "- Evaluate MVCC, transaction isolation, locking, indexing, security, replication, and failover.\n"
        "- Analyze operational complexity, connection pooling, partitioning, and observability trade-offs.\n"
    )
    body = header + (paragraph * ((length // len(paragraph)) + 2))
    result = body[:length]
    # Ensure non-whitespace boundary at start/end so strip() preserves exact length
    if result[-1].isspace():
        result = result[:-1] + "."
    return result


class TestTopicUtils:
    def test_summarize_topic_label_bounds_and_preserves_short(self):
        short = "Compare PostgreSQL and MySQL"
        assert summarize_topic_label(short) == short

        multiline_long = _make_long_topic(10_000)
        original_snapshot = str(multiline_long)
        label = summarize_topic_label(multiline_long)
        assert len(label) <= MAX_SHORT_TOPIC_LABEL_LENGTH
        assert "\n" not in label
        assert label.endswith("...")
        assert multiline_long == original_snapshot

        assert summarize_topic_label("   \n\t  ") == "Research Inquiry"

    def test_build_prompt_topic_brief_condenses_long_prompts(self):
        short = "Short topic for LLM"
        assert build_prompt_topic_brief(short) == short

        long_100k = _make_long_topic(100_000)
        brief = build_prompt_topic_brief(long_100k)
        assert len(brief) <= MAX_PROMPT_TOPIC_LENGTH
        assert "100,000 characters" in brief
        assert "Full objective preserved" in brief


class TestResearchJobCreateValidation:
    @pytest.mark.parametrize("length", [471, 10_000, 50_000, 100_000])
    def test_accepts_valid_long_topics_and_preserves_exact_text(self, length: int):
        topic = FAILED_JOB_471_TOPIC if length == 471 else _make_long_topic(length)
        assert len(topic) == length
        payload = ResearchJobCreate(project_id=uuid.uuid4(), topic=topic)
        assert payload.topic == topic
        assert len(payload.topic) == length

    def test_rejects_over_100000_empty_and_whitespace(self):
        with pytest.raises(ValidationError):
            ResearchJobCreate(project_id=uuid.uuid4(), topic="a" * 100_001)
        with pytest.raises(ValidationError):
            ResearchJobCreate(project_id=uuid.uuid4(), topic="")
        with pytest.raises(ValidationError):
            ResearchJobCreate(project_id=uuid.uuid4(), topic="   \n\t  ")


class TestNativeEngineLongTopics:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("length", [471, 10_000, 50_000, 100_000])
    async def test_perspective_planning_and_orchestrator_for_long_topics(self, length: int):
        topic = FAILED_JOB_471_TOPIC if length == 471 else _make_long_topic(length)

        discovery = NativePerspectiveDiscoveryEngine()
        perspectives = await discovery.discover_async(topic=topic, max_perspectives=4)
        assert perspectives.topic == topic
        for p in perspectives.perspectives:
            assert len(p.role_description) <= 1000

        qgen = NativeQuestionGenerator()
        qres = await qgen.generate_questions_async(
            topic=topic,
            domain_profile=perspectives.domain_profile,
            perspectives=perspectives,
            max_questions_per_perspective=4,
        )
        assert qres.questions
        for q in qres.questions:
            assert isinstance(q, InvestigativeQuestion)
            assert len(q.question_text) <= 1000

        planner = NativeResearchPlanner(discovery_engine=discovery, question_generator=qgen)
        plan = await planner.plan_async(topic=topic, max_perspectives=4, perspective_set=perspectives)
        assert plan.topic == topic
        assert plan.normalized_goal == topic
        for task in plan.tasks:
            assert len(task.objective) <= 1000
            for tq in task.target_questions:
                assert len(tq) <= 1000

        orchestrator = NativeResearchOrchestrator()
        req = NativeResearchRequest(
            topic=topic,
            workspace_id=uuid.uuid4(),
            project_id=uuid.uuid4(),
            job_id=uuid.uuid4(),
            is_offline=True,
        )
        ctx = ResearchExecutionContext(
            workspace_id=req.workspace_id,
            project_id=req.project_id,
            job_id=req.job_id,
        )
        result = await orchestrator.execute_async(req, ctx)
        assert result.status == "completed"
        assert result.plan is not None and result.plan.topic == topic
        assert result.knowledge is not None and result.knowledge.research_objective == topic
        assert result.report is not None
        assert len(result.report.title) <= 500
        assert result.report.metadata.topic == topic
        assert result.report.metadata.research_objective == topic

    @pytest.mark.asyncio
    async def test_backfilling_claim_extraction_and_populated_report_with_100k_topic(self):
        topic = _make_long_topic(100_000)

        passage = EvidencePassage(
            evidence_id="ev_local_001",
            text=(
                "PostgreSQL uses multiversion concurrency control (MVCC) so readers never block writers "
                "and writers never block readers during concurrent SaaS transactions."
            ),
            source=EvidenceSource(
                source_type=SourceType.LOCAL_DOCUMENT,
                document_id=uuid.uuid4(),
                chunk_id=uuid.uuid4(),
                workspace_id=uuid.uuid4(),
                title="postgresql-19-A4.pdf",
                domain="local_vault",
            ),
            retrieval_score=0.92,
            retrieval_method="vector_cosine",
            query=topic,
        )

        extractor = NativeClaimExtractor(is_offline=True)
        claims = extractor.extract_claims([passage], topic=topic)
        assert claims
        for c in claims:
            assert len(c.topic) <= 500

        synthesizer = NativeKnowledgeSynthesizer(is_offline=True)
        from app.engine.native.evidence.models import EvaluatedEvidenceCollection

        ev_col = EvaluatedEvidenceCollection(objective=topic, passages=[passage])
        knowledge = synthesizer.synthesize(evidence=ev_col)
        assert knowledge.research_objective == topic

        builder = NativeReportBuilder(is_offline=True)
        report = builder.build_report(knowledge=knowledge, passages=[passage])
        assert len(report.title) <= 500
        assert report.metadata.topic == topic
        assert report.metadata.research_objective == topic
        for sec in report.sections:
            assert len(sec.title) <= 300

        backfiller = NativeGapBackfiller(is_offline=True)
        initial_cov = CoverageAssessmentSummary(
            topic=summarize_topic_label(topic),
            metrics=CoverageMetrics(composite_coverage_score=0.2),
            gaps=[
                ResearchGapRecord(
                    gap_id="gap_1",
                    category=GapCategory.MISSING_DIMENSION,
                    severity=GapSeverity.HIGH,
                    title="Locking overhead",
                    description="Compare locking models",
                    why_it_matters="Concurrency locking determines multi-tenant write throughput.",
                    suggested_direction="Retrieve locking benchmarks for PostgreSQL and MySQL.",
                )
            ],
        )
        _, _, bf_summary = await backfiller.backfill_async(
            topic=topic,
            initial_coverage=initial_cov,
            initial_passages=[passage],
            plan=None,
            knowledge=knowledge,
        )
        for rnd in bf_summary.round_details:
            for q in rnd.queries:
                assert len(q.query_text) <= 300


class TestLLMPromptSafetyAndErrorLogging:
    def test_llm_prompts_bound_100k_topic(self):
        long_topic = _make_long_topic(100_000)
        fake_provider = MagicMock()
        fake_provider.is_configured = True
        fake_provider.model = "gpt-4o-mini"

        adapter = PerspectiveProviderAdapter(provider=fake_provider)
        user_prompt = adapter._build_user_prompt(long_topic, 4)
        assert len(user_prompt) < 5_000

        qgen = NativeQuestionGenerator(provider=fake_provider)
        from app.engine.native.perspective_discovery.models import (
            DomainProfile,
            EpistemicStance,
            EvidenceType,
            PerspectiveItem,
            PerspectiveProvenanceItem,
            ResearchDomain,
        )

        dp = DomainProfile(domain=ResearchDomain.TECHNOLOGY, confidence=0.9)
        pi = PerspectiveItem(
            role_name="Systems Architect",
            role_description="Evaluates distributed systems.",
            epistemic_stance=EpistemicStance.ANALYTICAL,
            core_investigative_questions=["How does MVCC scale?"],
            suggested_search_keywords=["mvcc"],
            provenance=PerspectiveProvenanceItem(
                source="test",
                is_synthetic=True,
                evidence_type=EvidenceType.SYNTHETIC_FALLBACK,
            ),
        )
        q_prompt = qgen._build_llm_prompt(long_topic, dp, pi, 3)
        assert len(q_prompt) < 5_000

    @pytest.mark.asyncio
    async def test_orchestrator_logs_traceback_and_sanitizes_result(self, caplog):
        class BrokenPlanner:
            async def plan_async(self, **kwargs):
                raise RuntimeError("boom with sk-secretkey1234567890abcdef")

        orch = NativeResearchOrchestrator(planner=BrokenPlanner())
        req = NativeResearchRequest(
            topic="Safe test topic",
            workspace_id=uuid.uuid4(),
            project_id=uuid.uuid4(),
            job_id=uuid.uuid4(),
            is_offline=True,
        )
        ctx = ResearchExecutionContext(
            workspace_id=req.workspace_id,
            project_id=req.project_id,
            job_id=req.job_id,
        )
        with caplog.at_level(logging.ERROR, logger="axiom.engine.native.orchestrator"):
            res = await orch.execute_async(req, ctx)

        assert res.status == "failed"
        assert res.error_code == "EXECUTION_FAILURE"
        assert "sk-secretkey" not in " ".join(res.warnings)
        err_records = [r for r in caplog.records if r.levelno == logging.ERROR]
        assert err_records
        assert err_records[-1].exc_info is not None
