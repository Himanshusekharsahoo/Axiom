"""AXIOM Native Research Orchestrator and Engine Registry Unit Tests.

Covers:
1. Request validation and constraints.
2. Runtime context separation from serializable models.
3. Registry registration and lookup.
4. Missing engine registration and typed errors.
5. Correct E2 -> E3 -> E4 -> E5 -> E6 ordering.
6. E2 discovery executes exactly once.
7. Correct perspective_set propagation into E3.
8. E4 workspace context and session lifecycle.
9. E4 session closure before E5.
10. Event emission and event naming.
11. Complete report and citation preservation.
12. Cancellation before execution.
13. Cancellation between stages.
14. Cooperative cancellation in E5/E6.
15. Thread drain timeout behavior.
16. No false thread-termination claims.
17. No downstream work after cancellation.
18. Failure propagation and sanitized errors.
19. Concurrent execution isolation.
20. No forbidden Stanford/DSPy/LangChain imports (AST verification).
"""

from __future__ import annotations

import ast
import asyncio
from datetime import datetime, timezone
from pathlib import Path
import threading
import time
from typing import Any, Dict, List, Optional
import uuid

import pytest
from pydantic import ValidationError

from app.engine.native.evidence.models import (
    EvaluatedEvidenceCollection,
    EvidencePassage,
    EvidenceSource,
    SourceType,
)
from app.engine.native.orchestrator.models import (
    EngineNotFoundError,
    EngineRegistrationError,
    NativeResearchEvent,
    NativeResearchRequest,
    NativeResearchResult,
    OrchestratorCancellationError,
    OrchestratorError,
    OrchestratorTimeoutError,
    ResearchExecutionContext,
)
import app.engine.native.orchestrator.orchestrator as orch_mod
from app.engine.native.orchestrator.orchestrator import (
    NativeResearchOrchestrator,
    _sanitize_error,
)
from app.engine.native.orchestrator.protocol import ResearchEngineProtocol
from app.engine.native.orchestrator.registry import EngineRegistry
from app.engine.native.perspective_discovery.models import (
    DomainProfile,
    EpistemicStance,
    PerspectiveItem,
    PerspectiveProvenanceItem,
    PerspectiveSet,
    ResearchDomain,
)
from app.engine.native.planning.models import (
    InvestigativeQuestion,
    ResearchPlan,
    ResearchTask,
    RetrievalBudget,
    RetrievalTarget,
)
from app.engine.native.reporting.models import (
    ReportCitation,
    ReportMetadata,
    ReportParagraph,
    ReportSection,
    ResearchReport,
)
from app.engine.native.synthesis.models import (
    AtomicClaim,
    ClaimValidationResult,
    SynthesizedKnowledge,
)


# ---------------------------------------------------------------------------
# Fixtures and Mock Factories
# ---------------------------------------------------------------------------


def make_sample_perspectives(topic: str = "Quantum Computing") -> PerspectiveSet:
    """Create a valid PerspectiveSet."""
    prov = PerspectiveProvenanceItem(source="deterministic_test", generator_id="test_suite")
    p1 = PerspectiveItem(
        role_name="Hardware Physicist",
        role_description="Focuses on superconducting qubit coherence and physical fidelity.",
        epistemic_stance=EpistemicStance.EMPIRICAL,
        core_investigative_questions=["What are current coherence times?"],
        suggested_search_keywords=["qubit coherence", "dilution refrigeration"],
        provenance=prov,
        confidence_score=0.9,
    )
    p2 = PerspectiveItem(
        role_name="Algorithm Theorist",
        role_description="Focuses on asymptotic complexity and quantum error correction thresholds.",
        epistemic_stance=EpistemicStance.THEORETICAL,
        core_investigative_questions=["What are the error correction thresholds?"],
        suggested_search_keywords=["surface codes", "fault-tolerant threshold"],
        provenance=prov,
        confidence_score=0.85,
    )
    profile = DomainProfile(
        domain=ResearchDomain.TECHNOLOGY,
        confidence=0.95,
        description="Quantum Computing and Hardware Architecture",
        key_themes=["quantum", "superconducting", "error_correction"],
        suggested_perspectives=["Hardware Physicist", "Algorithm Theorist"],
    )
    return PerspectiveSet(
        topic=topic,
        domain_profile=profile,
        perspectives=[p1, p2],
    )


def make_sample_plan(topic: str = "Quantum Computing", plan_id: Optional[uuid.UUID] = None) -> ResearchPlan:
    """Create a valid ResearchPlan."""
    return ResearchPlan(
        plan_id=plan_id or uuid.uuid4(),
        topic=topic,
        normalized_goal=f"Investigate {topic}",
        domain=ResearchDomain.TECHNOLOGY,
        budget=RetrievalBudget(max_queries=10, max_local_passages=5, max_web_results=5),
        tasks=[
            ResearchTask(
                task_id="task_01",
                title="Qubit Coherence Analysis",
                objective="Evaluate physical error rates.",
                perspective_stance=EpistemicStance.EMPIRICAL,
                retrieval_target=RetrievalTarget.HYBRID,
                target_questions=["What are current coherence times?"],
            )
        ],
    )


def make_sample_evidence(ws_id: uuid.UUID) -> EvaluatedEvidenceCollection:
    """Create a valid EvaluatedEvidenceCollection with web and local passages."""
    doc_id = uuid.uuid4()
    chunk_id = uuid.uuid4()

    local_src = EvidenceSource(
        source_type=SourceType.LOCAL_DOCUMENT,
        document_id=doc_id,
        chunk_id=chunk_id,
        workspace_id=ws_id,
        title="Internal Quantum Architecture Spec",
        domain="local_vault",
    )
    web_src = EvidenceSource(
        source_type=SourceType.WEB,
        url="https://arxiv.org/abs/2301.00001",
        title="Topological Quantum Limits",
        domain="arxiv.org",
    )

    passages = [
        EvidencePassage(
            evidence_id="ev_local_01",
            text="Coherence times reached 100 microseconds under dilution refrigeration.",
            source=local_src,
            retrieval_score=0.92,
            retrieval_method="vector_cosine",
            query="qubit coherence times",
        ),
        EvidencePassage(
            evidence_id="ev_web_02",
            text="Surface code error correction demonstrates threshold fidelity.",
            source=web_src,
            retrieval_score=0.88,
            retrieval_method="tavily_web",
            query="quantum error correction thresholds",
        ),
    ]

    return EvaluatedEvidenceCollection(
        objective="Investigate Quantum Computing",
        passages=passages,
        source_counts={"local_document": 1, "web": 1, "unique_domains": 2},
        warnings=[],
    )


def make_sample_knowledge(plan_id: Optional[Any] = None) -> SynthesizedKnowledge:
    """Create a valid SynthesizedKnowledge object."""
    claim = AtomicClaim(
        claim_id="clm_01",
        claim_text="Dilution refrigeration stabilizes coherence up to 100 microseconds.",
        topic="Quantum Computing",
        epistemic_stance=EpistemicStance.EMPIRICAL,
        evidence_ids=["ev_local_01"],
        supporting_evidence_ids=["ev_local_01"],
    )
    val = ClaimValidationResult(
        claim_id="clm_01",
        validation_status="supported",
        confidence=0.95,
        supporting_evidence_ids=["ev_local_01"],
    )
    actual_plan_id: Optional[uuid.UUID] = None
    if isinstance(plan_id, uuid.UUID):
        actual_plan_id = plan_id
    elif isinstance(plan_id, str):
        try:
            actual_plan_id = uuid.UUID(plan_id)
        except ValueError:
            actual_plan_id = uuid.uuid4()
    else:
        actual_plan_id = uuid.uuid4()

    return SynthesizedKnowledge(
        research_plan_id=actual_plan_id,
        research_objective="Investigate Quantum Computing",
        sections=[],
        claims=[claim],
        claim_validations={"clm_01": val},
        evidence_links=[],
        overall_confidence=0.95,
    )


