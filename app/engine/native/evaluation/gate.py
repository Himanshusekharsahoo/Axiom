"""AXIOM Native — Phase E9-F: Benchmark Quality Gate.

Evaluates benchmark execution outcomes against defined quality gate criteria:
1. Minimum overall benchmark pass rate (default 100%).
2. Maximum allowable metric regressions (default 0).
3. Zero critical metric regressions (or configurable tolerance).
4. Required execution mode representation (e.g. ACTUAL_COMPONENT must be executed).
5. Dataset fingerprint verification (optional strict integrity check).
6. Outputs definitive QualityGateResult with status PASSED, FAILED, or INDETERMINATE.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from app.engine.native.evaluation.comparator import BenchmarkBaselineComparator
from app.engine.native.evaluation.models import (
    BenchmarkExecutionMode,
    BenchmarkRunResult,
    QualityGateConfig,
    QualityGateResult,
    QualityGateStatus,
)


class BenchmarkQualityGate:
    """Rigorous evaluation quality gate evaluating benchmark run validity and regressions."""

    def __init__(self, config: Optional[QualityGateConfig] = None) -> None:
        """Initialize quality gate with criteria configuration."""
        self.config = config or QualityGateConfig()
        self.comparator = BenchmarkBaselineComparator()

    def evaluate(
        self,
        current_run: BenchmarkRunResult,
        baseline_run: Optional[BenchmarkRunResult] = None,
    ) -> QualityGateResult:
        """Evaluate current benchmark run against gate criteria and optional baseline."""
        reasons: List[str] = []
        is_indeterminate = False
        is_failed = False

        # 1. Basic dataset sanity
        if current_run.summary.total_cases < self.config.min_cases:
            reasons.append(
                f"Evaluated cases count {current_run.summary.total_cases} is below required minimum {self.config.min_cases}."
            )
            is_indeterminate = True

        # Strict fingerprint check
        if self.config.strict_dataset_fingerprint:
            if current_run.dataset_fingerprint != self.config.strict_dataset_fingerprint:
                reasons.append(
                    f"Dataset fingerprint mismatch: expected '{self.config.strict_dataset_fingerprint}', "
                    f"got '{current_run.dataset_fingerprint}'."
                )
                is_failed = True

        # 2. Required execution modes
        observed_modes = current_run.summary.execution_mode_distribution
        for req_mode in self.config.required_execution_modes:
            mode_key = req_mode.value if hasattr(req_mode, "value") else str(req_mode)
            if observed_modes.get(mode_key, 0) == 0:
                reasons.append(f"Required execution mode '{mode_key}' was not executed in benchmark run.")
                is_failed = True

        # 3. Pass rate check
        pass_rate = current_run.summary.pass_rate
        if pass_rate < self.config.min_pass_rate:
            reasons.append(
                f"Benchmark pass rate {pass_rate * 100:.2f}% is below required threshold "
                f"{self.config.min_pass_rate * 100:.2f}% ({current_run.summary.passed_cases}/{current_run.summary.total_cases} passed)."
            )
            is_failed = True
        else:
            reasons.append(f"Pass rate check satisfied: {pass_rate * 100:.2f}% >= {self.config.min_pass_rate * 100:.2f}%.")

        # 4. Baseline regression check (if baseline provided)
        critical_regs: List[str] = []
        non_critical_regs: List[str] = []
        newly_failing: List[str] = []

        if baseline_run is not None:
            comparison = self.comparator.compare(
                baseline=baseline_run,
                current=current_run,
                custom_tolerances=self.config.custom_metric_tolerances,
            )
            newly_failing = comparison.newly_failing_cases

            for reg in comparison.regressions:
                if (
                    "status_accuracy" in reg
                    or "provenance_accuracy" in reg
                    or "resolution_rate" in reg
                    or "false_support" in reg
                    or "budget_compliance" in reg
                    or "regressed (previously passed" in reg
                ):
                    critical_regs.append(reg)
                else:
                    non_critical_regs.append(reg)

            if len(critical_regs) > 0 and not self.config.allow_critical_regressions:
                reasons.append(f"Detected {len(critical_regs)} critical regression(s): {critical_regs[:3]}.")
                is_failed = True

            if len(non_critical_regs) > self.config.max_metric_regressions:
                reasons.append(
                    f"Detected {len(non_critical_regs)} non-critical regression(s), exceeding limit of {self.config.max_metric_regressions}."
                )
                is_failed = True
        else:
            reasons.append("No baseline run provided; regression comparison omitted.")

        # Determine status
        if is_indeterminate:
            status = QualityGateStatus.INDETERMINATE
            passed = False
        elif is_failed:
            status = QualityGateStatus.FAILED
            passed = False
        else:
            status = QualityGateStatus.PASSED
            passed = True

        return QualityGateResult(
            status=status,
            passed=passed,
            timestamp=datetime.now(timezone.utc),
            reasons=reasons,
            pass_rate=round(pass_rate, 4),
            critical_regressions=critical_regs,
            non_critical_regressions=non_critical_regs,
            newly_failing_cases=newly_failing,
            dataset_fingerprint=current_run.dataset_fingerprint,
            execution_mode_distribution=current_run.summary.execution_mode_distribution,
            actual_subsystem_coverage=current_run.summary.actual_subsystem_coverage,
            details={
                "min_pass_rate_target": self.config.min_pass_rate,
                "total_cases": current_run.summary.total_cases,
                "passed_cases": current_run.summary.passed_cases,
                "failed_cases": current_run.summary.failed_cases,
            },
        )
