"""Focused regression-test source for AXIOM Native Phase 03 completion.

NOTE: Prepared for source verification; not executed in this task per strict execution restrictions.

Covers:
1. Global request admission across multiple research stages.
2. Rejection of operations after request-budget exhaustion.
3. Failed requests consuming applicable capacity.
4. Retry admission and accounting.
5. Reservation and settlement behavior.
6. Protection of final-stage capacity.
7. Unknown provider usage.
8. Cancellation before provider dispatch.
9. Bounded operation-specific context.
10. Preservation of evidence identifiers.
11. Claim-specific supporting and opposing evidence selection.
12. Pending evidence surviving a bounded provisional update.
13. Incremental knowledge updates preserving earlier claims.
14. Per-round callback execution before coverage reassessment.
15. Subsequent gap selection using refreshed knowledge.
16. Material contradiction prioritization.
17. Objective-level insufficiency.
18. Empty evidence not being interpreted as perfect grounding.
19. No-progress stopping.
20. Conservative recovery of uncertain usage.
21. Historical checkpoint compatibility.
22. Existing offline and captured-corpus restrictions.
"""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import uuid

import pytest

from app.core.exceptions import ProviderRateLimitError, ProviderTimeoutError
from app.engine.native.backfilling.backfiller import NativeGapBackfiller
from app.engine.native.backfilling.models import BackfillTerminationReason, BackfillingConfig
from app.engine.native.coverage.assessor import NativeCoverageAssessor
from app.engine.native.coverage.models import (
    CoverageAssessmentSummary,
    CoverageMetrics,
    CoverageStatus,
    GapCategory,
    GapSeverity,
    ResearchDimensionRecord,
    ResearchGapRecord,
)
from app.engine.native.evidence.models import (
    ContradictionGroup,
    EvaluatedEvidenceCollection,
    EvidencePassage,
    EvidenceSource,
    SourceType,
)
from app.engine.native.evidence.quality_assessor import NativeEvidenceQualityAssessor
from app.engine.native.orchestrator.checkpoint_contracts import (
    EvidenceReadyPayload,
    NativeProviderProfile,
    NativeRequestConfig,
    ResearchCheckpointEnvelope,
    ResearchExecutionConfigSnapshot,
    canonical_json_bytes,
)
from app.engine.native.orchestrator.context_assembly import (
    assemble_claim_extraction_context,
    assemble_claim_validation_context,
)
from app.engine.native.orchestrator.models import (
    NativeResearchRequest,
    OrchestratorCancellationError,
    ResearchExecutionContext,
)
from app.engine.native.orchestrator.orchestrator import NativeResearchOrchestrator
from app.engine.native.orchestrator.resource_budget import (
    GovernedLLMProvider,
    LLMAdmissionDeniedError,
    LLMResourceBudget,
)
from app.engine.native.perspective_discovery.adapter import PerspectiveProviderAdapter
from app.engine.native.perspective_discovery.models import (
    DomainProfile,
    EpistemicStance,
    PerspectiveItem,
    PerspectiveProvenanceItem,
    PerspectiveSet,
    ResearchDomain,
)
from app.engine.native.planning.models import (
    IntentClaim,
    ResearchIntent,
    ResearchPlan,
    ResearchTask,
    RetrievalBudget,
    RetrievalTarget,
)
from app.engine.native.reporting.models import ReportMetadata, ResearchReport
from app.engine.native.synthesis.claim_extractor import NativeClaimExtractor
from app.engine.native.synthesis.claim_validator import NativeClaimValidator
from app.engine.native.synthesis.knowledge_synthesizer import NativeKnowledgeSynthesizer
from app.engine.native.synthesis.models import (
    AtomicClaim,
    ClaimEvidenceLink,
    ClaimRelationship,
    ClaimType,
    ClaimValidationStatus,
    SynthesizedKnowledge,
)


def _make_passage(
    eid: str,
    text: str,
    *,
    title: str = "Technical Manual",
    domain: str = "arxiv.org",
    url: str | None = None,
    doc_id: uuid.UUID | None = None,
    chunk_id: uuid.UUID | None = None,
    stance: EpistemicStance = EpistemicStance.ANALYTICAL,
    score: float = 0.85,
    objective_ids: list[str] | None = None,
) -> EvidencePassage:
    if doc_id is not None:
        source = EvidenceSource(
            source_type=SourceType.LOCAL_DOCUMENT,
            document_id=doc_id,
            chunk_id=chunk_id or uuid.uuid4(),
            title=title,
            domain="local_vault",
        )
    else:
        source = EvidenceSource(
            source_type=SourceType.WEB,
            url=url or f"https://{domain}/{eid}",
            title=title,
            domain=domain,
        )
    return EvidencePassage(
        evidence_id=eid,
        text=text,
        source=source,
        retrieval_score=score,
        retrieval_method="tavily_web" if doc_id is None else "lexical_bm25",
        perspective_stance=stance,
        query="test query",
        metadata={"objective_ids": objective_ids or []},
    )


