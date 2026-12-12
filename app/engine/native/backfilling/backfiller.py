"""AXIOM Native — Phase E9-D: Autonomous Research Gap Backfiller.

Coordinates bounded, targeted retrieval to resolve high-priority research gaps,
deduplicates and normalizes new evidence, reassesses research coverage,
and strictly enforces budget and termination policies without unbounded recursion.
"""

from datetime import datetime, timezone
import inspect
import logging
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Set, Tuple, Union
from urllib.parse import urlparse
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.native.backfilling.models import (
    BackfillTerminationReason,
    BackfillingConfig,
    BackfillingRoundRecord,
    GapBackfillingSummary,
    GapResolutionStatus,
    TargetedQueryRecord,
)
from app.engine.native.backfilling.query_generator import TargetedQueryGenerator, _sanitize_query_text
from app.engine.native.coverage.assessor import NativeCoverageAssessor, _sanitize_untrusted_text
from app.engine.native.coverage.models import (
    CoverageAssessmentSummary,
    CoverageStatus,
    GapCategory,
    GapSeverity,
    ResearchGapRecord,
)
from app.engine.native.evidence.models import (
    EvidencePassage,
    EvidenceSource,
    SourceType,
)
from app.engine.native.evidence.retriever import NativeHybridRetriever
from app.engine.native.planning.models import EpistemicStance, ResearchPlan, ResearchTask, RetrievalTarget
from app.engine.native.synthesis.models import ClaimValidationStatus, SynthesizedKnowledge
from app.engine.native.topic_utils import summarize_topic_label

logger = logging.getLogger("axiom.engine.native.backfilling.backfiller")


# Severity ordering priority weight for gap selection
_SEVERITY_WEIGHTS: Dict[GapSeverity, int] = {
    GapSeverity.CRITICAL: 4,
    GapSeverity.HIGH: 3,
    GapSeverity.MEDIUM: 2,
    GapSeverity.LOW: 1,
}