def make_sample_report() -> ResearchReport:
    """Create a valid ResearchReport with citations."""
    cite_01 = ReportCitation(
        citation_id="cite_01",
        citation_number=1,
        marker="[1]",
        evidence_id="ev_local_01",
        claim_ids=["clm_01"],
        title="Internal Quantum Architecture Spec",
        source_type="local_document",
        domain="local_vault",
        snippet="Coherence times reached 100 microseconds.",
        verification_status="evidence_linked",
    )
    cite_02 = ReportCitation(
        citation_id="cite_02",
        citation_number=2,
        marker="[2]",
        evidence_id="ev_web_02",
        claim_ids=["clm_01"],
        title="Topological Quantum Limits",
        url="https://arxiv.org/abs/2301.00001",
        source_type="web",
        domain="arxiv.org",
        snippet="Surface code error correction demonstrates threshold fidelity.",
        verification_status="evidence_linked",
    )
    section = ReportSection(
        section_id="sec_01",
        title="Empirical Coherence Benchmarks",
        paragraphs=[
            ReportParagraph(
                paragraph_id="p_01",
                text="Coherence times under cryogenic conditions reached 100 microseconds [1], corroborating theoretical limits [2].",
                citation_ids=["cite_01", "cite_02"],
            )
        ],
    )
    return ResearchReport(
        title="Quantum Coherence and Error Mitigation",
        abstract="Analysis of quantum coherence scaling.",
        executive_summary="Hardware coherence benchmarks indicate viable surface codes.",
        methodology="Native epistemic stance synthesis.",
        sections=[section],
        citations=[cite_01, cite_02],
        metadata=ReportMetadata(
            topic="Quantum Computing",
            research_objective="Investigate physical error rates",
        ),
    )


# ---------------------------------------------------------------------------
# Test Cases
# ---------------------------------------------------------------------------


def test_01_request_validation_valid():
    """Verify NativeResearchRequest validates properly with correct parameters."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()
    req = NativeResearchRequest(
        topic="  Autonomous AI Agents  ",
        workspace_id=ws_id,
        job_id=job_id,
        max_perspectives=5,
        is_offline=True,
    )
    assert req.topic == "Autonomous AI Agents"  # Whitespace stripped
    assert req.workspace_id == ws_id
    assert req.job_id == job_id
    assert req.max_perspectives == 5
    assert req.budget.max_queries == 25  # Default budget


def test_02_request_validation_empty_whitespace_topic():
    """Verify empty or pure whitespace topic raises validation error."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()
    with pytest.raises(ValidationError):
        NativeResearchRequest(
            topic="   ",
            workspace_id=ws_id,
            job_id=job_id,
        )


def test_03_request_validation_max_perspectives_bounds():
    """Verify max_perspectives enforces ge=1 and le=10."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()
    with pytest.raises(ValidationError):
        NativeResearchRequest(
            topic="Valid Topic",
            workspace_id=ws_id,
            job_id=job_id,
            max_perspectives=0,
        )
    with pytest.raises(ValidationError):
        NativeResearchRequest(
            topic="Valid Topic",
            workspace_id=ws_id,
            job_id=job_id,
            max_perspectives=11,
        )


def test_04_runtime_context_separation_from_serializable_models():
    """Verify ResearchExecutionContext is a non-Pydantic runtime dataclass."""
    ws_id = uuid.uuid4()
    ctx = ResearchExecutionContext(workspace_id=ws_id)
    assert not isinstance(ctx, dict)
    assert not hasattr(ctx, "model_dump")
    assert not hasattr(ctx, "model_validate")
    assert ctx.drain_state == "idle"
    assert not ctx.is_cancelled()
    assert ctx.remaining_budget() == 300.0


def test_05_registry_registration_and_lookup_success():
    """Verify EngineRegistry can register and look up engines implementing protocol."""
    registry = EngineRegistry()

    class DummyEngine:
        async def execute_async(self, request, context):
            pass

    engine = DummyEngine()
    registry.register("native", engine)
    assert registry.has_engine("native")
    assert registry.has_engine("NATIVE")  # Normalized case
    assert registry.get("native") is engine
    assert registry.list_engines() == ["native"]


def test_06_registry_missing_engine_raises_engine_not_found():
    """Verify EngineRegistry raises EngineNotFoundError without silent fallback."""
    registry = EngineRegistry()
    with pytest.raises(EngineNotFoundError) as exc_info:
        registry.get("unknown_engine")
    assert "unknown_engine" in str(exc_info.value)


def test_07_registry_invalid_engine_registration():
    """Verify registering an object without execute_async raises EngineRegistrationError."""
    registry = EngineRegistry()
    with pytest.raises(EngineRegistrationError):
        registry.register("invalid", object())  # Missing execute_async
    with pytest.raises(EngineRegistrationError):
        registry.register("", object())  # Empty engine_type


def test_08_registry_duplicate_registration_without_overwrite():
    """Verify duplicate registration raises EngineRegistrationError unless overwrite=True."""
    registry = EngineRegistry()

    class DummyEngine:
        async def execute_async(self, request, context):
            pass

    e1 = DummyEngine()
    e2 = DummyEngine()
    registry.register("native", e1)
    with pytest.raises(EngineRegistrationError):
        registry.register("native", e2, overwrite=False)

    registry.register("native", e2, overwrite=True)
    assert registry.get("native") is e2


def test_09_registry_unregister_and_clear():
    """Verify unregister and clear operations."""
    registry = EngineRegistry()

    class DummyEngine:
        async def execute_async(self, request, context):
            pass

    registry.register("native", DummyEngine())
    assert registry.unregister("native") is True
    assert registry.unregister("native") is False
    assert not registry.has_engine("native")

    registry.register("storm", DummyEngine())
    registry.clear()
    assert registry.list_engines() == []


@pytest.mark.asyncio
async def test_10_e2_to_e6_pipeline_correct_ordering_and_execution():
    """Verify end-to-end orchestration calls E2 -> E3 -> E4 -> E5 -> E6 in strict order."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()
    call_order: List[str] = []

    # Mock components
    class MockPerspectiveEngine:
        async def discover_async(self, topic, **kwargs):
            call_order.append("E2")
            return make_sample_perspectives(topic)

    class MockPlanner:
        async def plan_async(self, topic, **kwargs):
            call_order.append("E3")
            return make_sample_plan(topic)

    class MockRetriever:
        async def retrieve_for_plan_async(self, plan, **kwargs):
            call_order.append("E4")
            return make_sample_evidence(ws_id)

    class MockSynthesizer:
        def synthesize(self, evidence, plan, perspectives, **kwargs):
            call_order.append("E5")
            return make_sample_knowledge(plan.plan_id)

    class MockReportBuilder:
        def build_report(self, knowledge, passages, plan, **kwargs):
            call_order.append("E6")
            return make_sample_report()

    orchestrator = NativeResearchOrchestrator(
        perspective_engine=MockPerspectiveEngine(),
        planner=MockPlanner(),
        retriever=MockRetriever(),
        knowledge_synthesizer=MockSynthesizer(),
        report_builder=MockReportBuilder(),
    )

    req = NativeResearchRequest(
        topic="Quantum Computing",
        workspace_id=ws_id,
        job_id=job_id,
        is_offline=True,
    )
    ctx = ResearchExecutionContext(workspace_id=ws_id, job_id=job_id)

    res = await orchestrator.execute_async(req, ctx)

    assert res.status == "completed"
    assert call_order == ["E2", "E3", "E4", "E5", "E6"]
    assert res.perspectives is not None
    assert res.plan is not None
    assert res.evidence is not None
    assert res.knowledge is not None
    assert res.report is not None


