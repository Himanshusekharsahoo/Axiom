"""Unit tests for Phase E9-F Native Research Quality Benchmark Validation & Quality Gate Hardening.

Covers:
- Dataset v2.0.0 structural integrity and validation rules
- Cryptographic SHA-256 fingerprint determinism, order invariance, and bit-level sensitivity
- Dataset diffing (diff_datasets) between versions and mutated case sets
- Metric directionality catalog and directional baseline comparison (HIGHER_IS_BETTER, LOWER_IS_BETTER, NEUTRAL)
- Benchmark quality gate evaluation logic (PASSED, FAILED, INDETERMINATE)
- Execution mode distribution and actual subsystem component coverage
- CLI runner subprocess execution with exit code assertions
- AST static import analysis enforcing zero legacy dependencies
"""

import ast
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import List

import pytest

from app.engine.native.evaluation.comparator import BenchmarkBaselineComparator
from app.engine.native.evaluation.dataset import (
    BenchmarkDatasetRegistry,
    compute_cases_fingerprint,
    compute_dataset_fingerprint,
    diff_datasets,
    validate_dataset,
)
from app.engine.native.evaluation.evaluator import NativeBenchmarkEvaluator
from app.engine.native.evaluation.gate import BenchmarkQualityGate
from app.engine.native.evaluation.metrics import (
    METRIC_DEFINITIONS,
    get_metric_definition,
)
from app.engine.native.evaluation.models import (
    BenchmarkCategory,
    BenchmarkDifficulty,
    BenchmarkExecutionMode,
    BenchmarkRunResult,
    CaseEvaluationResult,
    EvaluationConfig,
    EvaluationSummary,
    MetricDefinition,
    MetricDirection,
    QualityGateConfig,
    QualityGateResult,
    QualityGateStatus,
    ReferenceEvidenceItem,
    SourceProvenanceClassification,
)


# =============================================================================
# 1. Dataset Validation & Integrity
# =============================================================================


def test_dataset_validation_v2_success():
    """Verify registered v2.0.0 dataset passes validation with zero errors."""
    cases = BenchmarkDatasetRegistry.get_dataset("2.0.0")
    assert len(cases) == 60
    val_res = validate_dataset(cases)
    assert val_res.is_valid is True
    assert val_res.total_cases == 60
    assert len(val_res.errors) == 0


def test_dataset_validation_detects_duplicate_case_ids():
    """Verify validation detects and reports duplicate case IDs."""
    cases = list(BenchmarkDatasetRegistry.get_dataset("1.0.0"))
    cases.append(cases[0])
    val_res = validate_dataset(cases)
    assert val_res.is_valid is False
    assert any("Duplicate case_id" in err for err in val_res.errors)


def test_dataset_validation_detects_empty_topic():
    """Verify validation detects missing or whitespace topics."""
    cases = list(BenchmarkDatasetRegistry.get_dataset("1.0.0"))
    mutated = cases[0].model_copy(update={"topic": "   "})
    val_res = validate_dataset([mutated])
    assert val_res.is_valid is False
    assert any("empty or invalid topic" in err for err in val_res.errors)


def test_dataset_validation_detects_missing_category_fixtures():
    """Verify validation enforces required fixtures per category."""
    cases = list(BenchmarkDatasetRegistry.get_dataset("1.0.0"))
    ev_case = [c for c in cases if c.category == BenchmarkCategory.EVIDENCE_QUALITY][0]
    mutated = ev_case.model_copy(update={"input_evidence": []})
    val_res = validate_dataset([mutated])
    assert val_res.is_valid is False
    assert any("must provide input_evidence" in err for err in val_res.errors)


# =============================================================================
# 2. Cryptographic SHA-256 Fingerprinting
# =============================================================================


def test_fingerprint_determinism():
    """Verify fingerprint computation is deterministic across invocations."""
    fp1 = compute_dataset_fingerprint("2.0.0")
    fp2 = compute_dataset_fingerprint("2.0.0")
    assert isinstance(fp1, str)
    assert len(fp1) == 64
    assert fp1 == fp2