def _make_plan(topic: str = "Compare PostgreSQL and MySQL") -> ResearchPlan:
    return ResearchPlan(
        topic=topic,
        normalized_goal=topic,
        domain=ResearchDomain.TECHNOLOGY,
        tasks=[
            ResearchTask(
                task_id="task_01",
                perspective_stance=EpistemicStance.ANALYTICAL,
                objective="Evaluate transaction isolation and concurrency",
                target_questions=["How do PostgreSQL and MySQL isolate transactions?"],
                retrieval_target=RetrievalTarget.HYBRID,
                objective_ids=["objective_01"],
            )
        ],
        intent=ResearchIntent(
            original_request=topic,
            primary_objective=IntentClaim(text=topic, origin="explicit", source_excerpt=topic),
            comparison_entities=[
                IntentClaim(text="PostgreSQL", origin="explicit", source_excerpt="PostgreSQL"),
                IntentClaim(text="MySQL", origin="explicit", source_excerpt="MySQL"),
            ],
            comparison_criteria=[
                IntentClaim(text="transaction isolation", origin="inferred"),
            ],
            expected_deliverable=IntentClaim(text="technical comparison report", origin="inferred"),
        ),
    )


# ---------------------------------------------------------------------------
# WP1 & WP2: Global LLM Resource Management and Final-Stage Protection
# ---------------------------------------------------------------------------


def test_01_global_request_admission_across_stages() -> None:
    budget = LLMResourceBudget(max_requests=6, reserved_final_requests=2, reserved_final_tokens=2000)
    raw_provider = MagicMock()
    raw_provider.is_configured = True
    raw_provider.model = "gpt-4o-mini"
    raw_provider.max_retries = 0
    raw_provider.get_last_usage.return_value = {"input_tokens": 50, "output_tokens": 20}
    raw_provider.generate_text.return_value = "ok"

    governed = GovernedLLMProvider(raw_provider, budget=budget)
    with budget.stage_scope("initial"):
        governed.generate_text("prompt 1", max_tokens=100, operation_name="perspective_discovery")
        governed.generate_text("prompt 2", max_tokens=100, operation_name="question_generation")
    with budget.stage_scope("mandatory_finalization"):
        governed.generate_text("prompt 3", max_tokens=100, operation_name="final_synthesis")

    summary = budget.to_summary_dict()
    assert summary["admitted_requests"] == 3
    assert summary["dispatched_requests"] == 3
    assert summary["successful_requests"] == 3
    assert summary["known_input_tokens"] == 150
    assert summary["known_output_tokens"] == 60
    assert summary["usage_certain"] is True


def test_02_rejection_after_request_budget_exhaustion() -> None:
    budget = LLMResourceBudget(max_requests=1, reserved_final_requests=0, reserved_final_tokens=0)
    raw_provider = MagicMock()
    raw_provider.is_configured = True
    raw_provider.max_retries = 0
    raw_provider.get_last_usage.return_value = {"input_tokens": 20, "output_tokens": 10}
    raw_provider.generate_text.return_value = "first"

    governed = GovernedLLMProvider(raw_provider, budget=budget)
    assert governed.generate_text("one", max_tokens=50) == "first"

    with pytest.raises(LLMAdmissionDeniedError) as exc_info:
        governed.generate_text("two", max_tokens=50)
    assert exc_info.value.reason_code == "request_budget_exhausted"
    assert budget.rejected_requests == 1
    assert raw_provider.generate_text.call_count == 1


def test_03_failed_requests_consume_capacity() -> None:
    budget = LLMResourceBudget(max_requests=2, reserved_final_requests=0, reserved_final_tokens=0)
    raw_provider = MagicMock()
    raw_provider.is_configured = True
    raw_provider.max_retries = 0
    raw_provider.generate_text.side_effect = ProviderTimeoutError("timeout")

    governed = GovernedLLMProvider(raw_provider, budget=budget)
    with pytest.raises(ProviderTimeoutError):
        governed.generate_text("failing prompt", max_tokens=200)

    assert budget.admitted_requests == 1
    assert budget.dispatched_requests == 1
    assert budget.failed_requests == 1
    assert budget.consumed_token_budget > 0
    assert budget.remaining_requests("mandatory_finalization") == 1