@pytest.mark.asyncio
async def test_11_e2_discovery_executes_exactly_once():
    """Verify perspective discovery executes exactly once during pipeline execution."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()
    e2_call_count = 0

    class MockPerspectiveEngine:
        async def discover_async(self, topic, **kwargs):
            nonlocal e2_call_count
            e2_call_count += 1
            return make_sample_perspectives(topic)

    class MockPlanner:
        async def plan_async(self, topic, **kwargs):
            return make_sample_plan(topic)

    class MockRetriever:
        async def retrieve_for_plan_async(self, plan, **kwargs):
            return make_sample_evidence(ws_id)

    class MockSynthesizer:
        def synthesize(self, **kwargs):
            return make_sample_knowledge("plan_id")

    class MockReportBuilder:
        def build_report(self, **kwargs):
            return make_sample_report()

    orchestrator = NativeResearchOrchestrator(
        perspective_engine=MockPerspectiveEngine(),
        planner=MockPlanner(),
        retriever=MockRetriever(),
        knowledge_synthesizer=MockSynthesizer(),
        report_builder=MockReportBuilder(),
    )

    req = NativeResearchRequest(topic="Topic", workspace_id=ws_id, job_id=job_id)
    ctx = ResearchExecutionContext(workspace_id=ws_id, job_id=job_id)

    await orchestrator.execute_async(req, ctx)
    assert e2_call_count == 1


@pytest.mark.asyncio
async def test_preliminary_source_discovery_precedes_perspectives_and_spends_shared_budget(monkeypatch):
    ws_id, job_id = uuid.uuid4(), uuid.uuid4()
    doc_id = uuid.uuid4()
    call_order: List[str] = []
    received_context: Dict[str, Any] = {}
    received_budget: Dict[str, Any] = {}
    preliminary = make_sample_evidence(ws_id).passages[0]

    class FakeSessionCM:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(orch_mod, "set_workspace_context", lambda s, w: asyncio.sleep(0))

    class MockPerspectiveEngine:
        async def discover_async(self, topic, **kwargs):
            call_order.append("perspectives")
            received_context.update(kwargs)
            return make_sample_perspectives(topic)

    class MockPlanner:
        async def plan_async(self, topic, **kwargs):
            call_order.append("planning")
            received_budget.update(kwargs)
            return make_sample_plan(topic)

    class MockRetriever:
        is_offline = True

        @staticmethod
        def create_acquisition_state():
            return {"operations_dispatched": 0, "query_cache": {}, "source_cache": {}}

        async def retrieve_for_task_async(self, **kwargs):
            call_order.append("preliminary")
            kwargs["acquisition_state"]["operations_dispatched"] += 1
            return [preliminary], [], 1

        async def retrieve_for_plan_async(self, plan, **kwargs):
            call_order.append("retrieval")
            received_context["initial_passages"] = kwargs.get("initial_passages")
            return make_sample_evidence(ws_id)

    orchestrator = NativeResearchOrchestrator(
        perspective_engine=MockPerspectiveEngine(),
        planner=MockPlanner(),
        retriever=MockRetriever(),
        knowledge_synthesizer=type("Synth", (), {"synthesize": lambda self, *a, **k: make_sample_knowledge(make_sample_plan("Quantum Computing").plan_id)})(),
        report_builder=type("Report", (), {"build_report": lambda self, *a, **k: make_sample_report()})(),
    )

    result = await orchestrator.execute_async(
        NativeResearchRequest(
            topic="Quantum Computing",
            workspace_id=ws_id,
            job_id=job_id,
            is_offline=True,
            budget=RetrievalBudget(max_queries=8),
        ),
        ResearchExecutionContext(
            workspace_id=ws_id,
            job_id=job_id,
            session_factory=FakeSessionCM,
            allowed_document_ids=(doc_id,),
        ),
    )

    assert result.status == "completed"
    assert call_order.index("preliminary") < call_order.index("perspectives")
    assert received_budget["budget"].max_queries == 7
    assert "untrusted data" in received_context["research_context"]
    assert received_context["initial_passages"] == [preliminary]


@pytest.mark.asyncio
async def test_preliminary_source_discovery_skipped_when_source_scope_ambiguous():
    ws_id, job_id = uuid.uuid4(), uuid.uuid4()
    call_order: List[str] = []
    received_budget: Dict[str, Any] = {}

    class MockPerspectiveEngine:
        async def discover_async(self, topic, **kwargs):
            call_order.append("perspectives")
            return make_sample_perspectives(topic)

    class MockPlanner:
        async def plan_async(self, topic, **kwargs):
            call_order.append("planning")
            received_budget.update(kwargs)
            return make_sample_plan(topic)

    class MockRetriever:
        web_provider = type("ProviderState", (), {"is_configured": True})()

        @staticmethod
        def create_acquisition_state():
            return {"operations_dispatched": 0, "query_cache": {}, "source_cache": {}}

        async def retrieve_for_task_async(self, **kwargs):
            call_order.append("preliminary")
            return [], [], 0

        async def retrieve_for_plan_async(self, plan, **kwargs):
            call_order.append("retrieval")
            return make_sample_evidence(ws_id)

    orchestrator = NativeResearchOrchestrator(
        perspective_engine=MockPerspectiveEngine(),
        planner=MockPlanner(),
        retriever=MockRetriever(),
        knowledge_synthesizer=type("Synth", (), {"synthesize": lambda self, *a, **k: make_sample_knowledge(make_sample_plan("Quantum Computing").plan_id)})(),
        report_builder=type("Report", (), {"build_report": lambda self, *a, **k: make_sample_report()})(),
    )

    result = await orchestrator.execute_async(
        NativeResearchRequest(
            topic="Quantum Computing",
            workspace_id=ws_id,
            job_id=job_id,
            budget=RetrievalBudget(max_queries=8),
        ),
        ResearchExecutionContext(workspace_id=ws_id, job_id=job_id),
    )

    assert result.status == "completed"
    assert "preliminary" not in call_order
    assert received_budget["budget"].max_queries == 8
    assert any("Preliminary source discovery was skipped" in w for w in result.warnings)


@pytest.mark.asyncio
async def test_12_perspective_set_propagated_into_e3():
    """Verify E2 PerspectiveSet is explicitly passed to planner via perspective_set parameter."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()
    sample_persp = make_sample_perspectives("Target Topic")
    received_persp = None

    class MockPerspectiveEngine:
        async def discover_async(self, topic, **kwargs):
            return sample_persp

    class MockPlanner:
        async def plan_async(self, topic, **kwargs):
            nonlocal received_persp
            received_persp = kwargs.get("perspective_set")
            return make_sample_plan(topic)

    class MockRetriever:
        async def retrieve_for_plan_async(self, plan, **kwargs):
            return make_sample_evidence(ws_id)

    class MockSynthesizer:
        def synthesize(self, **kwargs):
            return make_sample_knowledge("plan_id")

    class MockReportBuilder:
        def build_report(self, **kwargs):
            return make_sample_report()

    orchestrator = NativeResearchOrchestrator(
        perspective_engine=MockPerspectiveEngine(),
        planner=MockPlanner(),
        retriever=MockRetriever(),
        knowledge_synthesizer=MockSynthesizer(),
        report_builder=MockReportBuilder(),
    )

    req = NativeResearchRequest(topic="Target Topic", workspace_id=ws_id, job_id=job_id)
    ctx = ResearchExecutionContext(workspace_id=ws_id, job_id=job_id)

    await orchestrator.execute_async(req, ctx)
    assert received_persp is sample_persp