def test_fingerprint_order_invariance():
    """Verify fingerprint is invariant to case sequence order due to canonical sorting."""
    cases = list(BenchmarkDatasetRegistry.get_dataset("2.0.0"))
    cases_reversed = list(reversed(cases))
    fp_orig = compute_cases_fingerprint(cases)
    fp_rev = compute_cases_fingerprint(cases_reversed)
    assert fp_orig == fp_rev


def test_fingerprint_bit_level_sensitivity():
    """Verify modifying any character in any case changes the fingerprint."""
    cases = list(BenchmarkDatasetRegistry.get_dataset("2.0.0"))
    fp_orig = compute_cases_fingerprint(cases)

    mutated_case = cases[0].model_copy(update={"description": cases[0].description + " (modified)"})
    mutated_cases = [mutated_case] + cases[1:]
    fp_mutated = compute_cases_fingerprint(mutated_cases)

    assert fp_orig != fp_mutated


# =============================================================================
# 3. Dataset Diffing (diff_datasets)
# =============================================================================


def test_diff_identical_datasets():
    """Verify diffing identical datasets returns 0 added, 0 removed, 0 modified."""
    diff = diff_datasets("2.0.0", "2.0.0")
    assert len(diff.added_case_ids) == 0
    assert len(diff.removed_case_ids) == 0
    assert len(diff.modified_case_ids) == 0
    assert len(diff.unchanged_case_ids) == 60
    assert diff.fingerprint_a == diff.fingerprint_b


def test_diff_v1_and_v2():
    """Verify diffing v1.0.0 and v2.0.0 accurately reports added and removed IDs."""
    diff = diff_datasets("1.0.0", "2.0.0")
    assert diff.version_a == "1.0.0"
    assert diff.version_b == "2.0.0"
    assert len(diff.added_case_ids) == 60
    assert len(diff.removed_case_ids) == 17
    assert diff.fingerprint_a != diff.fingerprint_b


# =============================================================================
# 4. Metric Directionality & Directional Baseline Comparator
# =============================================================================


def test_metric_direction_definitions():
    """Verify metric definitions register proper directionality and bounds."""
    pass_rate = get_metric_definition("summary.pass_rate")
    assert pass_rate.direction == MetricDirection.HIGHER_IS_BETTER
    assert pass_rate.min_value == 0.0
    assert pass_rate.max_value == 1.0
    assert pass_rate.is_regression_critical is True

    false_supp = get_metric_definition("verification.false_support_rate")
    assert false_supp.direction == MetricDirection.LOWER_IS_BETTER
    assert false_supp.is_regression_critical is True


def test_comparator_higher_is_better_metric():
    """Verify HIGHER_IS_BETTER metric detects drop as regression and rise as improvement."""
    comparator = BenchmarkBaselineComparator(default_tolerance=0.01)

    # Regression case
    deltas: dict = {}
    regs: list = []
    imps: list = []
    crits: list = []
    comparator._evaluate_metric_delta(
        metric_key="evidence.provenance_accuracy",
        b_val=0.90,
        c_val=0.80,
        metric_deltas=deltas,
        regressions=regs,
        improvements=imps,
        critical_flags=crits,
        tol=0.01,
    )
    assert len(regs) == 1
    assert len(imps) == 0
    assert len(crits) == 1  # provenance_accuracy is critical
    assert deltas["evidence.provenance_accuracy"] == -0.10

    # Improvement case
    deltas.clear()
    regs.clear()
    imps.clear()
    crits.clear()
    comparator._evaluate_metric_delta(
        metric_key="evidence.provenance_accuracy",
        b_val=0.80,
        c_val=0.90,
        metric_deltas=deltas,
        regressions=regs,
        improvements=imps,
        critical_flags=crits,
        tol=0.01,
    )
    assert len(regs) == 0
    assert len(imps) == 1
    assert len(crits) == 0
    assert deltas["evidence.provenance_accuracy"] == 0.10