def test_04_retry_admission_and_accounting() -> None:
    budget = LLMResourceBudget(max_requests=3, reserved_final_requests=0, reserved_final_tokens=0)
    raw_provider = MagicMock()
    raw_provider.is_configured = True
    raw_provider.max_retries = 2
    raw_provider.get_last_usage.return_value = {"input_tokens": 30, "output_tokens": 15}
    raw_provider.generate_text.side_effect = [
        ProviderRateLimitError("rate limited"),
        "recovered",
    ]

    governed = GovernedLLMProvider(raw_provider, budget=budget)
    result = governed.generate_text("retry prompt", max_tokens=100)

    assert result == "recovered"
    assert budget.admitted_requests == 2
    assert budget.dispatched_requests == 2
    assert budget.failed_requests == 1
    assert budget.retried_requests == 1
    assert budget.successful_requests == 1


def test_05_reservation_and_idempotent_settlement() -> None:
    budget = LLMResourceBudget(max_requests=4, reserved_final_requests=0, reserved_final_tokens=0)
    ok, res, reason = budget.admit_and_reserve(
        operation_name="op_1",
        prompt_chars=400,
        max_output_tokens=200,
        stage_tier="mandatory_finalization",
    )
    assert ok is True and res is not None and reason is None
    assert budget.outstanding_reservations == 1
    budget.mark_dispatched(res)
    assert budget.in_flight_requests == 1

    budget.settle(res, outcome="succeeded", usage={"input_tokens": 100, "output_tokens": 40})
    budget.settle(res, outcome="succeeded", usage={"input_tokens": 100, "output_tokens": 40})

    assert budget.outstanding_reservations == 0
    assert budget.in_flight_requests == 0
    assert budget.successful_requests == 1
    assert budget.known_input_tokens == 100
    assert budget.known_output_tokens == 40


def test_06_protection_of_final_stage_capacity() -> None:
    budget = LLMResourceBudget(
        max_requests=4,
        max_total_tokens=10_000,
        reserved_final_requests=2,
        reserved_final_tokens=4_000,
    )
    raw_provider = MagicMock()
    raw_provider.is_configured = True
    raw_provider.max_retries = 0
    raw_provider.get_last_usage.return_value = {"input_tokens": 100, "output_tokens": 50}
    raw_provider.generate_text.return_value = "ok"
    governed = GovernedLLMProvider(raw_provider, budget=budget)

    with budget.stage_scope("adaptive"):
        governed.generate_text("adaptive 1", max_tokens=200)
        governed.generate_text("adaptive 2", max_tokens=200)
        with pytest.raises(LLMAdmissionDeniedError) as exc_info:
            governed.generate_text("adaptive 3", max_tokens=200)
        assert exc_info.value.reason_code == "final_stage_request_reserved"

    with budget.stage_scope("mandatory_finalization"):
        assert governed.generate_text("final synthesis", max_tokens=200) == "ok"


def test_07_unknown_provider_usage_distinction() -> None:
    budget = LLMResourceBudget(max_requests=3, reserved_final_requests=0, reserved_final_tokens=0)
    raw_provider = MagicMock()
    raw_provider.is_configured = True
    raw_provider.max_retries = 0
    raw_provider.get_last_usage.return_value = None
    raw_provider.generate_text.return_value = "ok"

    governed = GovernedLLMProvider(raw_provider, budget=budget)
    governed.generate_text("a" * 400, max_tokens=300)

    summary = budget.to_summary_dict()
    assert summary["unknown_usage_requests"] == 1
    assert summary["known_input_tokens"] == 0
    assert summary["known_output_tokens"] == 0
    assert summary["estimated_input_tokens_total"] > 0
    assert summary["reserved_output_tokens_total"] == 300
    assert summary["usage_certain"] is False
    assert "provider_usage_unknown" in summary["degradation_categories"]