@pytest.mark.asyncio
async def test_13_e4_workspace_context_and_session_lifecycle(monkeypatch):
    """Verify E4 scopes an AsyncSession and calls set_workspace_context with workspace_id."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()

    session_opened = False
    session_closed = False
    context_ws_set = None

    class FakeSession:
        pass

    fake_session = FakeSession()

    class FakeSessionContextManager:
        async def __aenter__(self):
            nonlocal session_opened
            session_opened = True
            return fake_session

        async def __aexit__(self, exc_type, exc_val, exc_tb):
            nonlocal session_closed
            session_closed = True

    def fake_session_factory():
        return FakeSessionContextManager()

    async def fake_set_workspace_context(session, workspace_id):
        nonlocal context_ws_set
        context_ws_set = workspace_id

    # Monkeypatch set_workspace_context in orchestrator module
    import app.engine.native.orchestrator.orchestrator as orch_mod
    monkeypatch.setattr(orch_mod, "set_workspace_context", fake_set_workspace_context)

    session_seen_by_retriever = None

    class MockRetriever:
        async def retrieve_for_plan_async(self, plan, session=None, **kwargs):
            nonlocal session_seen_by_retriever
            session_seen_by_retriever = session
            return make_sample_evidence(ws_id)

    orchestrator = NativeResearchOrchestrator(
        perspective_engine=None,
        planner=None,
        retriever=MockRetriever(),
        knowledge_synthesizer=None,
        report_builder=None,
    )
    # Stub earlier/later stages
    monkeypatch.setattr(orchestrator.perspective_engine, "discover_async", lambda **k: asyncio.sleep(0, make_sample_perspectives()))
    monkeypatch.setattr(orchestrator.planner, "plan_async", lambda **k: asyncio.sleep(0, make_sample_plan()))
    monkeypatch.setattr(orchestrator.knowledge_synthesizer, "synthesize", lambda **k: make_sample_knowledge("p"))
    monkeypatch.setattr(orchestrator.report_builder, "build_report", lambda **k: make_sample_report())

    req = NativeResearchRequest(topic="Topic", workspace_id=ws_id, job_id=job_id)
    ctx = ResearchExecutionContext(
        workspace_id=ws_id,
        job_id=job_id,
        session_factory=fake_session_factory,
    )

    await orchestrator.execute_async(req, ctx)

    assert session_opened is True
    assert session_closed is True
    assert context_ws_set == ws_id
    assert session_seen_by_retriever is fake_session


@pytest.mark.asyncio
async def test_14_e4_session_closed_before_e5(monkeypatch):
    """Verify that E4's AsyncSession is closed BEFORE Stage E5 begins."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()
    session_state_during_e5 = None
    is_session_active = False

    class FakeSessionContextManager:
        async def __aenter__(self):
            nonlocal is_session_active
            is_session_active = True
            return self

        async def __aexit__(self, *args):
            nonlocal is_session_active
            is_session_active = False

    import app.engine.native.orchestrator.orchestrator as orch_mod
    monkeypatch.setattr(orch_mod, "set_workspace_context", lambda s, w: asyncio.sleep(0))

    class MockRetriever:
        async def retrieve_for_plan_async(self, *args, **kwargs):
            return make_sample_evidence(ws_id)

    class MockSynthesizer:
        def synthesize(self, *args, **kwargs):
            nonlocal session_state_during_e5
            session_state_during_e5 = is_session_active
            return make_sample_knowledge("p")

    orchestrator = NativeResearchOrchestrator(
        retriever=MockRetriever(),
        knowledge_synthesizer=MockSynthesizer(),
    )
    monkeypatch.setattr(orchestrator.perspective_engine, "discover_async", lambda **k: asyncio.sleep(0, make_sample_perspectives()))
    monkeypatch.setattr(orchestrator.planner, "plan_async", lambda **k: asyncio.sleep(0, make_sample_plan()))
    monkeypatch.setattr(orchestrator.report_builder, "build_report", lambda **k: make_sample_report())

    req = NativeResearchRequest(topic="Topic", workspace_id=ws_id, job_id=job_id)
    ctx = ResearchExecutionContext(
        workspace_id=ws_id,
        job_id=job_id,
        session_factory=FakeSessionContextManager,
    )

    await orchestrator.execute_async(req, ctx)
    assert session_state_during_e5 is False  # Must be closed before E5 begins!


@pytest.mark.asyncio
async def test_15_e4_execution_without_session_factory(monkeypatch):
    """Verify orchestrator runs cleanly when session_factory is None (pure offline/mock)."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()

    orchestrator = NativeResearchOrchestrator()
    monkeypatch.setattr(orchestrator.perspective_engine, "discover_async", lambda **k: asyncio.sleep(0, make_sample_perspectives()))
    monkeypatch.setattr(orchestrator.planner, "plan_async", lambda **k: asyncio.sleep(0, make_sample_plan()))
    monkeypatch.setattr(orchestrator.retriever, "retrieve_for_plan_async", lambda **k: asyncio.sleep(0, make_sample_evidence(ws_id)))
    monkeypatch.setattr(orchestrator.knowledge_synthesizer, "synthesize", lambda **k: make_sample_knowledge("p"))
    monkeypatch.setattr(orchestrator.report_builder, "build_report", lambda **k: make_sample_report())

    req = NativeResearchRequest(topic="Topic", workspace_id=ws_id, job_id=job_id)
    ctx = ResearchExecutionContext(workspace_id=ws_id, job_id=job_id, session_factory=None)

    res = await orchestrator.execute_async(req, ctx)
    assert res.status == "completed"


@pytest.mark.asyncio
async def test_16_event_emission_and_naming(monkeypatch):
    """Verify on_event callback receives proper event names and stages."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()
    emitted_events: List[NativeResearchEvent] = []

    def on_event(ev: NativeResearchEvent):
        emitted_events.append(ev)

    orchestrator = NativeResearchOrchestrator()
    monkeypatch.setattr(orchestrator.perspective_engine, "discover_async", lambda **k: asyncio.sleep(0, make_sample_perspectives()))
    monkeypatch.setattr(orchestrator.planner, "plan_async", lambda **k: asyncio.sleep(0, make_sample_plan()))
    monkeypatch.setattr(orchestrator.retriever, "retrieve_for_plan_async", lambda **k: asyncio.sleep(0, make_sample_evidence(ws_id)))
    monkeypatch.setattr(orchestrator.knowledge_synthesizer, "synthesize", lambda **k: make_sample_knowledge("p"))
    monkeypatch.setattr(orchestrator.report_builder, "build_report", lambda **k: make_sample_report())

    req = NativeResearchRequest(topic="Quantum Coherence", workspace_id=ws_id, job_id=job_id)
    ctx = ResearchExecutionContext(workspace_id=ws_id, job_id=job_id, on_event=on_event)

    await orchestrator.execute_async(req, ctx)

    event_types = [e.event_type for e in emitted_events]
    assert "stage_started" in event_types
    assert "stage_completed" in event_types
    assert "source_discovered" in event_types
    assert "native_report_ready" in event_types
    # Must NEVER emit legacy article_generated
    assert "article_generated" not in event_types