def test_comparator_lower_is_better_metric():
    """Verify LOWER_IS_BETTER metric detects increase as regression and decrease as improvement."""
    comparator = BenchmarkBaselineComparator(default_tolerance=0.01)

    # Regression case (false_support_rate is critical)
    deltas: dict = {}
    regs: list = []
    imps: list = []
    crits: list = []
    comparator._evaluate_metric_delta(
        metric_key="verification.false_support_rate",
        b_val=0.05,
        c_val=0.15,
        metric_deltas=deltas,
        regressions=regs,
        improvements=imps,
        critical_flags=crits,
        tol=0.01,
    )
    assert len(regs) == 1
    assert len(imps) == 0
    assert len(crits) == 1  # critical regression flagged
    assert deltas["verification.false_support_rate"] == 0.10

    # Improvement case
    deltas.clear()
    regs.clear()
    imps.clear()
    crits.clear()
    comparator._evaluate_metric_delta(
        metric_key="verification.false_support_rate",
        b_val=0.15,
        c_val=0.05,
        metric_deltas=deltas,
        regressions=regs,
        improvements=imps,
        critical_flags=crits,
        tol=0.01,
    )
    assert len(regs) == 0
    assert len(imps) == 1
    assert len(crits) == 0
    assert deltas["verification.false_support_rate"] == -0.10


def test_comparator_neutral_metric():
    """Verify NEUTRAL metric changes are tracked without being flagged as regressions."""
    comparator = BenchmarkBaselineComparator(default_tolerance=0.01)

    # Register temporary neutral metric
    METRIC_DEFINITIONS["test.neutral_metric"] = MetricDefinition(
        metric_id="test.neutral_metric",
        direction=MetricDirection.NEUTRAL,
        description="Test neutral metric",
    )

    deltas: dict = {}
    regs: list = []
    imps: list = []
    crits: list = []
    comparator._evaluate_metric_delta(
        metric_key="test.neutral_metric",
        b_val=17.0,
        c_val=60.0,
        metric_deltas=deltas,
        regressions=regs,
        improvements=imps,
        critical_flags=crits,
        tol=0.01,
    )
    assert len(regs) == 0
    assert len(imps) == 0
    assert deltas["test.neutral_metric"] == 43.0


# =============================================================================
# 5. Quality Gate Evaluation (BenchmarkQualityGate)
# =============================================================================


def test_quality_gate_passed():
    """Verify quality gate returns PASSED when all criteria are satisfied."""
    evaluator = NativeBenchmarkEvaluator()
    run_res = evaluator.evaluate_suite(EvaluationConfig(dataset_version="2.0.0", offline_only=True))

    gate = BenchmarkQualityGate(
        config=QualityGateConfig(
            min_pass_rate=1.0,
            max_metric_regressions=0,
            allow_critical_regressions=False,
            min_cases=60,
        )
    )

    gate_result = gate.evaluate(current_run=run_res)
    assert gate_result.status == QualityGateStatus.PASSED
    assert gate_result.passed is True
    assert len(gate_result.reasons) > 0


def test_quality_gate_failed_on_pass_rate():
    """Verify quality gate returns FAILED when pass rate falls below threshold."""
    evaluator = NativeBenchmarkEvaluator()
    run_res = evaluator.evaluate_suite(EvaluationConfig(dataset_version="2.0.0", offline_only=True))

    failing_summary = run_res.summary.model_copy(update={"pass_rate": 0.85, "failed_cases": 9, "passed_cases": 51})
    failing_run = run_res.model_copy(update={"summary": failing_summary})

    gate = BenchmarkQualityGate(
        config=QualityGateConfig(min_pass_rate=1.0)
    )

    gate_result = gate.evaluate(current_run=failing_run)
    assert gate_result.status == QualityGateStatus.FAILED
    assert gate_result.passed is False
    assert any("Pass rate" in r or "pass rate" in r for r in gate_result.reasons)


def test_quality_gate_failed_on_strict_fingerprint_mismatch():
    """Verify quality gate rejects run when strict fingerprint does not match."""
    evaluator = NativeBenchmarkEvaluator()
    run_res = evaluator.evaluate_suite(EvaluationConfig(dataset_version="2.0.0", offline_only=True))

    gate = BenchmarkQualityGate(
        config=QualityGateConfig(
            strict_dataset_fingerprint="0000000000000000000000000000000000000000000000000000000000000000"
        )
    )

    gate_result = gate.evaluate(current_run=run_res)
    assert gate_result.status == QualityGateStatus.FAILED
    assert gate_result.passed is False
    assert any("Dataset fingerprint mismatch" in r for r in gate_result.reasons)