def test_08_cancellation_before_provider_dispatch() -> None:
    cancel_flag = threading.Event()
    cancel_flag.set()
    budget = LLMResourceBudget(
        max_requests=5,
        reserved_final_requests=0,
        reserved_final_tokens=0,
        cancellation_token=cancel_flag.is_set,
    )
    raw_provider = MagicMock()
    raw_provider.is_configured = True
    raw_provider.max_retries = 0
    governed = GovernedLLMProvider(raw_provider, budget=budget)

    adapter = PerspectiveProviderAdapter(provider=governed)
    profile = DomainProfile(domain=ResearchDomain.TECHNOLOGY, confidence=0.9, description="Tech")
    with pytest.raises(OrchestratorCancellationError):
        adapter.generate_candidates("Test Topic", profile, num_candidates=3)
    assert raw_provider.generate_text.call_count == 0


# ---------------------------------------------------------------------------
# WP3: Evidence-Aware Context Assembly
# ---------------------------------------------------------------------------


def test_09_bounded_operation_specific_context() -> None:
    passages = [
        _make_passage(f"ev_{i}", ("Benchmark latency is 12 ms with 99% isolation. " * 40), objective_ids=["objective_01"])
        for i in range(10)
    ]
    ctx = assemble_claim_extraction_context(
        passages,
        topic="Benchmark latency",
        objectives=["Evaluate benchmark latency"],
        pending_evidence_ids={"ev_8", "ev_9"},
        max_total_chars=8_000,
        instruction_reserve_chars=1_500,
        max_passage_chars=500,
        output_reserve_tokens=400,
    )
    assert ctx.material_truncation is True
    assert len(ctx.selected_passages) < len(passages)
    assert len(ctx.dropped_passage_ids) > 0
    selected_ids = {p.evidence_id for p in ctx.selected_passages}
    assert "ev_8" in selected_ids or "ev_9" in selected_ids


def test_10_preservation_of_evidence_identifiers() -> None:
    passages = [_make_passage("ev_real_01", "PostgreSQL uses MVCC so readers never block writers.")]
    raw_provider = MagicMock()
    raw_provider.is_configured = True
    raw_provider.generate_text.return_value = json.dumps([
        {"claim_text": "PostgreSQL uses MVCC so readers do not block writers.", "claim_type": "empirical", "topic": "MVCC", "evidence_id": "ev_real_01"},
        {"claim_text": "Fabricated claim referencing missing passage.", "claim_type": "empirical", "topic": "MVCC", "evidence_id": "ev_invented_99"},
    ])
    extractor = NativeClaimExtractor(provider=raw_provider, is_offline=False)
    claims = extractor.extract_claims(passages, topic="PostgreSQL MVCC")

    assert len(claims) == 1
    assert claims[0].evidence_ids == ["ev_real_01"]


def test_11_claim_specific_supporting_and_opposing_selection() -> None:
    p_sup = _make_passage("ev_sup", "PostgreSQL MVCC allows concurrent reads without blocking writers.")
    p_opp = _make_passage("ev_opp", "PostgreSQL MVCC does not prevent serialization anomalies under read committed.")
    unrelated = [_make_passage(f"ev_unrel_{i}", f"Unrelated topic item {i} about CSS flexbox layouts.") for i in range(15)]

    claim = AtomicClaim(
        claim_id="c_1",
        claim_text="PostgreSQL MVCC prevents read-write blocking.",
        topic="MVCC",
        evidence_ids=["ev_sup"],
        supporting_evidence_ids=["ev_sup"],
        opposing_evidence_ids=["ev_opp"],
    )
    links = [
        ClaimEvidenceLink(claim_id="c_1", evidence_id="ev_sup", relationship=ClaimRelationship.SUPPORTS, relevance=0.9, explanation="Direct"),
        ClaimEvidenceLink(claim_id="c_1", evidence_id="ev_opp", relationship=ClaimRelationship.OPPOSES, relevance=0.8, explanation="Opposes"),
        *[
            ClaimEvidenceLink(claim_id="c_1", evidence_id=u.evidence_id, relationship=ClaimRelationship.INSUFFICIENT, relevance=0.0, explanation="Unrelated")
            for u in unrelated
        ],
    ]
    ctx = assemble_claim_validation_context(
        claim=claim,
        evidence_passages=[p_sup, p_opp, *unrelated],
        links=links,
    )
    selected_ids = {p.evidence_id for p in ctx.selected_passages}
    assert selected_ids == {"ev_sup", "ev_opp"}


# ---------------------------------------------------------------------------
# WP4: Pending Evidence & Incremental Knowledge Updates
# ---------------------------------------------------------------------------