@pytest.mark.asyncio
async def test_17_native_report_ready_event_semantics(monkeypatch):
    """Verify native_report_ready emits generic stage progress with summary payload."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()
    report_events: List[NativeResearchEvent] = []

    def on_event(ev: NativeResearchEvent):
        if ev.event_type == "native_report_ready":
            report_events.append(ev)

    orchestrator = NativeResearchOrchestrator()
    monkeypatch.setattr(orchestrator.perspective_engine, "discover_async", lambda **k: asyncio.sleep(0, make_sample_perspectives()))
    monkeypatch.setattr(orchestrator.planner, "plan_async", lambda **k: asyncio.sleep(0, make_sample_plan()))
    monkeypatch.setattr(orchestrator.retriever, "retrieve_for_plan_async", lambda **k: asyncio.sleep(0, make_sample_evidence(ws_id)))
    monkeypatch.setattr(orchestrator.knowledge_synthesizer, "synthesize", lambda **k: make_sample_knowledge("p"))
    monkeypatch.setattr(orchestrator.report_builder, "build_report", lambda **k: make_sample_report())

    req = NativeResearchRequest(topic="Topic", workspace_id=ws_id, job_id=job_id)
    ctx = ResearchExecutionContext(workspace_id=ws_id, job_id=job_id, on_event=on_event)

    await orchestrator.execute_async(req, ctx)

    assert len(report_events) == 1
    ev = report_events[0]
    assert ev.stage == "report_generation"
    assert "title" in ev.payload
    assert "sections_count" in ev.payload
    assert "citations_count" in ev.payload
    # Ensure full article or sensitive data is not leaked in Redis event payload
    assert "article_text" not in ev.payload
    assert "article" not in ev.payload


@pytest.mark.asyncio
async def test_18_source_discovered_events_distinguish_web_and_local(monkeypatch):
    """Verify source_discovered omits url for local docs and includes url for web."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()
    source_events: List[NativeResearchEvent] = []

    def on_event(ev: NativeResearchEvent):
        if ev.event_type == "source_discovered":
            source_events.append(ev)

    orchestrator = NativeResearchOrchestrator()
    monkeypatch.setattr(orchestrator.perspective_engine, "discover_async", lambda **k: asyncio.sleep(0, make_sample_perspectives()))
    monkeypatch.setattr(orchestrator.planner, "plan_async", lambda **k: asyncio.sleep(0, make_sample_plan()))
    monkeypatch.setattr(orchestrator.retriever, "retrieve_for_plan_async", lambda **k: asyncio.sleep(0, make_sample_evidence(ws_id)))
    monkeypatch.setattr(orchestrator.knowledge_synthesizer, "synthesize", lambda **k: make_sample_knowledge("p"))
    monkeypatch.setattr(orchestrator.report_builder, "build_report", lambda **k: make_sample_report())

    req = NativeResearchRequest(topic="Topic", workspace_id=ws_id, job_id=job_id)
    ctx = ResearchExecutionContext(workspace_id=ws_id, job_id=job_id, on_event=on_event)

    await orchestrator.execute_async(req, ctx)

    assert len(source_events) == 2
    local_ev = [e for e in source_events if e.payload.get("source_type") == "local_document"][0]
    web_ev = [e for e in source_events if e.payload.get("source_type") == "web"][0]

    # Local document: document_id and chunk_id present, url absent
    assert "document_id" in local_ev.payload
    assert "chunk_id" in local_ev.payload
    assert "url" not in local_ev.payload

    # Web document: url present
    assert web_ev.payload.get("url") == "https://arxiv.org/abs/2301.00001"


@pytest.mark.asyncio
async def test_19_complete_report_and_citation_preservation(monkeypatch):
    """Verify complete ReportCitation objects and evidence provenance are preserved."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()
    sample_report = make_sample_report()

    orchestrator = NativeResearchOrchestrator()
    monkeypatch.setattr(orchestrator.perspective_engine, "discover_async", lambda **k: asyncio.sleep(0, make_sample_perspectives()))
    monkeypatch.setattr(orchestrator.planner, "plan_async", lambda **k: asyncio.sleep(0, make_sample_plan()))
    monkeypatch.setattr(orchestrator.retriever, "retrieve_for_plan_async", lambda **k: asyncio.sleep(0, make_sample_evidence(ws_id)))
    monkeypatch.setattr(orchestrator.knowledge_synthesizer, "synthesize", lambda **k: make_sample_knowledge("p"))
    monkeypatch.setattr(orchestrator.report_builder, "build_report", lambda **k: sample_report)

    req = NativeResearchRequest(topic="Topic", workspace_id=ws_id, job_id=job_id)
    ctx = ResearchExecutionContext(workspace_id=ws_id, job_id=job_id)

    res = await orchestrator.execute_async(req, ctx)
    assert res.report is sample_report
    assert len(res.report.citations) == 2
    # Verify unflattened original ReportCitation attributes
    cite = res.report.citations[0]
    assert cite.evidence_id == "ev_local_01"
    assert cite.claim_ids == ["clm_01"]
    assert cite.marker == "[1]"


@pytest.mark.asyncio
async def test_20_cancellation_before_execution_initialization():
    """Verify cancellation before execution starts returns cancelled status with zero work done."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()

    orchestrator = NativeResearchOrchestrator()
    req = NativeResearchRequest(topic="Topic", workspace_id=ws_id, job_id=job_id)
    ctx = ResearchExecutionContext(workspace_id=ws_id, job_id=job_id)
    ctx.cancellation_event.set()  # Cancelled before start

    res = await orchestrator.execute_async(req, ctx)
    assert res.status == "cancelled"
    assert res.error_code == "JOB_CANCELLED"
    assert res.perspectives is None
    assert res.plan is None
    assert res.evidence is None


@pytest.mark.asyncio
async def test_21_cancellation_between_stages_preserves_completed_perspectives(monkeypatch):
    """Verify cancellation between stages aborts future work but retains completed stages."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()

    orchestrator = NativeResearchOrchestrator()

    async def cancel_during_e2(**kwargs):
        # Completes E2 then signals cancellation
        persp = make_sample_perspectives()
        ctx.cancellation_event.set()
        return persp

    monkeypatch.setattr(orchestrator.perspective_engine, "discover_async", cancel_during_e2)
    e3_called = False

    async def mock_plan(**kwargs):
        nonlocal e3_called
        e3_called = True
        return make_sample_plan()

    monkeypatch.setattr(orchestrator.planner, "plan_async", mock_plan)

    req = NativeResearchRequest(topic="Topic", workspace_id=ws_id, job_id=job_id)
    ctx = ResearchExecutionContext(workspace_id=ws_id, job_id=job_id)

    res = await orchestrator.execute_async(req, ctx)
    assert res.status == "cancelled"
    assert res.error_code == "JOB_CANCELLED"
    assert res.perspectives is not None  # E2 completed before cancellation check
    assert res.plan is None  # E3 was cancelled before running
    assert e3_called is False


@pytest.mark.asyncio
async def test_22_cancellation_after_e4_preserves_evidence(monkeypatch):
    """Verify cancellation after E4 preserves perspectives, plan, and evidence."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()

    orchestrator = NativeResearchOrchestrator()
    monkeypatch.setattr(orchestrator.perspective_engine, "discover_async", lambda **k: asyncio.sleep(0, make_sample_perspectives()))
    monkeypatch.setattr(orchestrator.planner, "plan_async", lambda **k: asyncio.sleep(0, make_sample_plan()))

    async def mock_retriever(**kwargs):
        ev = make_sample_evidence(ws_id)
        ctx.cancellation_event.set()  # Signal cancellation after retrieval
        return ev

    monkeypatch.setattr(orchestrator.retriever, "retrieve_for_plan_async", mock_retriever)
    e5_called = False

    def mock_synthesize(**kwargs):
        nonlocal e5_called
        e5_called = True
        return make_sample_knowledge("p")

    monkeypatch.setattr(orchestrator.knowledge_synthesizer, "synthesize", mock_synthesize)

    req = NativeResearchRequest(topic="Topic", workspace_id=ws_id, job_id=job_id)
    ctx = ResearchExecutionContext(workspace_id=ws_id, job_id=job_id)

    res = await orchestrator.execute_async(req, ctx)
    assert res.status == "cancelled"
    assert res.perspectives is not None
    assert res.plan is not None
    assert res.evidence is not None
    assert res.knowledge is None
    assert e5_called is False