def test_quality_gate_indeterminate_on_empty_run():
    """Verify quality gate returns INDETERMINATE for an empty benchmark run."""
    empty_summary = EvaluationSummary(
        total_cases=0,
        passed_cases=0,
        failed_cases=0,
        skipped_cases=0,
        pass_rate=0.0,
        average_case_duration_seconds=0.0,
        category_pass_rates={},
        difficulty_pass_rates={},
    )
    empty_run = BenchmarkRunResult(
        run_id="empty_run",
        dataset_version="2.0.0",
        dataset_fingerprint="abc",
        summary=empty_summary,
        case_results=[],
    )

    gate = BenchmarkQualityGate(config=QualityGateConfig(min_cases=1))
    gate_result = gate.evaluate(current_run=empty_run)
    assert gate_result.status == QualityGateStatus.INDETERMINATE
    assert gate_result.passed is False


# =============================================================================
# 6. Execution Mode Distribution & Subsystem Coverage
# =============================================================================


def test_execution_mode_distribution_reporting():
    """Verify evaluation summary contains execution mode distribution."""
    evaluator = NativeBenchmarkEvaluator()
    run_res = evaluator.evaluate_suite(EvaluationConfig(dataset_version="2.0.0", offline_only=True))

    dist = run_res.summary.execution_mode_distribution
    assert "actual_component" in dist
    assert "mocked_dependency" in dist
    assert dist["actual_component"] > 40


def test_actual_subsystem_coverage_reporting():
    """Verify evaluation summary validates actual component coverage across all subsystems."""
    evaluator = NativeBenchmarkEvaluator()
    run_res = evaluator.evaluate_suite(EvaluationConfig(dataset_version="2.0.0", offline_only=True))

    sub_cov = run_res.summary.actual_subsystem_coverage
    assert sub_cov.get("evidence_quality") is True
    assert sub_cov.get("citation_integrity") is True
    assert sub_cov.get("claim_verification") is True
    assert sub_cov.get("research_coverage") is True
    assert sub_cov.get("gap_backfilling") is True


# =============================================================================
# 7. CLI Runner Subprocess Execution
# =============================================================================


def test_cli_gate_runner_exit_code_zero():
    """Verify CLI gate runner scripts/run_benchmark_gate.py runs cleanly with exit code 0."""
    script_path = Path("scripts/run_benchmark_gate.py")
    assert script_path.exists(), "CLI runner script missing."

    cmd = [
        sys.executable,
        str(script_path),
        "--dataset-version",
        "2.0.0",
        "--quiet",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, f"CLI runner failed with output:\n{proc.stderr}\n{proc.stdout}"
    assert "Gate Status: PASSED" in proc.stdout


# =============================================================================
# 8. AST Static Analysis for Forbidden Imports
# =============================================================================


def test_zero_forbidden_legacy_imports_in_evaluation():
    """Verify AST static analysis asserts zero legacy or third-party search dependencies."""
    eval_dir = Path("app/engine/native/evaluation")
    scripts_file = Path("scripts/run_benchmark_gate.py")
    files_to_check = list(eval_dir.glob("*.py")) + [scripts_file]

    forbidden_packages = {
        "knowledge_storm",
        "dspy",
        "litellm",
        "wikipedia",
        "trafilatura",
    }

    violations: List[str] = []

    for file_path in files_to_check:
        with open(file_path, "r", encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename=str(file_path))

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_name = alias.name.split(".")[0]
                    if root_name in forbidden_packages:
                        violations.append(f"{file_path}: 'import {alias.name}'")
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    root_name = node.module.split(".")[0]
                    if root_name in forbidden_packages:
                        violations.append(f"{file_path}: 'from {node.module} import ...'")

    assert not violations, f"Forbidden legacy imports detected in evaluation suite: {violations}"