def test_12_pending_evidence_survives_bounded_provisional_update() -> None:
    initial_p = _make_passage("ev_0", "PostgreSQL supports strict ACID transactions and WAL durability.")
    synth = NativeKnowledgeSynthesizer(is_offline=True, max_passages=20)
    ev_init = EvaluatedEvidenceCollection(objective="PostgreSQL ACID", passages=[initial_p])
    existing = synth.synthesize(ev_init)

    new_passages = [
        _make_passage(f"ev_new_{i}", f"PostgreSQL benchmark test {i} demonstrates 4500 TPS under serializable isolation.")
        for i in range(12)
    ]
    ev_all = EvaluatedEvidenceCollection(objective="PostgreSQL ACID", passages=[initial_p, *new_passages])
    updated = synth.update_incrementally(
        existing=existing,
        new_passages=new_passages,
        evidence=ev_all,
        max_batch_passages=8,
        is_provisional=True,
    )
    proc = updated.synthesis_metadata["evidence_processing"]
    assert len(proc["selected_ids"]) == 8
    assert len(proc["pending_ids"]) == 4
    assert proc["incomplete_processing"] is True

    finalized = synth.finalize_pending_evidence(updated, ev_all, allow_processing=False)
    final_proc = finalized.synthesis_metadata["evidence_processing"]
    assert len(final_proc["deferred_ids"]) == 4
    assert final_proc["incomplete_processing"] is True


def test_13_incremental_updates_preserve_earlier_claims() -> None:
    p1 = _make_passage("ev_1", "PostgreSQL implements multiversion concurrency control for consistent snapshots.")
    p2 = _make_passage("ev_2", "MySQL InnoDB uses undo logs to maintain consistent non-locking reads.")
    synth = NativeKnowledgeSynthesizer(is_offline=True)
    k1 = synth.synthesize(EvaluatedEvidenceCollection(objective="Database MVCC", passages=[p1]))
    prior_claim_ids = {c.claim_id for c in k1.claims}
    assert prior_claim_ids

    k2 = synth.update_incrementally(
        existing=k1,
        new_passages=[p2],
        evidence=EvaluatedEvidenceCollection(objective="Database MVCC", passages=[p1, p2]),
    )
    assert prior_claim_ids.issubset({c.claim_id for c in k2.claims})
    assert k2.synthesis_metadata["incremental_update"]["claims_preserved_unaffected"] >= 1


@pytest.mark.asyncio
async def test_14_and_15_per_round_callback_before_reassessment_and_refreshed_gap_selection() -> None:
    plan = _make_plan()
    p_init = _make_passage("ev_init", "PostgreSQL supports read committed isolation.")
    assessor = NativeCoverageAssessor(is_offline=True)
    init_cov = assessor.assess(plan=plan, passages=[p_init])

    call_order: list[str] = []
    seen_claims_in_round2: list[int] = []

    p_round1 = _make_passage("ev_r1", "MySQL InnoDB defaults to repeatable read isolation using gap locks.")
    retriever = MagicMock()
    retriever.is_offline = True
    retriever.create_acquisition_state = lambda: {"operations_dispatched": 0, "query_cache": {}}
    retriever._execute_local_retrieval = AsyncMock(side_effect=[([p_round1], None), ([], None), ([], None), ([], None)])

    orig_assess = assessor.assess

    def tracked_assess(*args, **kwargs):
        call_order.append("reassess")
        k_arg = kwargs.get("knowledge")
        if k_arg is not None:
            seen_claims_in_round2.append(len(k_arg.claims))
        return orig_assess(*args, **kwargs)

    assessor.assess = tracked_assess  # type: ignore[method-assign]
    backfiller = NativeGapBackfiller(
        retriever=retriever,
        coverage_assessor=assessor,
        config=BackfillingConfig(max_rounds=2, max_gaps_per_round=1, max_queries_per_gap=1),
        is_offline=True,
    )

    synth = NativeKnowledgeSynthesizer(is_offline=True)
    k_init = synth.synthesize(EvaluatedEvidenceCollection(objective=plan.topic, passages=[p_init]), plan=plan)

    async def round_cb(all_passages, new_passages, round_idx, state):
        call_order.append(f"callback_r{round_idx}")
        return synth.update_incrementally(
            k_init,
            new_passages,
            EvaluatedEvidenceCollection(objective=plan.topic, passages=list(all_passages)),
            plan=plan,
            max_batch_passages=8,
            is_provisional=True,
        )

    await backfiller.backfill_async(
        topic=plan.topic,
        initial_coverage=init_cov,
        initial_passages=[p_init],
        plan=plan,
        knowledge=k_init,
        session=MagicMock(),
        workspace_id=uuid.uuid4(),
        round_update_callback=round_cb,
    )
    assert "callback_r1" in call_order
    assert call_order.index("callback_r1") < call_order.index("reassess")
    assert any(cnt > len(k_init.claims) for cnt in seen_claims_in_round2)