@pytest.mark.asyncio
async def test_23_cooperative_cancellation_in_blocking_e5():
    """Verify cooperative cancellation inside synchronous blocking thread cleanly exits."""
    orchestrator = NativeResearchOrchestrator()
    ctx = ResearchExecutionContext(
        workspace_id=uuid.uuid4(),
        drain_grace_period_seconds=1.0,
    )

    def blocking_work(cancellation_token=None, **kwargs):
        for _ in range(50):
            if cancellation_token and cancellation_token():
                raise OrchestratorCancellationError("Cooperative thread cancellation acknowledged.")
            time.sleep(0.02)
        return "finished"

    # Start task and cancel quickly
    async def run_stage():
        return await orchestrator._run_blocking_stage(
            fn=blocking_work,
            kwargs={"cancellation_token": ctx.cancellation_event.is_set},
            stage_name="test_blocking",
            context=ctx,
        )

    task = asyncio.create_task(run_stage())
    await asyncio.sleep(0.04)
    ctx.cancellation_event.set()

    with pytest.raises(OrchestratorCancellationError):
        await task

    assert ctx.drain_state == "terminated"
    assert ctx.active_thread_future is None


@pytest.mark.asyncio
async def test_24_thread_drain_timeout_behavior():
    """Verify when a thread does not terminate in grace period, drain_state is drain_timed_out."""
    orchestrator = NativeResearchOrchestrator()
    ctx = ResearchExecutionContext(
        workspace_id=uuid.uuid4(),
        drain_grace_period_seconds=0.05,  # Very short grace period
    )

    def stubborn_worker():
        # Ignores cancellation and sleeps 0.3s
        time.sleep(0.3)
        return "done"

    thread_task = asyncio.create_task(asyncio.to_thread(stubborn_worker))
    ctx.active_thread_future = thread_task

    # Call _drain_thread with wait_for_completion=False to verify intermediate state
    await orchestrator._drain_thread(ctx, wait_for_completion=False)

    assert ctx.drain_state == "drain_timed_out"
    assert ctx.active_thread_future is thread_task
    assert not thread_task.done()

    # Clean up by awaiting future to avoid dangling thread
    await thread_task


@pytest.mark.asyncio
async def test_25_no_false_thread_termination_claims():
    """Verify orchestrator does not report terminated until the future has completed."""
    orchestrator = NativeResearchOrchestrator()
    ctx = ResearchExecutionContext(
        workspace_id=uuid.uuid4(),
        drain_grace_period_seconds=0.02,
    )

    is_running = True

    def slow_worker():
        while is_running:
            time.sleep(0.01)

    thread_task = asyncio.create_task(asyncio.to_thread(slow_worker))
    ctx.active_thread_future = thread_task

    await orchestrator._drain_thread(ctx, wait_for_completion=False)
    assert ctx.drain_state != "terminated"
    assert ctx.drain_state == "drain_timed_out"

    # Stop worker and await completion
    is_running = False
    await thread_task

    # Now verify drain sets terminated
    await orchestrator._drain_thread(ctx, wait_for_completion=True)
    assert ctx.drain_state == "terminated"


@pytest.mark.asyncio
async def test_26_no_downstream_work_after_cancellation(monkeypatch):
    """Verify no stages are executed after a stage cancellation error."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()

    orchestrator = NativeResearchOrchestrator()
    monkeypatch.setattr(
        orchestrator.perspective_engine,
        "discover_async",
        lambda **k: asyncio.sleep(0, make_sample_perspectives()),
    )

    async def cancelling_planner(**kwargs):
        raise OrchestratorCancellationError("Cancelled during planning.")

    monkeypatch.setattr(orchestrator.planner, "plan_async", cancelling_planner)

    e4_ran = False

    async def mock_e4(**kwargs):
        nonlocal e4_ran
        e4_ran = True
        return make_sample_evidence(ws_id)

    monkeypatch.setattr(
        orchestrator.retriever,
        "retrieve_for_plan_async",
        mock_e4,
    )

    req = NativeResearchRequest(topic="Topic", workspace_id=ws_id, job_id=job_id)
    ctx = ResearchExecutionContext(workspace_id=ws_id, job_id=job_id)

    res = await orchestrator.execute_async(req, ctx)
    assert res.status == "cancelled"
    assert e4_ran is False


@pytest.mark.asyncio
async def test_27_deadline_timeout_before_and_during_execution(monkeypatch):
    """Verify total timeout enforcement triggers failed status with EXECUTION_TIMEOUT."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()

    orchestrator = NativeResearchOrchestrator()

    # Pre-expired deadline
    req = NativeResearchRequest(topic="Topic", workspace_id=ws_id, job_id=job_id)
    ctx = ResearchExecutionContext(
        workspace_id=ws_id,
        job_id=job_id,
        deadline_monotonic=time.monotonic() - 10.0,  # Expired
    )

    res = await orchestrator.execute_async(req, ctx)
    assert res.status == "failed"
    assert res.error_code == "EXECUTION_TIMEOUT"