class NativeGapBackfiller:
    """Coordinates autonomous, bounded research gap backfilling and evidential reassessment."""

    def __init__(
        self,
        retriever: Optional[NativeHybridRetriever] = None,
        query_generator: Optional[TargetedQueryGenerator] = None,
        coverage_assessor: Optional[NativeCoverageAssessor] = None,
        config: Optional[BackfillingConfig] = None,
        is_offline: bool = True,
    ) -> None:
        """Initialize the gap backfiller.

        Args:
            retriever: NativeHybridRetriever instance for local and web retrieval.
            query_generator: TargetedQueryGenerator instance for query formulation.
            coverage_assessor: NativeCoverageAssessor instance for reassessment.
            config: BackfillingConfig governing resource and iteration limits.
            is_offline: If True, executes in strict offline mode with zero network requests.
        """
        self.retriever = retriever or NativeHybridRetriever(is_offline=is_offline)
        self.query_generator = query_generator or TargetedQueryGenerator(is_offline=is_offline)
        self.coverage_assessor = coverage_assessor or NativeCoverageAssessor(is_offline=is_offline)
        self.config = config or BackfillingConfig()
        self.is_offline = is_offline

    def _is_offline_restricted(self, state: Optional[Dict[str, Any]] = None) -> bool:
        """Return True when backfiller, retriever, or execution state enforces offline mode."""
        if bool(self.is_offline):
            return True
        if getattr(self.retriever, "is_offline", None) is True:
            return True
        if isinstance(state, dict):
            if state.get("is_offline") is True:
                return True
            policy = state.get("execution_policy")
            if isinstance(policy, dict) and policy.get("is_offline") is True:
                return True
        return False

    def _is_web_policy_denied(self, state: Optional[Dict[str, Any]] = None) -> bool:
        """Return True when execution-state policy explicitly prohibits web retrieval."""
        if not isinstance(state, dict):
            return False
        if state.get("allow_web_retrieval") is False or state.get("web_retrieval_allowed") is False:
            return True
        allowed_targets = state.get("allowed_retrieval_targets")
        if allowed_targets is not None:
            allowed_vals = {getattr(t, "value", str(t)).lower() for t in allowed_targets}
            if "web_search" not in allowed_vals and "hybrid" not in allowed_vals:
                return True
        policy = state.get("execution_policy")
        if isinstance(policy, dict):
            if policy.get("allow_web_retrieval") is False or policy.get("web_retrieval_allowed") is False:
                return True
            policy_targets = policy.get("allowed_retrieval_targets")
            if policy_targets is not None:
                p_vals = {getattr(t, "value", str(t)).lower() for t in policy_targets}
                if "web_search" not in p_vals and "hybrid" not in p_vals:
                    return True
        return False

    @staticmethod
    def _extract_chunk_id(passage: EvidencePassage) -> str:
        """Extract normalized chunk UUID string across source, metadata, and provenance_metadata."""
        prov = getattr(passage.source, "provenance_metadata", None) or {}
        raw_cid = (
            getattr(passage.source, "chunk_id", None)
            or (passage.metadata or {}).get("originating_chunk_id")
            or prov.get("chunk_id")
        )
        return str(raw_cid).strip().lower() if raw_cid else ""

    def _reassess_coverage(
        self,
        *,
        plan: Optional[ResearchPlan],
        knowledge: Optional[SynthesizedKnowledge],
        passages: Sequence[EvidencePassage],
        base_claim_verification: Optional[Any],
        passages_grew: bool,
    ) -> CoverageAssessmentSummary:
        """Reassess coverage with consistent E9-A quality and E9-B contradiction-adjusted verification."""
        import inspect

        re_eqa = None
        dup_clusters: Dict[str, List[str]] = {}
        if passages:
            try:
                from app.engine.native.evidence.quality_assessor import NativeEvidenceQualityAssessor
                re_eqa = NativeEvidenceQualityAssessor().assess(
                    passages=passages,
                    knowledge=knowledge,
                )
                for eid, p_qual in re_eqa.passage_assessments.items():
                    if p_qual.duplicate_of_id:
                        dup_clusters.setdefault(p_qual.duplicate_of_id, []).append(eid)
            except Exception:
                re_eqa = None

        re_scv = base_claim_verification
        if knowledge is not None and knowledge.claims and (passages_grew or re_scv is None):
            try:
                from app.engine.native.verification.verifier import NativeSemanticClaimVerifier
                re_scv = NativeSemanticClaimVerifier(is_offline=self.is_offline).verify_report(
                    report=None,
                    knowledge=knowledge,
                    passages=passages,
                    duplicate_clusters=dup_clusters or None,
                )
            except Exception:
                pass

        assess_kwargs: Dict[str, Any] = {
            "plan": plan,
            "knowledge": knowledge,
            "passages": passages,
            "quality_assessment": re_eqa,
        }
        try:
            sig = inspect.signature(self.coverage_assessor.assess)
            if "claim_verification" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                assess_kwargs["claim_verification"] = re_scv
        except (TypeError, ValueError):
            pass
        return self.coverage_assessor.assess(**assess_kwargs)

    # -----------------------------------------------------------------------
    # Main Asynchronous Execution Entry Point
    # -----------------------------------------------------------------------

    async def backfill_async(
        self,
        topic: str,
        initial_coverage: CoverageAssessmentSummary,
        initial_passages: Sequence[EvidencePassage],
        plan: Optional[ResearchPlan] = None,
        knowledge: Optional[SynthesizedKnowledge] = None,
        session: Optional[AsyncSession] = None,
        workspace_id: Optional[Union[uuid.UUID, str]] = None,
        project_id: Optional[Union[uuid.UUID, str]] = None,
        cancellation_token: Optional[Callable[[], bool]] = None,
        timeout: Optional[float] = None,
        claim_verification: Optional[Any] = None,
        allowed_document_ids: Optional[Sequence[uuid.UUID]] = None,
        acquisition_state: Optional[Dict[str, Any]] = None,
        progress_callback: Optional[Callable[[Sequence[EvidencePassage], Dict[str, Any]], Awaitable[None]]] = None,
        round_update_callback: Optional[
            Callable[[Sequence[EvidencePassage], Sequence[EvidencePassage], int, Dict[str, Any]], Awaitable[Optional[SynthesizedKnowledge]]]
        ] = None,
        privacy_safe_topic_only: bool = False,
    ) -> Tuple[List[EvidencePassage], CoverageAssessmentSummary, GapBackfillingSummary]:
        """Execute bounded autonomous research gap backfilling.

        Returns:
            Tuple of:
            1. Updated cumulative EvidencePassage collection.
            2. Updated final CoverageAssessmentSummary after reassessment.
            3. Detailed GapBackfillingSummary audit record.
        """
        start_time = time.monotonic()
        effective_timeout = timeout if timeout is not None else self.config.timeout_seconds
        active_config = self.config
        resource_state = acquisition_state if isinstance(acquisition_state, dict) else self.retriever.create_acquisition_state()
        if not isinstance(resource_state, dict):
            resource_state = NativeHybridRetriever.create_acquisition_state()
        operation_budget = resource_state.get("provider_operations_budget")
        remaining_provider_operations = (
            max(0, int(operation_budget) - int(resource_state.get("operations_dispatched", 0)))
            if operation_budget is not None else None
        )

        # Check early exit if backfilling disabled
        if not active_config.enabled:
            logger.info("Autonomous gap backfilling is disabled via configuration.")
            return (
                list(initial_passages),
                initial_coverage,
                GapBackfillingSummary(
                    execution_status="skipped_disabled",
                    termination_reason=BackfillTerminationReason.COMPLETED,
                    warnings=["Autonomous gap backfilling disabled by configuration."],
                ),
            )

        # 1. State Tracking Initialization
        cumulative_passages: List[EvidencePassage] = list(initial_passages)
        current_coverage = initial_coverage
        pre_coverage_score = initial_coverage.metrics.composite_coverage_score

        # Construct effective plan preserving dimensions if plan was not provided
        effective_plan = plan
        if effective_plan is None:
            tasks = []
            if initial_coverage and initial_coverage.dimensions:
                for d in initial_coverage.dimensions:
                    tasks.append(ResearchTask(
                        task_id=d.dimension_id.replace("dim_", "") if d.dimension_id else f"t_{uuid.uuid4().hex[:6]}",
                        objective=f"Investigate {d.name}",
                        perspective_stance=EpistemicStance.EMPIRICAL,
                        target_questions=[f"What are key findings regarding {d.name}?"],
                        suggested_keywords=[d.name],
                    ))
            if not tasks:
                topic_label = summarize_topic_label(topic)
                tasks.append(ResearchTask(
                    task_id="core_investigation",
                    objective=f"Investigate core aspects of {topic_label}",
                    perspective_stance=EpistemicStance.EMPIRICAL,
                    target_questions=[f"What are key findings regarding {topic_label}?"],
                    suggested_keywords=[topic_label],
                ))
            from app.engine.native.perspective_discovery.models import ResearchDomain
            effective_plan = ResearchPlan(
                topic=topic,
                normalized_goal=topic,
                domain=ResearchDomain.GENERAL_RESEARCH,
                tasks=tasks,
            )

        investigated_gap_ids: Set[str] = set(resource_state.get("adaptive_investigated_gap_ids", []))
        investigated_signatures: Set[str] = set(resource_state.get("adaptive_investigated_gap_signatures", []))
        exclusion_reasons: Dict[str, str] = {}
        round_records: List[BackfillingRoundRecord] = []
        warnings: List[str] = []

        cumulative_queries_executed = int(resource_state.get("adaptive_queries_executed", 0))
        cumulative_additional_passages: List[EvidencePassage] = [
            passage for passage in initial_passages
            if (passage.metadata or {}).get("backfill_round") is not None
        ]
        cumulative_independent_domains: Set[str] = set()
        cumulative_duplicate_count = 0
        successful_query_identities: Set[str] = set()
        successful_query_identities.update(resource_state.get("adaptive_executed_queries", []))
        failed_query_identities: Set[str] = set(resource_state.get("adaptive_failed_queries", []))
        consecutive_no_progress_rounds = 0

        # Build existing chunk_id, URL, and text signature lookups for deduplication & ranking exclusion
        known_chunk_ids: Set[str] = set()
        known_texts: Set[str] = set()
        for p in initial_passages:
            if p.query:
                successful_query_identities.add(NativeHybridRetriever._query_identity(p.query))
            for prior_query in (p.metadata or {}).get("queries", []):
                if isinstance(prior_query, str):
                    successful_query_identities.add(NativeHybridRetriever._query_identity(prior_query))
            cid = self._extract_chunk_id(p)
            if cid:
                known_chunk_ids.add(cid)
            if p.text:
                known_texts.add(" ".join(p.text.split()).strip().lower())
            if p.source.domain:
                cumulative_independent_domains.add(p.source.domain)

        termination_reason = BackfillTerminationReason.COMPLETED

        # 2. Iteration Loop (Bounded by max_rounds)
        prior_rounds_started = int(resource_state.get("adaptive_rounds_started", 0))
        for round_idx in range(prior_rounds_started + 1, active_config.max_rounds + 1):
            round_start = time.monotonic()
            resource_state["adaptive_rounds_started"] = round_idx

            # Check cooperative cancellation
            if cancellation_token and cancellation_token():
                termination_reason = BackfillTerminationReason.EXECUTION_CANCELLED
                warnings.append("Execution was cancelled during backfilling iteration.")
                break

            # Check time budget
            elapsed = time.monotonic() - start_time
            if elapsed >= effective_timeout:
                termination_reason = BackfillTerminationReason.TIME_BUDGET_EXHAUSTED
                warnings.append(f"Time budget of {effective_timeout:.1f}s exhausted at round {round_idx}.")
                break

            # Check query budget
            if cumulative_queries_executed >= active_config.max_total_queries:
                termination_reason = BackfillTerminationReason.QUERY_BUDGET_EXHAUSTED
                warnings.append(f"Cumulative query budget ({active_config.max_total_queries}) reached.")
                break

            if remaining_provider_operations is not None and remaining_provider_operations <= 0:
                termination_reason = BackfillTerminationReason.QUERY_BUDGET_EXHAUSTED
                warnings.append("Execution-wide retrieval-operation budget was exhausted before adaptive investigation.")
                break

            # Check execution-wide LLM / token / final-stage reserve budget before adaptive round
            llm_budget = resource_state.get("llm_resource_budget")
            if llm_budget is not None and hasattr(llm_budget, "can_admit_adaptive_operation"):
                admitted_adaptive, deny_reason = llm_budget.can_admit_adaptive_operation()
                if not admitted_adaptive:
                    if deny_reason == "cancelled":
                        termination_reason = BackfillTerminationReason.EXECUTION_CANCELLED
                    elif deny_reason == "token_budget_exhausted":
                        termination_reason = BackfillTerminationReason.TOKEN_BUDGET_EXHAUSTED
                        warnings.append("Execution-wide token budget reserved for finalization; stopping adaptive rounds.")
                    elif deny_reason == "execution_deadline_approaching":
                        termination_reason = BackfillTerminationReason.TIME_BUDGET_EXHAUSTED
                        warnings.append("Execution deadline approaching; preserving reserved finalization time.")
                    else:
                        termination_reason = BackfillTerminationReason.LLM_BUDGET_EXHAUSTED
                        warnings.append("Execution-wide LLM request budget reserved for finalization; stopping adaptive rounds.")
                    break

            # Check additional evidence budget
            if len(cumulative_additional_passages) >= active_config.max_additional_evidence:
                termination_reason = BackfillTerminationReason.EVIDENCE_BUDGET_EXHAUSTED
                warnings.append(f"Additional evidence budget ({active_config.max_additional_evidence}) reached.")
                break

            # Select Eligible Gaps for this Round
            selected_gaps, excluded = self._select_eligible_gaps(
                current_gaps=current_coverage.gaps,
                investigated_gaps=investigated_gap_ids,
                max_select=active_config.max_gaps_per_round,
                investigated_signatures=investigated_signatures,
            )
            exclusion_reasons.update(excluded)

            if not selected_gaps:
                obj_suff = getattr(current_coverage, "objective_sufficiency", {}) or {}
                pending_ev = int(resource_state.get("pending_evidence_count", 0))
                if obj_suff.get("overall_sufficient") and pending_ev == 0:
                    termination_reason = BackfillTerminationReason.SUFFICIENT_EVIDENCE
                elif not investigated_gap_ids and not current_coverage.gaps:
                    termination_reason = BackfillTerminationReason.NO_ELIGIBLE_GAPS
                elif current_coverage.gaps and all(g.severity == GapSeverity.LOW for g in current_coverage.gaps):
                    termination_reason = BackfillTerminationReason.REMAINING_GAPS_IMMATERIAL
                elif not investigated_gap_ids:
                    termination_reason = BackfillTerminationReason.NO_ELIGIBLE_GAPS
                else:
                    termination_reason = BackfillTerminationReason.ALL_GAPS_RESOLVED
                break

            # Formulate Targeted Queries
            round_queries: List[TargetedQueryRecord] = []
            for gap in selected_gaps:
                queries_left = active_config.max_total_queries - (cumulative_queries_executed + len(round_queries))
                if queries_left <= 0:
                    break

                num_queries = min(active_config.max_queries_per_gap, queries_left)
                gen_kwargs: Dict[str, Any] = {
                    "gap": gap,
                    "topic": topic,
                    "max_queries": num_queries,
                    "knowledge": knowledge,
                }
                try:
                    q_sig = inspect.signature(self.query_generator.generate_queries_for_gap)
                    has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in q_sig.parameters.values())
                    if "previous_queries" in q_sig.parameters or has_varkw:
                        gen_kwargs["previous_queries"] = successful_query_identities | failed_query_identities
                    if "unsuccessful_queries" in q_sig.parameters or has_varkw:
                        gen_kwargs["unsuccessful_queries"] = failed_query_identities
                    if "privacy_safe_topic_only" in q_sig.parameters or has_varkw:
                        gen_kwargs["privacy_safe_topic_only"] = privacy_safe_topic_only
                    if "passages" in q_sig.parameters or has_varkw:
                        gen_kwargs["passages"] = cumulative_passages
                except (TypeError, ValueError):
                    pass
                gap_queries = self.query_generator.generate_queries_for_gap(**gen_kwargs)
                round_queries.extend(gap_queries)
                investigated_gap_ids.add(gap.gap_id)
                investigated_signatures.add(self._gap_signature(gap))

            if not round_queries:
                termination_reason = (
                    BackfillTerminationReason.NO_MEANINGFUL_PROGRESS
                    if (successful_query_identities or failed_query_identities)
                    else BackfillTerminationReason.QUERY_BUDGET_EXHAUSTED
                )
                break

            # Execute Targeted Retrieval
            round_passages: List[EvidencePassage] = []
            round_dup_count = 0
            round_new_domains: Set[str] = set()

            for q_rec in round_queries:
                # Check cancellation and deadlines
                if cancellation_token and cancellation_token():
                    termination_reason = BackfillTerminationReason.EXECUTION_CANCELLED
                    break
                if (time.monotonic() - start_time) >= effective_timeout:
                    q_rec.execution_status = "skipped_budget"
                    continue
                if len(cumulative_additional_passages) + len(round_passages) >= active_config.max_additional_evidence:
                    q_rec.execution_status = "skipped_budget"
                    continue

                retrieval_target = self._resolve_retrieval_target(effective_plan, q_rec.dimension_id)
                if retrieval_target is None:
                    q_rec.execution_status = "skipped_source_scope"
                    q_rec.error_message = "The gap could not be mapped to one planned retrieval source mode."
                    warnings.append(f"Query '{q_rec.query_id}' was skipped because its retrieval source mode was ambiguous.")
                    continue

                query_identity = NativeHybridRetriever._query_identity(q_rec.query_text)
                cached_query = self._has_cached_query(
                    state=resource_state,
                    query_text=q_rec.query_text,
                    retrieval_target=retrieval_target,
                    workspace_id=workspace_id,
                    project_id=project_id,
                    allowed_document_ids=allowed_document_ids,
                    retriever_offline=(
                        self._is_offline_restricted(resource_state)
                        or self._is_web_policy_denied(resource_state)
                    ),
                )
                matching_passage_locations = [
                    (collection, index)
                    for collection in (cumulative_passages, round_passages)
                    for index, passage in enumerate(collection)
                    if query_identity in {
                        NativeHybridRetriever._query_identity(passage.query),
                        *(
                            NativeHybridRetriever._query_identity(value)
                            for value in (passage.metadata or {}).get("queries", [])
                            if isinstance(value, str)
                        ),
                    }
                ]
                if query_identity in successful_query_identities and matching_passage_locations:
                    for collection, index in matching_passage_locations:
                        collection[index] = self._associate_reused_gap_passage(
                            collection[index], q_rec
                        )
                    q_rec.execution_status = "reused"
                    q_rec.passages_retrieved = len(matching_passage_locations)
                    if progress_callback is not None:
                        resource_state["adaptive_investigated_gap_ids"] = sorted(investigated_gap_ids)
                        await progress_callback([*cumulative_passages, *round_passages], resource_state)
                    continue

                if query_identity in set(resource_state.get("adaptive_executed_queries", [])):
                    q_rec.execution_status = "reused"
                    if progress_callback is not None:
                        resource_state["adaptive_investigated_gap_ids"] = sorted(investigated_gap_ids)
                        await progress_callback([*cumulative_passages, *round_passages], resource_state)
                    continue

                if remaining_provider_operations is not None and remaining_provider_operations <= 0 and not cached_query:
                    q_rec.execution_status = "skipped_budget"
                    termination_reason = BackfillTerminationReason.QUERY_BUDGET_EXHAUSTED
                    break

                # Execute retrieval for query excluding previously seen chunk IDs
                raw_passages, err_msg = await self._execute_query_retrieval(
                    query_text=q_rec.query_text,
                    stance=q_rec.perspective_stance,
                    session=session,
                    workspace_id=workspace_id,
                    project_id=project_id,
                    exclude_chunk_ids=sorted(known_chunk_ids) if known_chunk_ids else None,
                    allowed_document_ids=allowed_document_ids,
                    acquisition_state=resource_state,
                    query_record=q_rec,
                    retrieval_target=retrieval_target,
                )

                if remaining_provider_operations is not None:
                    remaining_provider_operations = max(
                        0,
                        int(operation_budget) - int(resource_state.get("operations_dispatched", 0)),
                    )

                if err_msg:
                    q_rec.execution_status = "failed"
                    q_rec.error_message = err_msg
                    failed_query_identities.add(query_identity)
                    resource_state["adaptive_failed_queries"] = sorted(failed_query_identities)
                    warnings.append(f"Query '{q_rec.query_id}' failed: {err_msg}")
                    if progress_callback is not None:
                        resource_state["adaptive_investigated_gap_ids"] = sorted(investigated_gap_ids)
                        resource_state["adaptive_investigated_gap_signatures"] = sorted(investigated_signatures)
                        await progress_callback([*cumulative_passages, *round_passages], resource_state)
                    continue

                q_rec.execution_status = "executed"
                q_rec.passages_retrieved = len(raw_passages)
                cumulative_queries_executed += 1
                successful_query_identities.add(NativeHybridRetriever._query_identity(q_rec.query_text))
                resource_state["adaptive_queries_executed"] = cumulative_queries_executed
                resource_state["adaptive_executed_queries"] = sorted(successful_query_identities)

                # Validate and Deduplicate
                for p in raw_passages:
                    cid_str = self._extract_chunk_id(p)
                    norm_txt = " ".join(p.text.split()).strip().lower() if p.text else ""
                    is_dup = False
                    if cid_str and cid_str in known_chunk_ids:
                        is_dup = True
                        round_dup_count += 1
                    elif norm_txt and norm_txt in known_texts:
                        is_dup = True
                        round_dup_count += 1

                    if is_dup:
                        if cid_str:
                            known_chunk_ids.add(cid_str)
                        continue

                    # Register new valid independent evidence
                    if cid_str:
                        known_chunk_ids.add(cid_str)
                    if norm_txt:
                        known_texts.add(norm_txt)
                    dom = p.source.domain or "vault"
                    if dom not in cumulative_independent_domains:
                        round_new_domains.add(dom)
                        cumulative_independent_domains.add(dom)

                    provenance = dict(p.metadata or {})
                    provenance.update({
                        "backfill_round": round_idx,
                        "query_id": q_rec.query_id,
                        "gap_id": q_rec.gap_id,
                        "queries": list(dict.fromkeys([*provenance.get("queries", []), q_rec.query_text])),
                    })
                    if q_rec.dimension_id and q_rec.dimension_id not in provenance.get("objective_ids", []):
                        provenance["objective_ids"] = [*provenance.get("objective_ids", []), q_rec.dimension_id]
                    p_clean = p.model_copy(update={"metadata": provenance})
                    round_passages.append(p_clean)

                if progress_callback is not None:
                    resource_state["adaptive_investigated_gap_ids"] = sorted(investigated_gap_ids)
                    await progress_callback([*cumulative_passages, *round_passages], resource_state)

                q_rec.new_independent_sources = len(round_new_domains)

            # Cumulative merging
            cumulative_duplicate_count += round_dup_count
            cumulative_additional_passages.extend(round_passages)
            cumulative_passages.extend(round_passages)

            # Let the owning orchestrator update execution knowledge before another
            # round is selected.  The callback is optional for existing callers.
            if round_passages and round_update_callback is not None:
                if cancellation_token and cancellation_token():
                    termination_reason = BackfillTerminationReason.EXECUTION_CANCELLED
                    break
                updated_knowledge = await round_update_callback(
                    cumulative_passages, round_passages, round_idx, resource_state
                )
                if updated_knowledge is not None:
                    knowledge = updated_knowledge
                if progress_callback is not None:
                    resource_state["adaptive_investigated_gap_ids"] = sorted(investigated_gap_ids)
                    await progress_callback(cumulative_passages, resource_state)

            # Check if this round yielded zero new independent evidence
            if not round_passages:
                if round_queries and all(q.execution_status == "skipped_source_scope" for q in round_queries):
                    termination_reason = BackfillTerminationReason.SOURCE_SCOPE_EXHAUSTED
                    warnings.append("Adaptive queries were skipped because no single authorized source mode could be resolved.")
                elif (time.monotonic() - start_time) >= effective_timeout:
                    termination_reason = BackfillTerminationReason.TIME_BUDGET_EXHAUSTED
                    warnings.append(f"Time budget of {effective_timeout:.1f}s exhausted during query execution.")
                elif cumulative_queries_executed >= active_config.max_total_queries:
                    termination_reason = BackfillTerminationReason.QUERY_BUDGET_EXHAUSTED
                    warnings.append("Cumulative query budget exhausted.")
                elif len(cumulative_additional_passages) >= active_config.max_additional_evidence:
                    termination_reason = BackfillTerminationReason.EVIDENCE_BUDGET_EXHAUSTED
                    warnings.append("Additional evidence budget exhausted.")
                elif remaining_provider_operations is not None and remaining_provider_operations <= 0:
                    termination_reason = BackfillTerminationReason.QUERY_BUDGET_EXHAUSTED
                    warnings.append("Execution-wide retrieval-operation budget was exhausted.")
                else:
                    warnings.append(f"Round {round_idx} retrieved 0 new non-duplicate evidence passages.")
                    termination_reason = BackfillTerminationReason.NO_NEW_EVIDENCE
                round_records.append(BackfillingRoundRecord(
                    round_index=round_idx,
                    selected_gap_ids=[g.gap_id for g in selected_gaps],
                    queries=round_queries,
                    passages_acquired_count=0,
                    independent_sources_count=0,
                    duplicate_passages_count=round_dup_count,
                    gaps_resolved_in_round=[],
                    duration_seconds=round(time.monotonic() - round_start, 3),
                ))
                break

            # Reassess affected research coverage and claims using consistent E9-A quality & E9-B contradiction inputs
            prev_gap_count = len(current_coverage.gaps)
            prev_score = current_coverage.metrics.composite_coverage_score
            updated_coverage = self._reassess_coverage(
                plan=effective_plan,
                knowledge=knowledge,
                passages=cumulative_passages,
                base_claim_verification=claim_verification,
                passages_grew=len(cumulative_passages) > len(initial_passages),
            )

            # Track gaps resolved in this round
            resolved_in_round = []
            for g in selected_gaps:
                matching_gap = next((
                    fg for fg in updated_coverage.gaps
                    if fg.category == g.category and (
                        (fg.related_dimension_id and fg.related_dimension_id == g.related_dimension_id)
                        or (fg.related_dimension_name and g.related_dimension_name and fg.related_dimension_name.lower() == g.related_dimension_name.lower())
                        or (fg.title.lower() == g.title.lower())
                    )
                ), None)
                dim = next((
                    d for d in updated_coverage.dimensions
                    if (g.related_dimension_id and d.dimension_id == g.related_dimension_id)
                    or (g.related_dimension_name and d.name.lower() == g.related_dimension_name.lower())
                ), None)
                if matching_gap is None or (dim and dim.status == CoverageStatus.INVESTIGATED):
                    resolved_in_round.append(g.gap_id)

            round_records.append(BackfillingRoundRecord(
                round_index=round_idx,
                selected_gap_ids=[g.gap_id for g in selected_gaps],
                queries=round_queries,
                passages_acquired_count=len(round_passages),
                independent_sources_count=len(round_new_domains),
                duplicate_passages_count=round_dup_count,
                gaps_resolved_in_round=resolved_in_round,
                duration_seconds=round(time.monotonic() - round_start, 3),
            ))

            current_coverage = updated_coverage

            # Objective-level sufficiency & no-progress checks (WP5 & WP7)
            obj_suff = getattr(updated_coverage, "objective_sufficiency", {}) or {}
            pending_ev = int(resource_state.get("pending_evidence_count", 0))
            if obj_suff.get("overall_sufficient") and pending_ev == 0:
                termination_reason = BackfillTerminationReason.SUFFICIENT_EVIDENCE
                break

            made_progress = bool(
                resolved_in_round
                or len(updated_coverage.gaps) < prev_gap_count
                or updated_coverage.metrics.composite_coverage_score > prev_score + 0.01
            )
            if not made_progress and len(round_new_domains) == 0:
                consecutive_no_progress_rounds += 1
            else:
                consecutive_no_progress_rounds = 0

            if consecutive_no_progress_rounds >= 2:
                termination_reason = BackfillTerminationReason.NO_MEANINGFUL_PROGRESS
                warnings.append("Adaptive investigation stopped after consecutive rounds produced no meaningful progress.")
                break

            if round_idx >= active_config.max_rounds:
                termination_reason = BackfillTerminationReason.MAX_ROUNDS_REACHED

        if prior_rounds_started >= active_config.max_rounds and not round_records:
            termination_reason = BackfillTerminationReason.MAX_ROUNDS_REACHED

        # 3. Final Reassessment and Gap Status Tally (consistent E9-A & E9-B quality inputs)
        final_coverage = self._reassess_coverage(
            plan=effective_plan,
            knowledge=knowledge,
            passages=cumulative_passages,
            base_claim_verification=claim_verification,
            passages_grew=len(cumulative_passages) > len(initial_passages),
        )

        initial_gap_ids = {g.gap_id for g in initial_coverage.gaps}
        final_gap_ids = {g.gap_id for g in final_coverage.gaps}

        resolved_ids: List[str] = []
        partially_resolved_ids: List[str] = []
        unresolved_ids: List[str] = []

        for g in initial_coverage.gaps:
            matching_final_gap = next((
                fg for fg in final_coverage.gaps
                if fg.category == g.category and (
                    (fg.related_dimension_id and fg.related_dimension_id == g.related_dimension_id)
                    or (fg.related_dimension_name and g.related_dimension_name and fg.related_dimension_name.lower() == g.related_dimension_name.lower())
                    or (fg.title.lower() == g.title.lower())
                )
            ), None)

            dim = next((
                d for d in final_coverage.dimensions
                if (g.related_dimension_id and d.dimension_id == g.related_dimension_id)
                or (g.related_dimension_name and d.name.lower() == g.related_dimension_name.lower())
            ), None)

            if matching_final_gap is None:
                if dim and dim.status == CoverageStatus.UNASSESSED:
                    unresolved_ids.append(g.gap_id)
                else:
                    resolved_ids.append(g.gap_id)
            else:
                if dim and dim.status == CoverageStatus.INVESTIGATED:
                    resolved_ids.append(g.gap_id)
                elif dim and dim.status == CoverageStatus.PARTIALLY_INVESTIGATED and dim.total_evidence_count > 0:
                    partially_resolved_ids.append(g.gap_id)
                else:
                    unresolved_ids.append(g.gap_id)

        newly_discovered_count = len(final_gap_ids - initial_gap_ids)

        total_queries_gen = sum(len(r.queries) for r in round_records)
        total_queries_exec = cumulative_queries_executed

        duration_total = round(time.monotonic() - start_time, 3)

        secondary_conditions: List[str] = []
        if any(g.category == GapCategory.UNRESOLVED_CONTRADICTION for g in final_coverage.gaps):
            secondary_conditions.append("material_unresolved_contradictions_remain")
        if int(resource_state.get("pending_evidence_count", 0)) > 0:
            secondary_conditions.append("pending_evidence_unprocessed")
        final_obj_suff = getattr(final_coverage, "objective_sufficiency", {}) or {}
        is_sufficient = bool(final_obj_suff.get("overall_sufficient")) and not secondary_conditions
        if not is_sufficient and cumulative_passages:
            secondary_conditions.append("partial_evidence_available")

        stop_metadata = {
            "primary_stop_reason": termination_reason.value,
            "secondary_conditions": secondary_conditions,
            "evidence_sufficiency": (
                "sufficient" if is_sufficient
                else "partial" if cumulative_passages
                else "insufficient"
            ),
            "material_contradictions_remaining": sum(
                1 for g in final_coverage.gaps if g.category == GapCategory.UNRESOLVED_CONTRADICTION
            ),
            "pending_evidence_count": int(resource_state.get("pending_evidence_count", 0)),
        }

        summary = GapBackfillingSummary(
            execution_status="completed",
            rounds_executed=prior_rounds_started + len(round_records),
            initial_gaps_count=len(initial_coverage.gaps),
            selected_gaps_count=len(investigated_gap_ids),
            excluded_gaps_count=len(exclusion_reasons),
            exclusion_reasons=exclusion_reasons,
            queries_generated_count=total_queries_gen,
            queries_executed_count=total_queries_exec,
            passages_retrieved_count=len(cumulative_additional_passages),
            independent_sources_added_count=len(cumulative_independent_domains),
            duplicate_passages_count=cumulative_duplicate_count,
            gaps_resolved_count=len(resolved_ids),
            gaps_partially_resolved_count=len(partially_resolved_ids),
            gaps_unresolved_count=len(unresolved_ids),
            resolved_gap_ids=resolved_ids,
            partially_resolved_gap_ids=partially_resolved_ids,
            unresolved_gap_ids=unresolved_ids,
            newly_discovered_gaps_count=newly_discovered_count,
            pre_backfill_coverage_score=pre_coverage_score,
            post_backfill_coverage_score=final_coverage.metrics.composite_coverage_score,
            termination_reason=termination_reason,
            provider_operations_dispatched=int(resource_state.get("operations_dispatched", 0)),
            provider_operations_remaining=remaining_provider_operations,
            execution_duration_seconds=duration_total,
            round_details=round_records,
            warnings=warnings,
            stop_metadata=stop_metadata,
        )

        return cumulative_passages, final_coverage, summary

    # -----------------------------------------------------------------------
    # Gap Prioritization and Selection
    # -----------------------------------------------------------------------

    @staticmethod
    def _gap_signature(gap: ResearchGapRecord) -> str:
        cat = gap.category.value if hasattr(gap.category, "value") else str(gap.category)
        dim = (gap.related_dimension_id or gap.related_dimension_name or "").strip().lower()
        title = " ".join((gap.title or "").lower().split())[:100]
        return f"{cat}|{dim}|{title}"

    def _select_eligible_gaps(
        self,
        current_gaps: Sequence[ResearchGapRecord],
        investigated_gaps: Set[str],
        max_select: int = 3,
        investigated_signatures: Optional[Set[str]] = None,
    ) -> Tuple[List[ResearchGapRecord], Dict[str, str]]:
        """Select top-priority actionable gaps prioritizing material objectives and contradictions.

        Returns:
            Tuple of (selected_gaps, excluded_gaps_dict).
        """
        eligible: List[ResearchGapRecord] = []
        excluded: Dict[str, str] = {}
        sig_set = investigated_signatures or set()

        for g in current_gaps:
            # 1. Already investigated (by ID or stable cross-round signature)
            if g.gap_id in investigated_gaps or (sig_set and self._gap_signature(g) in sig_set):
                excluded[g.gap_id] = "already_investigated_in_prior_round"
                continue

            # 2. Check actionability
            if getattr(g, "is_actionable", True) is False:
                excluded[g.gap_id] = "marked_non_actionable"
                continue

            if not g.title.strip() or not (g.related_dimension_name or g.suggested_direction or g.description):
                excluded[g.gap_id] = "lacks_actionable_retrieval_direction"
                continue

            eligible.append(g)

        # Sort by severity weight (CRITICAL > HIGH > MEDIUM > LOW), contradiction priority, and confidence
        eligible.sort(
            key=lambda g: (
                _SEVERITY_WEIGHTS.get(g.severity, 0),
                1 if g.category == GapCategory.UNRESOLVED_CONTRADICTION else 0,
                g.confidence,
            ),
            reverse=True,
        )

        selected = eligible[:max_select]
        for g in eligible[max_select:]:
            excluded[g.gap_id] = "excluded_due_to_round_selection_quota"

        return selected, excluded

    # -----------------------------------------------------------------------
    # Retrieval Execution
    # -----------------------------------------------------------------------

    @staticmethod
    def _resolve_epistemic_stance(stance: Optional[str]) -> EpistemicStance:
        """Preserve originating gap stance while mapping aliases cleanly onto EpistemicStance."""
        if not stance or not str(stance).strip():
            return EpistemicStance.EMPIRICAL
        norm = str(stance).strip().lower()
        if norm in ("adversarial", "critical"):
            return EpistemicStance.SKEPTICAL
        for member in EpistemicStance:
            if member.value.lower() == norm:
                return member
        return EpistemicStance.EMPIRICAL

    @staticmethod
    def _resolve_retrieval_target(
        plan: ResearchPlan, dimension_id: Optional[str]
    ) -> Optional[RetrievalTarget]:
        """Resolve a gap's source mode from the planned task that owns its objective."""
        tasks = list(plan.tasks)
        matches = [
            task for task in tasks
            if dimension_id and (
                dimension_id == task.task_id
                or dimension_id == f"dim_{task.task_id}"
                or dimension_id in (task.objective_ids or [])
            )
        ]
        if not matches and len(tasks) == 1:
            matches = tasks
        targets = {task.retrieval_target for task in matches}
        if len(targets) == 1:
            return next(iter(targets))
        if not matches and tasks and len({task.retrieval_target for task in tasks}) == 1:
            return tasks[0].retrieval_target
        return None

    @staticmethod
    def _has_cached_query(
        *,
        state: Dict[str, Any],
        query_text: str,
        retrieval_target: RetrievalTarget,
        workspace_id: Optional[Union[uuid.UUID, str]],
        project_id: Optional[Union[uuid.UUID, str]],
        allowed_document_ids: Optional[Sequence[uuid.UUID]],
        retriever_offline: bool,
    ) -> bool:
        """Check only execution-local modality caches; no cross-job evidence is reused."""
        cache = state.get("query_cache")
        if not isinstance(cache, dict):
            return False
        base_key = (
            NativeHybridRetriever._query_identity(query_text),
            str(workspace_id) if workspace_id else "none",
            str(project_id) if project_id else "none",
            ",".join(sorted(str(value) for value in (allowed_document_ids or []))),
            retriever_offline,
        )
        use_local = retrieval_target in (RetrievalTarget.LOCAL_VECTOR, RetrievalTarget.HYBRID)
        use_web = retrieval_target in (RetrievalTarget.WEB_SEARCH, RetrievalTarget.HYBRID) and not retriever_offline
        if retriever_offline and retrieval_target == RetrievalTarget.WEB_SEARCH:
            use_local = True
        return bool(
            (use_local and ("local",) + base_key in cache)
            or (use_web and ("web",) + base_key in cache)
        )

    @staticmethod
    def _associate_reused_gap_passage(
        passage: EvidencePassage, query_record: TargetedQueryRecord
    ) -> EvidencePassage:
        """Retain canonical evidence identity while merging query and objective provenance."""
        metadata = dict(passage.metadata or {})
        for key, values in (
            ("queries", [query_record.query_text]),
            ("objective_ids", [query_record.dimension_id]),
            ("task_objectives", [query_record.objective]),
            ("backfill_gap_ids", [query_record.gap_id]),
            ("backfill_query_ids", [query_record.query_id]),
        ):
            merged = list(metadata.get(key, []))
            for value in values:
                if value and value not in merged:
                    merged.append(value)
            metadata[key] = merged
        return passage.model_copy(update={"metadata": metadata})

    async def _execute_query_retrieval(
        self,
        query_text: str,
        stance: Optional[str],
        session: Optional[AsyncSession],
        workspace_id: Optional[Union[uuid.UUID, str]],
        project_id: Optional[Union[uuid.UUID, str]],
        exclude_chunk_ids: Optional[Sequence[str]] = None,
        allowed_document_ids: Optional[Sequence[uuid.UUID]] = None,
        acquisition_state: Optional[Dict[str, Any]] = None,
        query_record: Optional[TargetedQueryRecord] = None,
        retrieval_target: Optional[RetrievalTarget] = None,
    ) -> Tuple[List[EvidencePassage], Optional[str]]:
        """Execute single-query retrieval via web search and local vector service."""
        import inspect

        ep_stance = self._resolve_epistemic_stance(stance)
        retries = 0
        last_error = None
        state = acquisition_state if isinstance(acquisition_state, dict) else self.retriever.create_acquisition_state()
        if not isinstance(state, dict):
            state = NativeHybridRetriever.create_acquisition_state()
        operation_budget = state.get("provider_operations_budget")
        if retrieval_target is None:
            return [], "No authorized planned retrieval target is available for this gap."
        offline_restricted = self._is_offline_restricted(state)
        web_denied = offline_restricted or self._is_web_policy_denied(state)
        use_local = retrieval_target in (RetrievalTarget.LOCAL_VECTOR, RetrievalTarget.HYBRID)
        use_web = retrieval_target in (RetrievalTarget.WEB_SEARCH, RetrievalTarget.HYBRID) and not web_denied
        source_mode = getattr(self.retriever, "source_mode", None)
        source_mode_value = getattr(source_mode, "value", str(source_mode or "hybrid"))
        if source_mode_value == "knowledge_base":
            use_web = False
        elif source_mode_value == "internet":
            use_local = False
        if offline_restricted and source_mode_value != "internet" and retrieval_target == RetrievalTarget.WEB_SEARCH:
            use_local = True  # Preserve the existing offline-to-local fallback contract.

        while retries <= self.config.max_retries_per_query:
            try:
                passages: List[EvidencePassage] = []
                errors: List[str] = []

                def operations_remaining() -> Optional[int]:
                    if operation_budget is None:
                        return None
                    return max(0, int(operation_budget) - int(state.get("operations_dispatched", 0)))

                # Preserve legacy fallback behavior when no execution-wide ledger was supplied.
                # Production orchestration always supplies the shared ledger and gates each modality.
                web_provider = getattr(self.retriever, "web_provider", None)
                web_available = (
                    use_web
                    and not web_denied
                    and web_provider is not None
                    and bool(getattr(web_provider, "is_configured", False))
                    and bool(getattr(web_provider, "allow_live_execution", True))
                )
                local_available = use_local and session is not None and workspace_id is not None
                query_cache = state.setdefault("query_cache", {})
                query_base_key = (
                    NativeHybridRetriever._query_identity(query_text),
                    str(workspace_id) if workspace_id else "none",
                    str(project_id) if project_id else "none",
                    ",".join(sorted(str(value) for value in (allowed_document_ids or []))),
                    offline_restricted,
                )
                local_key = ("local",) + query_base_key
                web_key = ("web",) + query_base_key
                if use_web and web_key in query_cache:
                    web_passages = [
                        self._associate_reused_gap_passage(p, query_record)
                        for p in query_cache[web_key]
                    ] if query_record else list(query_cache[web_key])
                    passages.extend(web_passages)
                elif use_web and (operation_budget is None or (web_available and (operations_remaining() or 0) > 0)):
                    web_passages, web_err = await self.retriever._execute_web_retrieval(
                        query=query_text,
                        max_results=5,
                        stance=ep_stance,
                        task_id=f"backfill:{query_record.gap_id}" if query_record else "backfill_task",
                        objective_ids=[query_record.dimension_id] if query_record and query_record.dimension_id else None,
                        task_objective=query_record.objective if query_record else None,
                        acquisition_state=state,
                    )
                    if web_err:
                        errors.append(web_err)
                    else:
                        query_cache[web_key] = list(web_passages)
                    passages.extend(web_passages)

                if use_local and local_key in query_cache:
                    local_passages = [
                        self._associate_reused_gap_passage(p, query_record)
                        for p in query_cache[local_key]
                    ] if query_record else list(query_cache[local_key])
                    passages.extend(local_passages)
                elif local_available and (operation_budget is None or (operations_remaining() or 0) > 0):
                    state["operations_dispatched"] = int(state.get("operations_dispatched", 0)) + 1

                    local_kwargs: Dict[str, Any] = {
                        "session": session,
                        "workspace_id": uuid.UUID(str(workspace_id)),
                        "project_id": uuid.UUID(str(project_id)) if project_id else None,
                        "query": query_text,
                        "top_k": 5,
                        "stance": ep_stance,
                        "task_id": "backfill_task",
                        "allowed_document_ids": allowed_document_ids,
                        "objective_ids": [query_record.dimension_id] if query_record and query_record.dimension_id else None,
                        "task_objective": query_record.objective if query_record else None,
                    }
                    if exclude_chunk_ids:
                        try:
                            sig = inspect.signature(self.retriever._execute_local_retrieval)
                            if "exclude_chunk_ids" in sig.parameters or any(
                                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                            ):
                                local_kwargs["exclude_chunk_ids"] = exclude_chunk_ids
                        except (TypeError, ValueError):
                            pass
                    local_passages, local_err = await self.retriever._execute_local_retrieval(**local_kwargs)
                    if local_err:
                        state["failed_operations"] = int(state.get("failed_operations", 0)) + 1
                        errors.append(local_err)
                    else:
                        query_cache[local_key] = list(local_passages)
                    passages.extend(local_passages)

                if not web_available and not local_available and not passages:
                    return [], "No authorized retrieval modality is available for the planned source mode."

                if operation_budget is not None and operations_remaining() == 0 and not passages and not errors:
                    return [], "provider_operation_budget_exhausted"
                if passages or not errors:
                    return passages, None
                if operation_budget is not None and operations_remaining() == 0:
                    return [], "provider_operation_budget_exhausted"
                last_error = "; ".join(errors)
                retries += 1
                if retries > self.config.max_retries_per_query:
                    break
            except Exception as exc:
                last_error = str(exc)
                retries += 1
                logger.warning(
                    "Backfilling retrieval retry %d/%d failed (%s)",
                    retries,
                    self.config.max_retries_per_query,
                    type(exc).__name__,
                )

        return [], f"Failed after {retries} retries: {last_error}"