# ---------------------------------------------------------------------------
# WP5, WP6, WP7: Sufficiency, Contradictions, Empty Evidence, Stopping
# ---------------------------------------------------------------------------


def test_16_material_contradiction_prioritization() -> None:
    backfiller = NativeGapBackfiller(is_offline=True)
    gaps = [
        ResearchGapRecord(
            gap_id="gap_low",
            category=GapCategory.MISSING_TEMPORAL_CONTEXT,
            severity=GapSeverity.LOW,
            title="Low Gap",
            description="Minor temporal check",
            why_it_matters="Minor",
            suggested_direction="Check recent year",
            confidence=0.95,
        ),
        ResearchGapRecord(
            gap_id="gap_contra",
            category=GapCategory.UNRESOLVED_CONTRADICTION,
            severity=GapSeverity.CRITICAL,
            title="Contradiction on MVCC deadlock rate",
            description="Conflicting benchmark findings on high-concurrency workloads",
            why_it_matters="Material disagreement",
            suggested_direction="Check workload and version differences",
            confidence=0.80,
        ),
    ]
    selected, _ = backfiller._select_eligible_gaps(gaps, investigated_gaps=set(), max_select=1)
    assert len(selected) == 1
    assert selected[0].gap_id == "gap_contra"


def test_17_objective_level_insufficiency_missing_entity() -> None:
    plan = _make_plan("Compare PostgreSQL and MySQL")
    passages = [
        _make_passage("ev_1", "PostgreSQL supports serializable snapshot isolation.", domain="postgresql.org"),
        _make_passage("ev_2", "PostgreSQL prevents phantom reads under serializable isolation.", domain="arxiv.org"),
    ]
    assessor = NativeCoverageAssessor(is_offline=True)
    cov = assessor.assess(plan=plan, passages=passages)
    assert cov.objective_sufficiency["overall_sufficient"] is False
    assert "MySQL" in cov.objective_sufficiency["missing_comparison_entities"]


def test_18_empty_evidence_not_perfect_grounding() -> None:
    assessor = NativeEvidenceQualityAssessor()
    empty_report = ResearchReport(
        title="Empty Report",
        abstract="Insufficient evidence",
        executive_summary="No findings",
        methodology="None",
        sections=[],
        citations=[],
        metadata=ReportMetadata(topic="Empty Test", research_objective="Empty Test"),
    )
    qa = assessor.assess(passages=[], knowledge=SynthesizedKnowledge(research_objective="Empty Test"), report=empty_report)
    assert qa.citation_integrity_score == 0.0
    assert qa.applicability_status == "not_applicable_empty"
    assert qa.citation_audit is not None
    assert qa.citation_audit.grounded_claims_ratio == 0.0
    assert qa.citation_audit.citation_traceability_score == 0.0
    assert qa.citation_audit.applicability_status == "not_applicable_empty"


@pytest.mark.asyncio
async def test_19_no_progress_stopping() -> None:
    plan = _make_plan()
    p_init = _make_passage("ev_init", "PostgreSQL isolation overview.")
    assessor = NativeCoverageAssessor(is_offline=True)
    init_cov = assessor.assess(plan=plan, passages=[p_init])

    retriever = MagicMock()
    retriever.is_offline = True
    retriever.create_acquisition_state = lambda: {"operations_dispatched": 0, "query_cache": {}}
    retriever._execute_local_retrieval = AsyncMock(return_value=([], None))

    backfiller = NativeGapBackfiller(
        retriever=retriever,
        coverage_assessor=assessor,
        config=BackfillingConfig(max_rounds=3, max_gaps_per_round=1, max_queries_per_gap=1),
        is_offline=True,
    )
    _, _, summary = await backfiller.backfill_async(
        topic=plan.topic,
        initial_coverage=init_cov,
        initial_passages=[p_init],
        plan=plan,
        session=MagicMock(),
        workspace_id=uuid.uuid4(),
    )
    assert summary.termination_reason in (
        BackfillTerminationReason.NO_NEW_EVIDENCE,
        BackfillTerminationReason.NO_MEANINGFUL_PROGRESS,
    )