@pytest.mark.asyncio
async def test_28_failure_propagation_and_sanitized_errors(monkeypatch):
    """Verify unexpected stage failures redact API keys and system paths."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()

    orchestrator = NativeResearchOrchestrator()

    async def failing_planner(**kwargs):
        raise RuntimeError("OpenAI failed with sk-1234567890abcdef12345 at C:\\Users\\HP\\secret\\file.py")

    monkeypatch.setattr(
        orchestrator.perspective_engine,
        "discover_async",
        lambda **k: asyncio.sleep(0, make_sample_perspectives()),
    )
    monkeypatch.setattr(orchestrator.planner, "plan_async", failing_planner)

    req = NativeResearchRequest(topic="Topic", workspace_id=ws_id, job_id=job_id)
    ctx = ResearchExecutionContext(workspace_id=ws_id, job_id=job_id)

    res = await orchestrator.execute_async(req, ctx)
    assert res.status == "failed"
    assert res.error_code == "EXECUTION_FAILURE"
    assert any("[REDACTED_API_KEY]" in w for w in res.warnings)
    assert any("[SYSTEM_PATH]" in w for w in res.warnings)
    assert not any("sk-1234567890abcdef12345" in w for w in res.warnings)


@pytest.mark.asyncio
async def test_29_concurrent_execution_isolation(monkeypatch):
    """Verify two concurrent orchestrator executions maintain isolated contexts and results."""
    ws_1 = uuid.uuid4()
    job_1 = uuid.uuid4()
    ws_2 = uuid.uuid4()
    job_2 = uuid.uuid4()

    orchestrator = NativeResearchOrchestrator()

    monkeypatch.setattr(
        orchestrator.perspective_engine,
        "discover_async",
        lambda topic, **k: asyncio.sleep(0.01, make_sample_perspectives(topic)),
    )
    monkeypatch.setattr(
        orchestrator.planner,
        "plan_async",
        lambda topic, **k: asyncio.sleep(0.01, make_sample_plan(topic)),
    )
    monkeypatch.setattr(
        orchestrator.retriever,
        "retrieve_for_plan_async",
        lambda **k: asyncio.sleep(0.01, make_sample_evidence(k.get("workspace_id"))),
    )
    monkeypatch.setattr(
        orchestrator.knowledge_synthesizer,
        "synthesize",
        lambda plan, **k: make_sample_knowledge(plan.plan_id),
    )
    monkeypatch.setattr(
        orchestrator.report_builder,
        "build_report",
        lambda **k: make_sample_report(),
    )

    req1 = NativeResearchRequest(topic="Topic A", workspace_id=ws_1, job_id=job_1)
    ctx1 = ResearchExecutionContext(workspace_id=ws_1, job_id=job_1)

    req2 = NativeResearchRequest(topic="Topic B", workspace_id=ws_2, job_id=job_2)
    ctx2 = ResearchExecutionContext(workspace_id=ws_2, job_id=job_2)

    res1, res2 = await asyncio.gather(
        orchestrator.execute_async(req1, ctx1),
        orchestrator.execute_async(req2, ctx2),
    )

    assert res1.job_id == job_1
    assert res1.workspace_id == ws_1
    assert res1.perspectives.topic == "Topic A"

    assert res2.job_id == job_2
    assert res2.workspace_id == ws_2
    assert res2.perspectives.topic == "Topic B"


def test_30_no_forbidden_imports_ast_check():
    """Verify app/engine/native/orchestrator has ZERO forbidden imports.

    Strictly forbids: knowledge_storm, Stanford STORM, Co-STORM, DSPy, LangChain.
    """
    orch_dir = Path("app/engine/native/orchestrator")
    forbidden = ["knowledge_storm", "dspy", "langchain", "storm_wiki", "collaborative_storm"]

    for py_file in orch_dir.glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    for f in forbidden:
                        assert f not in alias.name, f"Forbidden import '{alias.name}' in {py_file.name}"
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                for f in forbidden:
                    assert f not in mod, f"Forbidden import from '{mod}' in {py_file.name}"


@pytest.mark.asyncio
async def test_31_empty_retrieval_and_empty_knowledge_resilience(monkeypatch):
    """Verify orchestrator gracefully recovers when retrieval produces empty evidence and empty knowledge."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()
    orchestrator = NativeResearchOrchestrator()

    monkeypatch.setattr(
        orchestrator.perspective_engine,
        "discover_async",
        lambda topic, **k: asyncio.sleep(0.01, make_sample_perspectives(topic)),
    )
    monkeypatch.setattr(
        orchestrator.planner,
        "plan_async",
        lambda topic, **k: asyncio.sleep(0.01, make_sample_plan(topic)),
    )
    monkeypatch.setattr(
        orchestrator.retriever,
        "retrieve_for_plan_async",
        lambda **k: asyncio.sleep(0.01, EvaluatedEvidenceCollection(objective="Empty Topic", passages=[], warnings=["No docs found"])),
    )

    req = NativeResearchRequest(topic="Empty Topic", workspace_id=ws_id, job_id=job_id, is_offline=True)
    ctx = ResearchExecutionContext(workspace_id=ws_id, job_id=job_id)

    res = await orchestrator.execute_async(req, ctx)
    assert res.status == "completed"
    assert res.report is not None
    assert res.evidence is not None
    assert len(res.evidence.passages) == 0
    assert res.draft_article is not None
    assert "Research Report" in res.report.title


@pytest.mark.asyncio
async def test_32_gap_backfilling_evidence_and_knowledge_synchronization(monkeypatch):
    """Verify autonomous gap backfilling properly updates passages, source_counts, stats, and re-synthesizes knowledge."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()
    orchestrator = NativeResearchOrchestrator()

    monkeypatch.setattr(
        orchestrator.perspective_engine,
        "discover_async",
        lambda topic, **k: asyncio.sleep(0.01, make_sample_perspectives(topic)),
    )
    monkeypatch.setattr(
        orchestrator.planner,
        "plan_async",
        lambda topic, **k: asyncio.sleep(0.01, make_sample_plan(topic)),
    )
    initial_ev = make_sample_evidence(ws_id)
    monkeypatch.setattr(
        orchestrator.retriever,
        "retrieve_for_plan_async",
        lambda **k: asyncio.sleep(0.01, initial_ev),
    )

    # Mock backfiller to return an extra web passage
    extra_passage = EvidencePassage(
        evidence_id="ev_backfill_03",
        text="Backfilled evidence resolves critical gap.",
        source=EvidenceSource(
            source_type=SourceType.WEB,
            url="https://nature.com/articles/q123",
            title="Nature Physics Article",
            domain="nature.com",
        ),
        retrieval_score=0.91,
        retrieval_method="gap_backfill",
        query="backfill query",
    )
    augmented = list(initial_ev.passages) + [extra_passage]

    from app.engine.native.coverage.models import (
        CoverageAssessmentSummary,
        CoverageMetrics,
        GapCategory,
        GapSeverity,
        ResearchGapRecord,
    )
    from app.engine.native.backfilling.models import GapBackfillingSummary, BackfillTerminationReason

    cov_summary = CoverageAssessmentSummary(
        topic="Quantum Coherence",
        metrics=CoverageMetrics(
            composite_coverage_score=0.88,
            dimension_investigation_ratio=1.0,
            perspective_coverage_ratio=1.0,
            evidence_density_score=0.9,
            gap_severity_index=0.1,
            total_identified_dimensions=2,
            investigated_dimensions=2,
            uninvestigated_dimensions=0,
            total_gaps_detected=1,
            critical_gaps_count=0,
            non_critical_gaps_count=1,
        ),
        gaps=[],
    )
    bf_summary = GapBackfillingSummary(
        execution_status="completed",
        initial_gaps_count=1,
        initial_coverage_score=0.5,
        rounds_executed=1,
        passages_retrieved_count=1,
        gaps_resolved_count=1,
        post_backfill_coverage_score=0.88,
        termination_reason=BackfillTerminationReason.MAX_ROUNDS_REACHED,
    )

    class DummyBackfiller:
        async def backfill_async(self, **kwargs):
            return augmented, cov_summary, bf_summary

    orchestrator.gap_backfiller = DummyBackfiller()

    # Pre-backfill coverage assessment has 1 gap to trigger backfill
    from app.engine.native.coverage.assessor import NativeCoverageAssessor
    pre_cov = CoverageAssessmentSummary(
        topic="Quantum Coherence",
        metrics=CoverageMetrics(
            composite_coverage_score=0.5,
            dimension_investigation_ratio=0.5,
            perspective_coverage_ratio=0.5,
            evidence_density_score=0.5,
            gap_severity_index=0.6,
            total_identified_dimensions=2,
            investigated_dimensions=1,
            uninvestigated_dimensions=1,
            total_gaps_detected=1,
            critical_gaps_count=1,
            non_critical_gaps_count=0,
        ),
        gaps=[
            ResearchGapRecord(
                gap_id="gap_01",
                category=GapCategory.MISSING_DIMENSION,
                severity=GapSeverity.CRITICAL,
                title="Missing Cryo",
                description="Missing Cryo analysis",
                why_it_matters="Critical for temperature stabilization",
                suggested_direction="Query cryo telemetry",
            )
        ],
    )
    monkeypatch.setattr(NativeCoverageAssessor, "assess", lambda *args, **kwargs: pre_cov)

    req = NativeResearchRequest(topic="Quantum Coherence", workspace_id=ws_id, job_id=job_id)
    ctx = ResearchExecutionContext(workspace_id=ws_id, job_id=job_id)

    res = await orchestrator.execute_async(req, ctx)
    assert res.status == "completed"
    assert len(res.evidence.passages) == 3
    assert res.evidence.source_counts["web"] == 2
    assert res.evidence.source_counts["local_document"] == 1
    assert res.evidence.source_counts["unique_domains"] == 3
    assert res.evidence.retrieval_stats["backfilled_passages_count"] == 1
    assert res.gap_backfilling is not None
    assert "gap_backfilling" in res.report.metadata.audit_metadata


@pytest.mark.asyncio
async def test_33_post_report_failure_preserves_draft_article_and_artifacts(monkeypatch):
    """Verify that an unexpected failure after report generation preserves draft_article, report, and partial artifacts."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()
    orchestrator = NativeResearchOrchestrator()

    monkeypatch.setattr(
        orchestrator.perspective_engine,
        "discover_async",
        lambda topic, **k: asyncio.sleep(0.01, make_sample_perspectives(topic)),
    )
    monkeypatch.setattr(
        orchestrator.planner,
        "plan_async",
        lambda topic, **k: asyncio.sleep(0.01, make_sample_plan(topic)),
    )
    monkeypatch.setattr(
        orchestrator.retriever,
        "retrieve_for_plan_async",
        lambda **k: asyncio.sleep(0.01, make_sample_evidence(ws_id)),
    )
    monkeypatch.setattr(
        orchestrator.knowledge_synthesizer,
        "synthesize",
        lambda plan, **k: make_sample_knowledge(plan.plan_id),
    )

    base_report = make_sample_report()
    base_report = base_report.model_copy(update={"draft_article": "# Preserved Draft\n\nContent here."})
    monkeypatch.setattr(
        orchestrator.report_builder,
        "build_report",
        lambda **k: base_report,
    )

    # Force an unexpected failure in post-report event emission (native_report_ready)
    def explode_on_ready(context, event_type, stage, message, payload=None):
        if event_type == "native_report_ready":
            raise RuntimeError("Post-report telemetry crashed with sk-abcdef1234567890 at /var/secrets/tokens")

    monkeypatch.setattr(orchestrator, "_emit_event", explode_on_ready)

    req = NativeResearchRequest(topic="Quantum Coherence", workspace_id=ws_id, job_id=job_id)
    ctx = ResearchExecutionContext(workspace_id=ws_id, job_id=job_id)

    res = await orchestrator.execute_async(req, ctx)
    assert res.status == "failed"
    assert res.error_code == "EXECUTION_FAILURE"
    assert res.draft_article == "# Preserved Draft\n\nContent here."
    assert res.report is not None
    assert res.report.title == base_report.title
    assert res.evidence is not None
    assert res.knowledge is not None
    assert any("[REDACTED_API_KEY]" in w for w in res.warnings)


