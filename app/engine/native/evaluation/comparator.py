"""AXIOM Native — Phase E9-F: Hardened Benchmark Baseline Comparator & Regression Detection.

Compares benchmark execution runs against established baselines, detecting:
1. Significant metric regressions (degradation > tolerance) respecting metric directionality:
   - For HIGHER_IS_BETTER: current - baseline < -tolerance
   - For LOWER_IS_BETTER: current - baseline > +tolerance
   - For NEUTRAL: deltas tracked without regression/improvement flags
2. Significant metric improvements (gain > tolerance) respecting directionality.
3. Per-case regressions (cases passing in baseline but failing in current run).
4. Newly passing cases (previously failing cases resolved in current run).
5. Critical regression flags based on MetricDefinition.is_regression_critical and case regressions.
6. NaN, inf, and None safety checks.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Set

from app.engine.native.evaluation.metrics import get_metric_definition
from app.engine.native.evaluation.models import (
    BaselineComparisonResult,
    BenchmarkRunResult,
    CaseEvaluationResult,
    MetricDirection,
)


class BenchmarkBaselineComparator:
    """Deterministic, directional comparator for detecting benchmark regressions and improvements."""

    def __init__(self, default_tolerance: float = 0.01) -> None:
        """Initialize comparator with regression tolerance threshold (default 1%)."""
        self.default_tolerance = default_tolerance

    def compare(
        self,
        baseline: BenchmarkRunResult,
        current: BenchmarkRunResult,
        tolerance: Optional[float] = None,
        custom_tolerances: Optional[Dict[str, float]] = None,
    ) -> BaselineComparisonResult:
        """Compare current benchmark run against baseline and return structured comparison."""
        tol = tolerance if tolerance is not None else self.default_tolerance

        metric_deltas: Dict[str, float] = {}
        regressions: List[str] = []
        improvements: List[str] = []
        critical_flags: List[str] = []

        # 1. Compare summary metrics
        self._evaluate_metric_delta(
            "summary.pass_rate",
            baseline.summary.pass_rate,
            current.summary.pass_rate,
            metric_deltas,
            regressions,
            improvements,
            critical_flags,
            tol,
            custom_tolerances,
        )
        self._evaluate_metric_delta(
            "summary.aggregate_diagnostic_score",
            baseline.summary.aggregate_diagnostic_score,
            current.summary.aggregate_diagnostic_score,
            metric_deltas,
            regressions,
            improvements,
            critical_flags,
            tol,
            custom_tolerances,
        )

        # 2. Compare domain metrics if present in both runs
        self._compare_evidence_metrics(baseline, current, metric_deltas, regressions, improvements, critical_flags, tol, custom_tolerances)
        self._compare_citation_metrics(baseline, current, metric_deltas, regressions, improvements, critical_flags, tol, custom_tolerances)
        self._compare_verification_metrics(baseline, current, metric_deltas, regressions, improvements, critical_flags, tol, custom_tolerances)
        self._compare_coverage_metrics(baseline, current, metric_deltas, regressions, improvements, critical_flags, tol, custom_tolerances)
        self._compare_backfilling_metrics(baseline, current, metric_deltas, regressions, improvements, critical_flags, tol, custom_tolerances)

        # 3. Compare individual case pass/fail statuses
        baseline_cases: Dict[str, CaseEvaluationResult] = {
            c.case_id: c for c in baseline.case_results
        }
        current_cases: Dict[str, CaseEvaluationResult] = {
            c.case_id: c for c in current.case_results
        }

        newly_passing: List[str] = []
        newly_failing: List[str] = []

        for cid, cur_c in sorted(current_cases.items()):
            if cid in baseline_cases:
                base_c = baseline_cases[cid]
                if base_c.passed and not cur_c.passed:
                    newly_failing.append(cid)
                    msg = f"case '{cid}' regressed (previously passed, now failed)"
                    regressions.append(msg)
                    critical_flags.append(msg)
                elif not base_c.passed and cur_c.passed:
                    newly_passing.append(cid)
                    improvements.append(f"case '{cid}' improved (previously failed, now passed)")

        has_critical = len(critical_flags) > 0

        summary_text = self._build_summary_text(
            baseline, current, regressions, improvements, newly_passing, newly_failing, has_critical, critical_flags
        )

        return BaselineComparisonResult(
            baseline_run_id=baseline.run_id,
            current_run_id=current.run_id,
            baseline_dataset_version=baseline.dataset_version,
            current_dataset_version=current.dataset_version,
            tolerance=tol,
            metric_deltas=metric_deltas,
            regressions=regressions,
            improvements=improvements,
            newly_passing_cases=newly_passing,
            newly_failing_cases=newly_failing,
            has_critical_regression=has_critical,
            summary=summary_text,
        )

    # -----------------------------------------------------------------------
    # Generic Directional Evaluator
    # -----------------------------------------------------------------------

    def _evaluate_metric_delta(
        self,
        metric_key: str,
        b_val: Optional[float],
        c_val: Optional[float],
        metric_deltas: Dict[str, float],
        regressions: List[str],
        improvements: List[str],
        critical_flags: List[str],
        tol: float,
        custom_tolerances: Optional[Dict[str, float]] = None,
    ) -> None:
        """Evaluate delta with explicit metric directionality and tolerance."""
        if b_val is None or c_val is None:
            return
        if math.isnan(b_val) or math.isnan(c_val) or math.isinf(b_val) or math.isinf(c_val):
            return

        m_def = get_metric_definition(metric_key)
        if not m_def.is_comparable:
            return

        effective_tol = tol
        if custom_tolerances and metric_key in custom_tolerances:
            effective_tol = custom_tolerances[metric_key]

        delta = round(c_val - b_val, 4)
        metric_deltas[metric_key] = delta

        if m_def.direction == MetricDirection.HIGHER_IS_BETTER:
            if delta < -effective_tol:
                msg = f"{metric_key} degraded by {abs(delta):.4f} (current={c_val:.4f}, baseline={b_val:.4f})"
                regressions.append(msg)
                if m_def.is_regression_critical:
                    critical_flags.append(msg)
            elif delta > effective_tol:
                improvements.append(f"{metric_key} improved by +{delta:.4f} (current={c_val:.4f}, baseline={b_val:.4f})")

        elif m_def.direction == MetricDirection.LOWER_IS_BETTER:
            if delta > effective_tol:
                msg = f"{metric_key} regressed by +{delta:.4f} (current={c_val:.4f}, baseline={b_val:.4f}, lower is better)"
                regressions.append(msg)
                if m_def.is_regression_critical:
                    critical_flags.append(msg)
            elif delta < -effective_tol:
                improvements.append(f"{metric_key} improved by {abs(delta):.4f} (current={c_val:.4f}, baseline={b_val:.4f}, lower is better)")

        elif m_def.direction == MetricDirection.NEUTRAL:
            pass

    # -----------------------------------------------------------------------
    # Helper Comparisons
    # -----------------------------------------------------------------------

    def _compare_evidence_metrics(
        self,
        base: BenchmarkRunResult,
        cur: BenchmarkRunResult,
        deltas: Dict[str, float],
        regs: List[str],
        imps: List[str],
        crit: List[str],
        tol: float,
        custom_tol: Optional[Dict[str, float]],
    ) -> None:
        if base.evidence_metrics and cur.evidence_metrics:
            for field in base.evidence_metrics.model_fields.keys():
                b_val = getattr(base.evidence_metrics, field, None)
                c_val = getattr(cur.evidence_metrics, field, None)
                if isinstance(b_val, (int, float)) and isinstance(c_val, (int, float)):
                    self._evaluate_metric_delta(f"evidence.{field}", float(b_val), float(c_val), deltas, regs, imps, crit, tol, custom_tol)

    def _compare_citation_metrics(
        self,
        base: BenchmarkRunResult,
        cur: BenchmarkRunResult,
        deltas: Dict[str, float],
        regs: List[str],
        imps: List[str],
        crit: List[str],
        tol: float,
        custom_tol: Optional[Dict[str, float]],
    ) -> None:
        if base.citation_metrics and cur.citation_metrics:
            for field in base.citation_metrics.model_fields.keys():
                b_val = getattr(base.citation_metrics, field, None)
                c_val = getattr(cur.citation_metrics, field, None)
                if isinstance(b_val, (int, float)) and isinstance(c_val, (int, float)):
                    self._evaluate_metric_delta(f"citation.{field}", float(b_val), float(c_val), deltas, regs, imps, crit, tol, custom_tol)

    def _compare_verification_metrics(
        self,
        base: BenchmarkRunResult,
        cur: BenchmarkRunResult,
        deltas: Dict[str, float],
        regs: List[str],
        imps: List[str],
        crit: List[str],
        tol: float,
        custom_tol: Optional[Dict[str, float]],
    ) -> None:
        if base.verification_metrics and cur.verification_metrics:
            for field in base.verification_metrics.model_fields.keys():
                b_val = getattr(base.verification_metrics, field, None)
                c_val = getattr(cur.verification_metrics, field, None)
                if isinstance(b_val, (int, float)) and isinstance(c_val, (int, float)):
                    self._evaluate_metric_delta(f"verification.{field}", float(b_val), float(c_val), deltas, regs, imps, crit, tol, custom_tol)

    def _compare_coverage_metrics(
        self,
        base: BenchmarkRunResult,
        cur: BenchmarkRunResult,
        deltas: Dict[str, float],
        regs: List[str],
        imps: List[str],
        crit: List[str],
        tol: float,
        custom_tol: Optional[Dict[str, float]],
    ) -> None:
        if base.coverage_metrics and cur.coverage_metrics:
            for field in base.coverage_metrics.model_fields.keys():
                b_val = getattr(base.coverage_metrics, field, None)
                c_val = getattr(cur.coverage_metrics, field, None)
                if isinstance(b_val, (int, float)) and isinstance(c_val, (int, float)):
                    self._evaluate_metric_delta(f"coverage.{field}", float(b_val), float(c_val), deltas, regs, imps, crit, tol, custom_tol)

    def _compare_backfilling_metrics(
        self,
        base: BenchmarkRunResult,
        cur: BenchmarkRunResult,
        deltas: Dict[str, float],
        regs: List[str],
        imps: List[str],
        crit: List[str],
        tol: float,
        custom_tol: Optional[Dict[str, float]],
    ) -> None:
        if base.backfilling_metrics and cur.backfilling_metrics:
            for field in base.backfilling_metrics.model_fields.keys():
                b_val = getattr(base.backfilling_metrics, field, None)
                c_val = getattr(cur.backfilling_metrics, field, None)
                if isinstance(b_val, (int, float)) and isinstance(c_val, (int, float)):
                    self._evaluate_metric_delta(f"backfilling.{field}", float(b_val), float(c_val), deltas, regs, imps, crit, tol, custom_tol)

    def _build_summary_text(
        self,
        base: BenchmarkRunResult,
        cur: BenchmarkRunResult,
        regressions: List[str],
        improvements: List[str],
        newly_passing: List[str],
        newly_failing: List[str],
        has_critical: bool,
        critical_flags: List[str],
    ) -> str:
        status = "CRITICAL REGRESSION DETECTED" if has_critical else ("REGRESSIONS DETECTED" if regressions else "STABLE OR IMPROVED")
        lines = [
            f"### Baseline Comparison Summary: {status}",
            f"- **Baseline Run ID:** `{base.run_id}` (Pass Rate: {base.summary.pass_rate * 100:.1f}%)",
            f"- **Current Run ID:** `{cur.run_id}` (Pass Rate: {cur.summary.pass_rate * 100:.1f}%)",
            f"- **Regressions Count:** {len(regressions)}",
            f"- **Improvements Count:** {len(improvements)}",
            f"- **Critical Regressions Count:** {len(critical_flags)}",
            f"- **Newly Failing Cases:** {len(newly_failing)} ({', '.join(newly_failing) if newly_failing else 'none'})",
            f"- **Newly Passing Cases:** {len(newly_passing)} ({', '.join(newly_passing) if newly_passing else 'none'})",
        ]
        if critical_flags:
            lines.append(f"- **Critical Items:** {'; '.join(critical_flags)}")
        return "\n".join(lines)