# ---------------------------------------------------------------------------
# WP8 & Offline/Corpus Restrictions
# ---------------------------------------------------------------------------


def test_20_conservative_recovery_of_uncertain_usage() -> None:
    budget = LLMResourceBudget(max_requests=10, max_total_tokens=20_000, reserved_final_requests=2, reserved_final_tokens=2_000)
    ok, res, _ = budget.admit_and_reserve(operation_name="in_flight_op", prompt_chars=800, max_output_tokens=500)
    assert ok and res is not None
    budget.mark_dispatched(res)
    snapshot = budget.to_checkpoint_snapshot()

    recovered = LLMResourceBudget.from_checkpoint_snapshot(snapshot, prior_stage="evidence_ready")
    rec_summary = recovered.to_summary_dict()
    assert rec_summary["uncertain_in_flight_requests"] >= 1
    assert rec_summary["uncertain_reserved_tokens"] > 0
    assert rec_summary["usage_certain"] is False
    assert rec_summary["remaining_requests_total"] < 10


def test_21_historical_checkpoint_compatibility() -> None:
    ws_id = uuid.uuid4()
    proj_id = uuid.uuid4()
    job_id = uuid.uuid4()
    attempt_id = uuid.uuid4()
    doc_id = uuid.uuid4()

    req_cfg = NativeRequestConfig(max_perspectives=2, budget=RetrievalBudget(max_queries=5), is_offline=True)
    profile = NativeProviderProfile(
        mock_mode=False,
        openai_model="gpt-4o-mini",
        tavily_search_depth="basic",
        tavily_max_results=5,
        embedding_provider="mock",
        embedding_model="text-embedding-3-small",
    )
    cfg = ResearchExecutionConfigSnapshot.create(
        workspace_id=ws_id,
        project_id=proj_id,
        research_job_id=job_id,
        topic="Test Topic",
        engine_type="native",
        request=req_cfg,
        provider_profile=profile,
    )
    p = _make_passage("ev_hist", "Historical checkpoint local evidence.", doc_id=doc_id)
    plan = _make_plan("Test Topic").model_copy(update={"budget": req_cfg.budget})
    perspectives = PerspectiveSet(
        topic="Test Topic",
        domain_profile=DomainProfile(domain=ResearchDomain.TECHNOLOGY, confidence=0.9, description="Tech"),
        perspectives=[
            PerspectiveItem(
                role_name="Analyst",
                role_description="Analytical evaluation",
                epistemic_stance=EpistemicStance.ANALYTICAL,
                core_investigative_questions=["What is tested?"],
                suggested_search_keywords=["testing"],
                provenance=PerspectiveProvenanceItem(source="deterministic_fallback", generator_id="test"),
                confidence_score=0.8,
            )
        ],
    )
    payload = EvidenceReadyPayload(
        perspectives=perspectives,
        plan=plan,
        evidence=EvaluatedEvidenceCollection(
            objective="Test Topic",
            plan_id=plan.plan_id,
            passages=[p],
            retrieval_stats={"provider_operations_dispatched": 1},  # Historical: no llm_resource_accounting
        ),
    )
    envelope = ResearchCheckpointEnvelope.create(
        workspace_id=ws_id,
        project_id=proj_id,
        research_job_id=job_id,
        producing_attempt_id=attempt_id,
        engine_type="native",
        completed_stage="evidence_ready",
        execution_config_sha256=cfg.config_sha256,
        payload=payload,
    )
    assert envelope.completed_stage == "evidence_ready"
    recovered = LLMResourceBudget.from_checkpoint_snapshot(
        payload.evidence.retrieval_stats.get("llm_resource_accounting"),
        prior_stage="evidence_ready",
    )
    assert recovered.historical_checkpoint_without_accounting is True
    assert recovered.admitted_requests > 0
    assert recovered.usage_certain is False