@pytest.mark.asyncio
async def test_34_post_report_e9_metadata_bidirectional_synchronization(monkeypatch):
    """Verify that E9 fallback assessment objects in orchestrator are synchronized into report.metadata.audit_metadata."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()
    orchestrator = NativeResearchOrchestrator()

    monkeypatch.setattr(
        orchestrator.perspective_engine,
        "discover_async",
        lambda topic, **k: asyncio.sleep(0.01, make_sample_perspectives(topic)),
    )
    monkeypatch.setattr(
        orchestrator.planner,
        "plan_async",
        lambda topic, **k: asyncio.sleep(0.01, make_sample_plan(topic)),
    )
    monkeypatch.setattr(
        orchestrator.retriever,
        "retrieve_for_plan_async",
        lambda **k: asyncio.sleep(0.01, make_sample_evidence(ws_id)),
    )
    monkeypatch.setattr(
        orchestrator.knowledge_synthesizer,
        "synthesize",
        lambda plan, **k: make_sample_knowledge(plan.plan_id),
    )

    # Report builder returns clean report WITHOUT E9 keys
    report_no_e9 = make_sample_report()
    assert "evidence_quality_assessment" not in report_no_e9.metadata.audit_metadata
    monkeypatch.setattr(
        orchestrator.report_builder,
        "build_report",
        lambda **k: report_no_e9,
    )

    req = NativeResearchRequest(topic="Quantum Coherence", workspace_id=ws_id, job_id=job_id)
    ctx = ResearchExecutionContext(workspace_id=ws_id, job_id=job_id)

    res = await orchestrator.execute_async(req, ctx)
    assert res.status == "completed"
    assert res.evidence_assessment is not None
    assert res.claim_verification is not None
    assert res.coverage_assessment is not None

    # Verify bidirectional synchronization into report audit_metadata
    audit = res.report.metadata.audit_metadata
    assert "evidence_quality_assessment" in audit
    assert "claim_verification" in audit
    assert "coverage_assessment" in audit
    assert audit["evidence_quality_assessment"]["overall_evidence_quality_score"] == res.evidence_assessment.overall_evidence_quality_score


@pytest.mark.asyncio
async def test_35_cancellation_and_timeout_preserve_all_intermediate_artifacts(monkeypatch):
    """Verify cancellation and timeouts preserve intermediate artifacts, draft article, and assessments."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()
    orchestrator = NativeResearchOrchestrator()

    monkeypatch.setattr(
        orchestrator.perspective_engine,
        "discover_async",
        lambda topic, **k: asyncio.sleep(0.01, make_sample_perspectives(topic)),
    )
    monkeypatch.setattr(
        orchestrator.planner,
        "plan_async",
        lambda topic, **k: asyncio.sleep(0.01, make_sample_plan(topic)),
    )
    monkeypatch.setattr(
        orchestrator.retriever,
        "retrieve_for_plan_async",
        lambda **k: asyncio.sleep(0.01, make_sample_evidence(ws_id)),
    )
    monkeypatch.setattr(
        orchestrator.knowledge_synthesizer,
        "synthesize",
        lambda plan, **k: make_sample_knowledge(plan.plan_id),
    )

    base_report = make_sample_report()
    base_report = base_report.model_copy(update={"draft_article": "# Draft To Preserve"})
    monkeypatch.setattr(
        orchestrator.report_builder,
        "build_report",
        lambda **k: base_report,
    )

    # Cancel right after report is generated
    def emit_and_cancel(context, event_type, stage, message, payload=None):
        if event_type == "stage_completed" and stage == "report_generation":
            raise OrchestratorCancellationError("User aborted research.")

    monkeypatch.setattr(orchestrator, "_emit_event", emit_and_cancel)

    req = NativeResearchRequest(topic="Quantum Coherence", workspace_id=ws_id, job_id=job_id)
    ctx = ResearchExecutionContext(workspace_id=ws_id, job_id=job_id)

    res = await orchestrator.execute_async(req, ctx)
    assert res.status == "cancelled"
    assert res.error_code == "JOB_CANCELLED"
    assert res.draft_article == "# Draft To Preserve"
    assert res.report is not None
    assert res.evidence is not None
    assert res.knowledge is not None


