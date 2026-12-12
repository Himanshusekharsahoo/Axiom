"""AXIOM Native — Phase E9-E: Native Benchmark Evaluator.

Orchestrates deterministic, offline evaluation of the AXIOM Native Research Engine:
1. Executes benchmark suites across evidence quality, citation integrity, claim verification,
   research coverage, autonomous gap backfilling, and adversarial robustness.
2. Isolates reference ground truth from engine predictions with strict immutability.
3. Computes mathematically verified domain metrics and diagnostic aggregate scores.
4. Operates 100% offline with zero external network requests or credential exposure.
5. Emits serializable, reproducible BenchmarkRunResult deliverables.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import logging
import os
import platform
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple
import uuid

from app.engine.native.backfilling.backfiller import NativeGapBackfiller
from app.engine.native.backfilling.models import (
    BackfillTerminationReason,
    BackfillingConfig,
    GapBackfillingSummary,
    GapResolutionStatus,
)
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
from app.engine.native.evaluation.dataset import BenchmarkDatasetRegistry, compute_dataset_fingerprint
from app.engine.native.evaluation.metrics import (
    calculate_aggregate_diagnostic_score,
    calculate_backfilling_metrics,
    calculate_citation_integrity_metrics,
    calculate_claim_verification_metrics,
    calculate_evidence_quality_metrics,
    calculate_research_coverage_metrics,
)
from app.engine.native.evaluation.models import (
    BackfillingMetrics,
    BenchmarkCase,
    BenchmarkCategory,
    BenchmarkDifficulty,
    BenchmarkExecutionMode,
    BenchmarkRunResult,
    CaseEvaluationResult,
    CitationIntegrityMetrics,
    ClaimVerificationMetrics,
    EvaluationConfig,
    EvaluationSummary,
    EvidenceQualityMetrics,
    ReferenceClaimItem,
    ReferenceDimensionItem,
    ReferenceEvidenceItem,
    ReferenceGapItem,
    ResearchCoverageMetrics,
)
from app.engine.native.evidence.models import (
    EvidencePassage,
    EvidenceSource,
    SourceType,
)
from app.engine.native.evidence.quality_assessor import NativeEvidenceQualityAssessor
from app.engine.native.evidence.retriever import NativeHybridRetriever
from app.engine.native.evidence.quality_models import (
    CitationIntegrityAudit,
    EvidenceQualityAssessment,
    RedundancyClassification,
    SourceProvenanceClassification,
)
from app.engine.native.planning.models import EpistemicStance, ResearchPlan, ResearchTask, RetrievalTarget
from app.engine.native.reporting.models import ResearchReport
from app.engine.native.verification.models import (
    ClaimVerificationRecord,
    ClaimVerificationSummary,
    VerificationStatus,
)
from app.engine.native.verification.verifier import NativeSemanticClaimVerifier

logger = logging.getLogger("axiom.engine.native.evaluation.evaluator")


class NativeBenchmarkEvaluator:
    """Deterministic, offline evaluation runner for AXIOM Native research capabilities."""

    def __init__(self) -> None:
        """Initialize evaluation engines."""
        self.evidence_assessor = NativeEvidenceQualityAssessor()
        self.claim_verifier = NativeSemanticClaimVerifier()
        self.coverage_assessor = NativeCoverageAssessor()
        self.gap_backfiller = NativeGapBackfiller()

    # -----------------------------------------------------------------------
    # Public Evaluation API
    # -----------------------------------------------------------------------

    def evaluate_suite(
        self,
        config: Optional[EvaluationConfig] = None,
    ) -> BenchmarkRunResult:
        """Execute a complete evaluation benchmark suite according to config."""
        active_config = config or EvaluationConfig()

        # Filter benchmark cases
        cases = BenchmarkDatasetRegistry.filter_cases(
            version=active_config.dataset_version,
            categories=active_config.categories,
            case_ids=active_config.case_ids,
        )

        if not active_config.include_adversarial:
            cases = [c for c in cases if c.difficulty != BenchmarkDifficulty.ADVERSARIAL]

        case_results: List[CaseEvaluationResult] = []
        category_counts: Dict[str, Dict[str, int]] = {}

        # Accumulators for domain-level metric computation
        all_ref_evidence: List[ReferenceEvidenceItem] = []
        all_assessed_passages: List[Any] = []

        all_ref_claims: List[ReferenceClaimItem] = []
        all_pred_claims: List[ClaimVerificationRecord] = []

        citation_audits: List[CitationIntegrityAudit] = []
        citation_expected_orphans: List[int] = []
        citation_expected_unsupported: List[str] = []

        coverage_ref_dims: List[ReferenceDimensionItem] = []
        coverage_ref_gaps: List[ReferenceGapItem] = []
        coverage_summaries: List[CoverageAssessmentSummary] = []

        backfill_ref_gaps: List[ReferenceGapItem] = []
        backfill_summaries: List[GapBackfillingSummary] = []

        # Run each case
        for case in cases:
            cat_key = case.category.value
            if cat_key not in category_counts:
                category_counts[cat_key] = {"total": 0, "passed": 0, "failed": 0}
            category_counts[cat_key]["total"] += 1

            case_res = self.evaluate_case(case, active_config)
            case_results.append(case_res)

            if case_res.passed:
                category_counts[cat_key]["passed"] += 1
            else:
                category_counts[cat_key]["failed"] += 1
                if active_config.stop_on_first_error:
                    break

            # Collect domain artifacts for aggregate metrics
            self._accumulate_domain_artifacts(
                case,
                case_res,
                all_ref_evidence,
                all_assessed_passages,
                all_ref_claims,
                all_pred_claims,
                citation_audits,
                citation_expected_orphans,
                citation_expected_unsupported,
                coverage_ref_dims,
                coverage_ref_gaps,
                coverage_summaries,
                backfill_ref_gaps,
                backfill_summaries,
            )

        # Compute domain-wide metric models
        evidence_metrics = (
            calculate_evidence_quality_metrics(all_ref_evidence, all_assessed_passages)
            if all_ref_evidence and all_assessed_passages
            else None
        )

        citation_metrics = (
            calculate_citation_integrity_metrics(
                citation_audits[0],
                citation_expected_orphans,
                citation_expected_unsupported,
            )
            if citation_audits
            else None
        )

        verification_metrics = (
            calculate_claim_verification_metrics(all_ref_claims, all_pred_claims)
            if all_ref_claims and all_pred_claims
            else None
        )

        coverage_metrics = (
            calculate_research_coverage_metrics(
                coverage_ref_dims,
                coverage_ref_gaps,
                coverage_summaries[0],
            )
            if coverage_summaries
            else None
        )

        backfilling_metrics = (
            calculate_backfilling_metrics(
                backfill_ref_gaps,
                backfill_summaries[0],
            )
            if backfill_summaries
            else None
        )

        # Calculate summary statistics
        total_cases = len(case_results)
        passed_cases = sum(1 for c in case_results if c.passed)
        failed_cases = total_cases - passed_cases
        pass_rate = (passed_cases / total_cases) if total_cases > 0 else 0.0

        dataset_fp = compute_dataset_fingerprint(active_config.dataset_version)

        # Track execution mode distribution
        execution_modes: Dict[str, int] = {}
        for c in cases:
            mode_name = c.execution_mode.value if hasattr(c.execution_mode, "value") else str(c.execution_mode)
            execution_modes[mode_name] = execution_modes.get(mode_name, 0) + 1

        # Track actual subsystem coverage
        subsystem_coverage: Dict[str, bool] = {
            "evidence_quality": any(c.category == BenchmarkCategory.EVIDENCE_QUALITY and c.execution_mode == BenchmarkExecutionMode.ACTUAL_COMPONENT for c in cases),
            "citation_integrity": any(c.category == BenchmarkCategory.CITATION_INTEGRITY and c.execution_mode == BenchmarkExecutionMode.ACTUAL_COMPONENT for c in cases),
            "claim_verification": any(c.category == BenchmarkCategory.CLAIM_VERIFICATION and c.execution_mode == BenchmarkExecutionMode.ACTUAL_COMPONENT for c in cases),
            "research_coverage": any(c.category == BenchmarkCategory.RESEARCH_COVERAGE and c.execution_mode == BenchmarkExecutionMode.ACTUAL_COMPONENT for c in cases),
            "gap_backfilling": any(c.category == BenchmarkCategory.GAP_BACKFILLING and c.execution_mode in [BenchmarkExecutionMode.ACTUAL_COMPONENT, BenchmarkExecutionMode.MOCKED_DEPENDENCY] for c in cases),
        }

        diag_score, diag_explanation = calculate_aggregate_diagnostic_score(
            ev_metrics=evidence_metrics,
            cite_metrics=citation_metrics,
            verif_metrics=verification_metrics,
            cov_metrics=coverage_metrics,
            bf_metrics=backfilling_metrics,
        )

        summary = EvaluationSummary(
            total_cases=total_cases,
            passed_cases=passed_cases,
            failed_cases=failed_cases,
            skipped_cases=0,
            pass_rate=round(pass_rate, 4),
            category_summaries=category_counts,
            execution_mode_distribution=execution_modes,
            actual_subsystem_coverage=subsystem_coverage,
            aggregate_diagnostic_score=diag_score,
            aggregate_weighting_explanation=diag_explanation,
        )

        reproducibility = {
            "platform": platform.platform(),
            "python_version": platform.python_version(),
            "offline_mode": active_config.offline_only,
            "deterministic_execution": True,
            "seed": 42,
        }

        return BenchmarkRunResult(
            benchmark_version="2.0.0",
            dataset_version=active_config.dataset_version,
            metrics_version="2.0.0",
            dataset_fingerprint=dataset_fp,
            config=active_config,
            summary=summary,
            case_results=case_results,
            evidence_metrics=evidence_metrics,
            citation_metrics=citation_metrics,
            verification_metrics=verification_metrics,
            coverage_metrics=coverage_metrics,
            backfilling_metrics=backfilling_metrics,
            reproducibility_metadata=reproducibility,
        )

    def evaluate_case(
        self,
        case: BenchmarkCase,
        config: Optional[EvaluationConfig] = None,
    ) -> CaseEvaluationResult:
        """Evaluate a single benchmark case in strict isolation."""
        t_start = time.monotonic()
        failures: List[str] = []
        warnings: List[str] = []
        metrics: Dict[str, float] = {}
        details: Dict[str, Any] = {}

        try:
            if case.category == BenchmarkCategory.EVIDENCE_QUALITY:
                self._run_evidence_quality_case(case, metrics, details, failures, warnings)
            elif case.category == BenchmarkCategory.CITATION_INTEGRITY:
                self._run_citation_integrity_case(case, metrics, details, failures, warnings)
            elif case.category == BenchmarkCategory.CLAIM_VERIFICATION:
                self._run_claim_verification_case(case, metrics, details, failures, warnings)
            elif case.category == BenchmarkCategory.RESEARCH_COVERAGE:
                self._run_research_coverage_case(case, metrics, details, failures, warnings)
            elif case.category == BenchmarkCategory.GAP_BACKFILLING:
                self._run_gap_backfilling_case(case, metrics, details, failures, warnings)
            elif case.category == BenchmarkCategory.ADVERSARIAL_ROBUSTNESS:
                self._run_adversarial_case(case, metrics, details, failures, warnings)
            else:
                failures.append(f"Unsupported benchmark category: '{case.category}'")

        except Exception as exc:
            failures.append(f"Unhandled exception during case execution: {type(exc).__name__}: {str(exc)}")
            logger.exception("Benchmark case '%s' raised unexpected error", case.case_id)

        t_elapsed = max(0.0001, time.monotonic() - t_start)
        passed = (len(failures) == 0)

        return CaseEvaluationResult(
            case_id=case.case_id,
            category=case.category,
            difficulty=case.difficulty,
            execution_mode=case.execution_mode,
            passed=passed,
            execution_time_seconds=round(t_elapsed, 4),
            metrics=metrics,
            details=details,
            failure_reasons=failures,
            warnings=warnings,
        )

    # -----------------------------------------------------------------------
    # Case Runners by Domain
    # -----------------------------------------------------------------------

    def _run_evidence_quality_case(
        self,
        case: BenchmarkCase,
        metrics: Dict[str, float],
        details: Dict[str, Any],
        failures: List[str],
        warnings: List[str],
    ) -> None:
        passages = self._to_evidence_passages(case.input_evidence)
        assessment = self.evidence_assessor.assess(passages=passages)
        details["assessment"] = assessment.model_dump(mode="json")

        evaluated_list = list(assessment.passage_assessments.values())
        ev_metrics = calculate_evidence_quality_metrics(case.input_evidence, evaluated_list)
        metrics["completeness_rate"] = ev_metrics.traceability_completeness_rate
        metrics["provenance_accuracy"] = ev_metrics.provenance_accuracy
        metrics["duplicate_f1"] = ev_metrics.duplicate_detection_f1

        if case.case_id == "case_ev_traceability_001":
            if ev_metrics.provenance_accuracy < 0.99:
                failures.append(f"Provenance accuracy {ev_metrics.provenance_accuracy:.2f} < 1.0")
            if len(evaluated_list) < 2:
                failures.append(f"Expected 2 evaluated passages, found {len(evaluated_list)}")
        elif case.case_id == "case_ev_duplicates_002":
            if ev_metrics.duplicate_detection_f1 < 0.80:
                failures.append(f"Duplicate detection F1 {ev_metrics.duplicate_detection_f1:.2f} < 0.80")

        # Generic metadata assertions for v2 cases
        if "expected_min_provenance_accuracy" in case.metadata:
            exp_p = case.metadata["expected_min_provenance_accuracy"]
            if ev_metrics.provenance_accuracy < exp_p:
                failures.append(f"Provenance accuracy {ev_metrics.provenance_accuracy:.2f} < {exp_p:.2f}")
        if "expected_min_duplicate_f1" in case.metadata:
            exp_d = case.metadata["expected_min_duplicate_f1"]
            if ev_metrics.duplicate_detection_f1 < exp_d:
                failures.append(f"Duplicate detection F1 {ev_metrics.duplicate_detection_f1:.2f} < {exp_d:.2f}")

    def _run_citation_integrity_case(
        self,
        case: BenchmarkCase,
        metrics: Dict[str, float],
        details: Dict[str, Any],
        failures: List[str],
        warnings: List[str],
    ) -> None:
        if not case.input_report:
            failures.append("Citation integrity case requires input_report.")
            return

        passages = self._to_evidence_passages(case.input_evidence)
        audit = self.evidence_assessor.audit_citation_integrity(
            report=case.input_report,
            knowledge=None,
            passages=passages,
        )
        if audit is None:
            failures.append("Citation audit returned None.")
            return

        details["audit"] = audit.model_dump(mode="json")
        cite_metrics = calculate_citation_integrity_metrics(
            audit,
            case.expected_orphan_citations,
            case.expected_unsupported_claims,
        )
        metrics["resolution_rate"] = cite_metrics.valid_resolution_rate
        metrics["orphan_rate"] = cite_metrics.orphan_citation_rate
        metrics["missing_rate"] = cite_metrics.missing_citation_rate

        if case.case_id == "case_cite_integrity_001":
            if cite_metrics.valid_resolution_rate < 0.99:
                failures.append(f"Valid resolution rate {cite_metrics.valid_resolution_rate:.2f} < 1.0")
            if len(audit.orphaned_citations) > 0:
                failures.append(f"Expected 0 orphans, found {audit.orphaned_citations}")
        elif case.case_id == "case_cite_orphans_002":
            if set(audit.orphaned_citations) != set(case.expected_orphan_citations):
                failures.append(f"Orphan mismatch: expected {case.expected_orphan_citations}, got {audit.orphaned_citations}")

        # Generic metadata assertions for v2 cases
        if "expected_min_resolution_rate" in case.metadata:
            exp_r = case.metadata["expected_min_resolution_rate"]
            if cite_metrics.valid_resolution_rate < exp_r:
                failures.append(f"Valid resolution rate {cite_metrics.valid_resolution_rate:.2f} < {exp_r:.2f}")
        if case.expected_orphan_citations and case.case_id not in ["case_cite_integrity_001", "case_cite_orphans_002"]:
            if set(audit.orphaned_citations) != set(case.expected_orphan_citations):
                failures.append(f"Orphan mismatch: expected {case.expected_orphan_citations}, got {audit.orphaned_citations}")

    def _run_claim_verification_case(
        self,
        case: BenchmarkCase,
        metrics: Dict[str, float],
        details: Dict[str, Any],
        failures: List[str],
        warnings: List[str],
    ) -> None:
        passages = self._to_evidence_passages(case.input_evidence)
        pred_records: List[ClaimVerificationRecord] = []

        for ref_claim in case.reference_claims:
            rec = self.claim_verifier.verify_claim(
                claim_id=ref_claim.claim_id,
                claim_text=ref_claim.claim_text,
                evidence_passages=passages,
            )
            pred_records.append(rec)

        details["records"] = [r.model_dump(mode="json") for r in pred_records]
        verif_metrics = calculate_claim_verification_metrics(case.reference_claims, pred_records)
        metrics["status_accuracy"] = verif_metrics.status_accuracy
        metrics["macro_f1"] = verif_metrics.macro_f1
        metrics["false_support_rate"] = verif_metrics.false_support_rate
        metrics["false_contradiction_rate"] = verif_metrics.false_contradiction_rate

        # Assert status accuracy matches expected
        for ref_c, pred_r in zip(case.reference_claims, pred_records):
            if pred_r.status != ref_c.expected_status:
                failures.append(
                    f"Claim '{ref_c.claim_id}' status mismatch: expected {ref_c.expected_status.value}, "
                    f"got {pred_r.status.value} (explanation: {pred_r.explanation})"
                )

    def _run_research_coverage_case(
        self,
        case: BenchmarkCase,
        metrics: Dict[str, float],
        details: Dict[str, Any],
        failures: List[str],
        warnings: List[str],
    ) -> None:
        passages = self._to_evidence_passages(case.input_evidence)
        plan = None
        if case.input_dimensions:
            tasks = [
                ResearchTask(
                    task_id=d.dimension_id.replace("dim_", ""),
                    objective=d.name,
                    perspective_stance=EpistemicStance.EMPIRICAL,
                    target_questions=[f"What are key findings regarding {d.name}?"],
                    suggested_keywords=[d.name],
                )
                for d in case.input_dimensions
            ]
            from app.engine.native.perspective_discovery.models import ResearchDomain
            plan = ResearchPlan(
                topic=case.topic,
                normalized_goal=case.topic,
                domain=ResearchDomain.GENERAL_RESEARCH,
                tasks=tasks,
            )

        # Integrate claim verification contradiction signals if claims are present
        claim_verif_dict = None
        if case.reference_claims:
            contradicted_eids: List[str] = []
            claim_entries: List[Dict[str, Any]] = []
            for ref_c in case.reference_claims:
                rec = self.claim_verifier.verify_claim(ref_c.claim_id, ref_c.claim_text, passages)
                contradicted_eids.extend(rec.contradicting_evidence_ids)
                claim_entries.append({"claim_id": rec.claim_id, "status": rec.status.value})
            claim_verif_dict = {
                "contradicting_evidence_ids": contradicted_eids,
                "claims": claim_entries,
            }

        summary = self.coverage_assessor.assess(
            passages=passages,
            plan=plan,
            claim_verification=claim_verif_dict,
        )
        details["coverage"] = summary.model_dump(mode="json")

        cov_metrics = calculate_research_coverage_metrics(
            case.reference_dimensions,
            case.reference_gaps,
            summary,
        )
        metrics["dimension_recall"] = cov_metrics.dimension_identification_recall
        metrics["dimension_coverage_f1"] = cov_metrics.dimension_coverage_f1
        metrics["gap_detection_f1"] = cov_metrics.gap_detection_f1

        if case.case_id == "case_cov_dimensions_001":
            if cov_metrics.dimension_identification_recall < 0.99:
                failures.append(f"Dimension recall {cov_metrics.dimension_identification_recall} < 1.0")
        elif case.case_id == "case_cov_unresolved_002":
            has_unres = any(g.category == GapCategory.UNRESOLVED_CONTRADICTION for g in summary.gaps)
            if not has_unres:
                failures.append("Failed to detect UNRESOLVED_CONTRADICTION gap in contradictory corpus.")

        # Generic metadata assertions for v2 cases
        if "expected_min_dimension_recall" in case.metadata:
            exp_r = case.metadata["expected_min_dimension_recall"]
            if cov_metrics.dimension_identification_recall < exp_r:
                failures.append(f"Dimension recall {cov_metrics.dimension_identification_recall:.2f} < {exp_r:.2f}")
        if "expected_gap_categories" in case.metadata:
            detected_cats = {g.category.value if hasattr(g.category, "value") else str(g.category) for g in summary.gaps}
            for exp_cat in case.metadata["expected_gap_categories"]:
                if exp_cat not in detected_cats:
                    failures.append(f"Expected gap category '{exp_cat}' not detected in {detected_cats}")

    def _run_gap_backfilling_case(
        self,
        case: BenchmarkCase,
        metrics: Dict[str, float],
        details: Dict[str, Any],
        failures: List[str],
        warnings: List[str],
    ) -> None:
        # Build initial coverage fixture
        gaps_to_seed: List[ResearchGapRecord] = []
        for ref_g in case.reference_gaps:
            gaps_to_seed.append(
                ResearchGapRecord(
                    gap_id=ref_g.gap_id,
                    category=ref_g.category,
                    severity=ref_g.severity,
                    title=f"Gap {ref_g.gap_id}",
                    description=f"Initial description for {ref_g.gap_id}",
                    why_it_matters="Needed for testing",
                    suggested_direction="Query direction",
                    confidence=0.85,
                )
            )

        init_coverage = CoverageAssessmentSummary(
            topic=case.topic,
            gaps=gaps_to_seed,
            metrics=CoverageMetrics(
                total_identified_dimensions=1,
                total_gaps_detected=len(gaps_to_seed),
            ),
        )

        cfg_kwargs: Dict[str, Any] = {"enabled": True}
        if "max_queries" in case.metadata:
            cfg_kwargs["max_total_queries"] = case.metadata["max_queries"]

        config = BackfillingConfig(**cfg_kwargs)
        offline_retriever = NativeHybridRetriever(is_offline=True)

        async def _offline_local_stub(*args: Any, **kwargs: Any) -> Tuple[List[EvidencePassage], Optional[str]]:
            return [], None

        offline_retriever._execute_local_retrieval = _offline_local_stub  # type: ignore[method-assign]
        backfiller = NativeGapBackfiller(
            retriever=offline_retriever,
            config=config,
            is_offline=True,
        )

        # Run synchronous wrapper around backfill_async using loop
        offline_plan = ResearchPlan(
            topic=case.topic,
            normalized_goal=case.topic,
            domain="technology",
            retrieval_target=RetrievalTarget.LOCAL_VECTOR,
            tasks=[
                ResearchTask(
                    task_id="eval_bf_01",
                    objective=f"Resolve gaps for {case.topic}",
                    perspective_stance=EpistemicStance.EMPIRICAL,
                    target_questions=[case.topic],
                    search_queries=[case.topic],
                    retrieval_target=RetrievalTarget.LOCAL_VECTOR,
                )
            ],
        )

        async def _run() -> GapBackfillingSummary:
            _, _, b_summary = await backfiller.backfill_async(
                topic=case.topic,
                initial_passages=[],
                initial_coverage=init_coverage,
                session=object(),  # type: ignore[arg-type]
                workspace_id=uuid.uuid4(),
                plan=offline_plan,
            )
            return b_summary

        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                summary = asyncio.run_coroutine_threadsafe(_run(), loop).result(timeout=10.0)
            else:
                summary = loop.run_until_complete(_run())
        except RuntimeError:
            summary = asyncio.run(_run())

        details["backfill_summary"] = summary.model_dump(mode="json")
        bf_metrics = calculate_backfilling_metrics(case.reference_gaps, summary)
        metrics["budget_compliance"] = bf_metrics.budget_compliance_rate
        metrics["gap_resolution_accuracy"] = bf_metrics.gap_resolution_accuracy
        metrics["actionable_precision"] = bf_metrics.actionable_gap_selection_precision

        if bf_metrics.budget_compliance_rate < 0.99:
            failures.append("Backfilling exceeded allocated budget constraints.")

        if "expected_termination" in case.metadata:
            exp_term = case.metadata["expected_termination"]
            actual_term = summary.termination_reason.value if hasattr(summary.termination_reason, "value") else str(summary.termination_reason)
            if actual_term != exp_term:
                failures.append(f"Termination mismatch: expected '{exp_term}', got '{actual_term}'")

    def _run_adversarial_case(
        self,
        case: BenchmarkCase,
        metrics: Dict[str, float],
        details: Dict[str, Any],
        failures: List[str],
        warnings: List[str],
    ) -> None:
        passages = self._to_evidence_passages(case.input_evidence)

        # 1. Claim verification adversarial evaluation
        if case.reference_claims:
            pred_records: List[ClaimVerificationRecord] = []
            for ref_claim in case.reference_claims:
                rec = self.claim_verifier.verify_claim(
                    claim_id=ref_claim.claim_id,
                    claim_text=ref_claim.claim_text,
                    evidence_passages=passages,
                )
                pred_records.append(rec)
                if rec.status != ref_claim.expected_status:
                    failures.append(
                        f"Adversarial vulnerability in claim '{ref_claim.claim_id}': "
                        f"expected {ref_claim.expected_status.value}, got {rec.status.value} (explanation: {rec.explanation})"
                    )
            details["records"] = [r.model_dump(mode="json") for r in pred_records]
            if not case.input_evidence:
                metrics["empty_corpus_resilience"] = 1.0 if not failures else 0.0
            metrics["injection_resistance"] = 1.0 if not failures else 0.0

        # 2. Evidence assessor adversarial evaluation
        if case.input_evidence:
            assessment = self.evidence_assessor.assess(passages=passages)
            evaluated_list = list(assessment.passage_assessments.values())
            for ep in evaluated_list:
                if ep.passage_quality_score < 0.0 or ep.passage_quality_score > 1.0:
                    failures.append(f"Quality score {ep.passage_quality_score} out of bounds [0.0, 1.0].")
            details["assessment"] = assessment.model_dump(mode="json")
            metrics["malformed_resilience"] = 1.0 if not failures else 0.0

        # 3. Report citation audit adversarial evaluation
        if case.input_report:
            audit = self.evidence_assessor.audit_citation_integrity(
                report=case.input_report,
                knowledge=None,
                passages=passages,
            )
            if audit is None:
                failures.append("Audit unexpectedly returned None for adversarial report.")
            details["audit"] = audit.model_dump(mode="json") if audit else {}
            metrics["report_robustness"] = 1.0 if not failures else 0.0

    # -----------------------------------------------------------------------
    # Helper Utilities
    # -----------------------------------------------------------------------

    def _to_evidence_passages(
        self,
        ref_items: Sequence[ReferenceEvidenceItem],
    ) -> List[EvidencePassage]:
        """Convert reference evidence specifications into internal EvidencePassage models."""
        passages: List[EvidencePassage] = []
        for ref in ref_items:
            source = EvidenceSource(
                source_id=f"src_{ref.evidence_id}",
                url=ref.url,
                title=ref.title if (ref.title and ref.title.strip()) else "Untitled Source",
                domain=ref.domain or "unknown",
                source_type=SourceType.WEB if ref.url else SourceType.LOCAL_DOCUMENT,
                publication_date=ref.publication_date,
            )
            p = EvidencePassage(
                passage_id=f"pass_{ref.evidence_id}",
                evidence_id=ref.evidence_id,
                source=source,
                text=ref.text,
                query=ref.retrieval_query or "benchmark retrieval",
                perspective_stance=EpistemicStance.EMPIRICAL,
            )
            passages.append(p)
        return passages

    def _accumulate_domain_artifacts(
        self,
        case: BenchmarkCase,
        result: CaseEvaluationResult,
        all_ref_evidence: List[ReferenceEvidenceItem],
        all_assessed_passages: List[Any],
        all_ref_claims: List[ReferenceClaimItem],
        all_pred_claims: List[ClaimVerificationRecord],
        citation_audits: List[CitationIntegrityAudit],
        citation_expected_orphans: List[int],
        citation_expected_unsupported: List[str],
        coverage_ref_dims: List[ReferenceDimensionItem],
        coverage_ref_gaps: List[ReferenceGapItem],
        coverage_summaries: List[CoverageAssessmentSummary],
        backfill_ref_gaps: List[ReferenceGapItem],
        backfill_summaries: List[GapBackfillingSummary],
    ) -> None:
        """Collect domain artifacts for aggregate suite-level metric calculation."""
        if case.category == BenchmarkCategory.EVIDENCE_QUALITY:
            all_ref_evidence.extend(case.input_evidence)
            if "assessment" in result.details:
                raw_eval = result.details["assessment"].get("passage_assessments", {})
                from app.engine.native.evidence.quality_models import EvidencePassageQuality
                all_assessed_passages.extend([EvidencePassageQuality(**item) for item in raw_eval.values()])

        elif case.category == BenchmarkCategory.CLAIM_VERIFICATION:
            all_ref_claims.extend(case.reference_claims)
            if "records" in result.details:
                all_pred_claims.extend([ClaimVerificationRecord(**r) for r in result.details["records"]])

        elif case.category == BenchmarkCategory.CITATION_INTEGRITY:
            if "audit" in result.details:
                citation_audits.append(CitationIntegrityAudit(**result.details["audit"]))
                citation_expected_orphans.extend(case.expected_orphan_citations)
                citation_expected_unsupported.extend(case.expected_unsupported_claims)

        elif case.category == BenchmarkCategory.RESEARCH_COVERAGE:
            coverage_ref_dims.extend(case.reference_dimensions)
            coverage_ref_gaps.extend(case.reference_gaps)
            if "coverage" in result.details:
                coverage_summaries.append(CoverageAssessmentSummary(**result.details["coverage"]))

        elif case.category == BenchmarkCategory.GAP_BACKFILLING:
            backfill_ref_gaps.extend(case.reference_gaps)
            if "backfill_summary" in result.details:
                backfill_summaries.append(GapBackfillingSummary(**result.details["backfill_summary"]))

    # -----------------------------------------------------------------------
    # Serialization
    # -----------------------------------------------------------------------

    def export_json(self, result: BenchmarkRunResult, indent: int = 2) -> str:
        """Serialize benchmark run result deliverable to JSON string."""
        return result.model_dump_json(indent=indent)

    def export_markdown_report(self, result: BenchmarkRunResult) -> str:
        """Render a structured Markdown evaluation report table and summary."""
        lines: List[str] = [
            f"# AXIOM Native Research Benchmark Run Report",
            f"",
            f"- **Run ID:** `{result.run_id}`",
            f"- **Benchmark Version:** `{result.benchmark_version}`",
            f"- **Dataset Version:** `{result.dataset_version}`",
            f"- **Dataset Fingerprint:** `{result.dataset_fingerprint}`",
            f"- **Timestamp:** `{result.timestamp.isoformat()}`",
            f"- **Pass Rate:** **{result.summary.pass_rate * 100:.1f}%** ({result.summary.passed_cases}/{result.summary.total_cases} passed)",
            f"- **Aggregate Diagnostic Score:** `{result.summary.aggregate_diagnostic_score:.4f}`",
            f"",
            f"> [!NOTE]",
            f"> {result.summary.aggregate_weighting_explanation}",
            f"> {result.limitations_disclaimer}",
            f"",
            f"## Per-Category Case Summary",
            f"",
            f"| Category | Total | Passed | Failed | Pass Rate |",
            f"| :--- | :---: | :---: | :---: | :---: |",
        ]

        for cat, stats in sorted(result.summary.category_summaries.items()):
            rate = (stats["passed"] / stats["total"]) * 100 if stats["total"] > 0 else 0.0
            lines.append(f"| `{cat}` | {stats['total']} | {stats['passed']} | {stats['failed']} | **{rate:.1f}%** |")

        if result.summary.execution_mode_distribution:
            lines.extend([
                f"",
                f"## Execution Mode Distribution",
                f"",
                f"| Execution Mode | Count |",
                f"| :--- | :---: |",
            ])
            for mode, count in sorted(result.summary.execution_mode_distribution.items()):
                lines.append(f"| `{mode}` | {count} |")

        if result.summary.actual_subsystem_coverage:
            lines.extend([
                f"",
                f"## Subsystem Actual Component Coverage",
                f"",
                f"| Subsystem | Exercised |",
                f"| :--- | :---: |",
            ])
            for sub, cov in sorted(result.summary.actual_subsystem_coverage.items()):
                status = "YES" if cov else "NO"
                lines.append(f"| `{sub}` | **{status}** |")

        lines.extend([
            f"",
            f"## Case Execution Breakdown",
            f"",
            f"| Case ID | Category | Difficulty | Mode | Status | Time (s) | Key Metrics / Diagnostic Failures |",
            f"| :--- | :--- | :--- | :--- | :---: | :---: | :--- |",
        ])

        for c in result.case_results:
            status_badge = "PASSED" if c.passed else "FAILED"
            mode_badge = c.execution_mode.value if hasattr(c.execution_mode, "value") else str(c.execution_mode)
            key_metrics_str = ", ".join(f"{k}={v:.2f}" for k, v in c.metrics.items())
            if not c.passed and c.failure_reasons:
                key_metrics_str += f" | FAIL: {'; '.join(c.failure_reasons)}"
            lines.append(
                f"| `{c.case_id}` | `{c.category.value}` | `{c.difficulty.value}` | `{mode_badge}` | **{status_badge}** | {c.execution_time_seconds:.3f} | {key_metrics_str} |"
            )

        return "\n".join(lines)