@pytest.mark.asyncio
async def test_22_offline_and_captured_corpus_restrictions() -> None:
    ws_id = uuid.uuid4()
    proj_id = uuid.uuid4()
    allowed_doc = uuid.uuid4()
    forbidden_doc = uuid.uuid4()

    orchestrator = NativeResearchOrchestrator()
    req_cfg = NativeRequestConfig(max_perspectives=2, budget=RetrievalBudget(max_queries=5), is_offline=True)
    plan = _make_plan("Captured Corpus Test").model_copy(update={"budget": req_cfg.budget})
    perspectives = PerspectiveSet(
        topic="Captured Corpus Test",
        domain_profile=DomainProfile(domain=ResearchDomain.TECHNOLOGY, confidence=0.9, description="Tech"),
        perspectives=[
            PerspectiveItem(
                role_name="Analyst",
                role_description="Analytical evaluation",
                epistemic_stance=EpistemicStance.ANALYTICAL,
                core_investigative_questions=["What is in corpus?"],
                suggested_search_keywords=["corpus"],
                provenance=PerspectiveProvenanceItem(source="deterministic_fallback", generator_id="test"),
                confidence_score=0.8,
            )
        ],
    )
    profile = NativeProviderProfile(
        mock_mode=False,
        openai_model="gpt-4o-mini",
        tavily_search_depth="basic",
        tavily_max_results=5,
        embedding_provider="mock",
        embedding_model="text-embedding-3-small",
    )
    cfg = ResearchExecutionConfigSnapshot.create(
        workspace_id=ws_id,
        project_id=proj_id,
        research_job_id=uuid.uuid4(),
        topic="Captured Corpus Test",
        engine_type="native",
        request=req_cfg,
        provider_profile=profile,
    )
    bad_passage = _make_passage("ev_bad", "Outside captured corpus document.", doc_id=forbidden_doc)
    envelope = ResearchCheckpointEnvelope.create(
        workspace_id=ws_id,
        project_id=proj_id,
        research_job_id=cfg.research_job_id,
        producing_attempt_id=uuid.uuid4(),
        engine_type="native",
        completed_stage="evidence_ready",
        execution_config_sha256=cfg.config_sha256,
        payload=EvidenceReadyPayload(
            perspectives=perspectives,
            plan=plan,
            evidence=EvaluatedEvidenceCollection(objective="Captured Corpus Test", plan_id=plan.plan_id, passages=[bad_passage]),
        ),
    )
    ctx = ResearchExecutionContext(
        workspace_id=ws_id,
        project_id=proj_id,
        job_id=cfg.research_job_id,
        execution_config=cfg,
        restoration_checkpoint=envelope,
        restoration_producing_attempt_id=envelope.producing_attempt_id,
        allowed_document_ids=[allowed_doc],
    )
    req = NativeResearchRequest(
        topic="Captured Corpus Test",
        workspace_id=ws_id,
        project_id=proj_id,
        job_id=cfg.research_job_id,
        max_perspectives=2,
        budget=RetrievalBudget(max_queries=5),
        is_offline=True,
    )
    result = await orchestrator.execute_async(req, ctx)
    assert result.status == "failed"
    assert result.error_code == "CHECKPOINT_INCOMPATIBLE"


def test_r2_01_canonical_json_and_config_snapshot_round_trip() -> None:
    """Verify Pydantic BaseModel canonicalization, historical profile compatibility, and tamper rejection."""
    from pydantic import ValidationError

    ws_id, proj_id, job_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    req_cfg = NativeRequestConfig(max_perspectives=3, budget=RetrievalBudget(max_queries=6), is_offline=True)
    # Historical NativeProviderProfile omitting optional embedding_provider / embedding_model
    legacy_profile = NativeProviderProfile(
        mock_mode=True,
        openai_model="gpt-4o-mini",
        tavily_search_depth="basic",
        tavily_max_results=5,
    )
    raw_bytes = canonical_json_bytes({"job_id": job_id, "profile": legacy_profile})
    assert b"gpt-4o-mini" in raw_bytes

    with pytest.raises(TypeError, match="Unsupported canonical JSON value"):
        canonical_json_bytes({"bad": object()})

    cfg = ResearchExecutionConfigSnapshot.create(
        workspace_id=ws_id,
        project_id=proj_id,
        research_job_id=job_id,
        topic="Canonical Snapshot Compatibility",
        engine_type="native",
        request=req_cfg,
        provider_profile=legacy_profile,
    )
    roundtrip = ResearchExecutionConfigSnapshot.model_validate(cfg.model_dump(mode="json"))
    assert roundtrip.config_sha256 == cfg.config_sha256

    tampered = cfg.model_dump(mode="json")
    tampered["topic"] = "Mutated Topic"
    with pytest.raises(ValidationError, match="digest does not match"):
        ResearchExecutionConfigSnapshot.model_validate(tampered)
