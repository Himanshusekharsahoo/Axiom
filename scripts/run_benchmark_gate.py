#!/usr/bin/env python3
"""AXIOM Native — Phase E9-F: Standalone Benchmark Quality Gate CLI Runner.

Executes offline evaluation of the AXIOM Native Research Quality Benchmark,
evaluates outcomes against quality gate criteria, and enforces CI regression checks.

Exit Codes:
- 0: Quality Gate PASSED (all criteria satisfied, zero critical regressions)
- 1: Quality Gate FAILED or INDETERMINATE (threshold violation, regression, or error)
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys

# Ensure repository root is in python path
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.engine.native.evaluation.evaluator import NativeBenchmarkEvaluator
from app.engine.native.evaluation.gate import BenchmarkQualityGate
from app.engine.native.evaluation.models import (
    BenchmarkExecutionMode,
    BenchmarkRunResult,
    EvaluationConfig,
    QualityGateConfig,
    QualityGateStatus,
)


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments for benchmark gate execution."""
    parser = argparse.ArgumentParser(
        description="Run AXIOM Native Benchmark Suite and Evaluate Quality Gate.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--dataset-version",
        type=str,
        default="2.0.0",
        help="Target benchmark dataset version (e.g. '1.0.0', '2.0.0').",
    )
    parser.add_argument(
        "--baseline-path",
        type=str,
        default=None,
        help="Path to baseline BenchmarkRunResult JSON file for regression detection.",
    )
    parser.add_argument(
        "--output-json",
        type=str,
        default=None,
        help="Output file path to save serialized BenchmarkRunResult JSON.",
    )
    parser.add_argument(
        "--output-md",
        type=str,
        default=None,
        help="Output file path to save rendered Markdown evaluation report.",
    )
    parser.add_argument(
        "--gate-pass-rate",
        type=float,
        default=1.0,
        help="Minimum overall pass rate required by quality gate [0.0, 1.0].",
    )
    parser.add_argument(
        "--max-regressions",
        type=int,
        default=0,
        help="Maximum allowed non-critical metric regressions.",
    )
    parser.add_argument(
        "--allow-critical-regressions",
        action="store_true",
        default=False,
        help="Permit critical metric regressions without failing quality gate.",
    )
    parser.add_argument(
        "--strict-fingerprint",
        type=str,
        default=None,
        help="Expected SHA-256 dataset fingerprint (fails if dataset modified).",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        default=False,
        help="Suppress detailed per-case console breakdown.",
    )
    return parser.parse_args()


def main() -> int:
    """Execute benchmark run, quality gate evaluation, and output serialization."""
    args = parse_args()

    print("=" * 80)
    print("AXIOM Native — Research Quality Benchmark & Quality Gate Runner")
    print("=" * 80)
    print(f"Target Dataset Version: {args.dataset_version}")
    print(f"Required Gate Pass Rate: {args.gate_pass_rate * 100:.1f}%")
    print(f"Max Allowed Regressions: {args.max_regressions}")
    if args.baseline_path:
        print(f"Baseline Path: {args.baseline_path}")

    # 1. Execute Benchmark Suite
    evaluator = NativeBenchmarkEvaluator()
    config = EvaluationConfig(
        dataset_version=args.dataset_version,
        offline_only=True,
    )

    t_start = datetime.now(timezone.utc)
    print("\nRunning offline benchmark suite...")
    current_run = evaluator.evaluate_suite(config=config)
    t_end = datetime.now(timezone.utc)
    elapsed = (t_end - t_start).total_seconds()

    print(f"Execution completed in {elapsed:.2f} seconds.")
    print(f"Run ID: {current_run.run_id}")
    print(f"Dataset Fingerprint: {current_run.dataset_fingerprint}")
    print(f"Total Cases: {current_run.summary.total_cases}")
    print(f"Passed Cases: {current_run.summary.passed_cases}")
    print(f"Failed Cases: {current_run.summary.failed_cases}")
    print(f"Pass Rate: {current_run.summary.pass_rate * 100:.2f}%")
    print(f"Diagnostic Aggregate Score: {current_run.summary.aggregate_diagnostic_score:.4f}")

    # 2. Load Optional Baseline
    baseline_run = None
    if args.baseline_path:
        b_path = Path(args.baseline_path)
        if not b_path.exists():
            print(f"\n[ERROR] Baseline file not found: {b_path}")
            return 1
        try:
            with open(b_path, "r", encoding="utf-8") as f:
                b_data = json.load(f)
            baseline_run = BenchmarkRunResult.model_validate(b_data)
            print(f"Loaded baseline run '{baseline_run.run_id}' ({baseline_run.summary.total_cases} cases).")
        except Exception as exc:
            print(f"\n[ERROR] Failed to load baseline run: {exc}")
            return 1

    # 3. Evaluate Quality Gate
    gate_config = QualityGateConfig(
        min_pass_rate=args.gate_pass_rate,
        max_metric_regressions=args.max_regressions,
        allow_critical_regressions=args.allow_critical_regressions,
        strict_dataset_fingerprint=args.strict_fingerprint,
        min_cases=1,
    )
    gate = BenchmarkQualityGate(config=gate_config)
    gate_result = gate.evaluate(current_run=current_run, baseline_run=baseline_run)

    print("\n" + "=" * 80)
    print("QUALITY GATE EVALUATION RESULT")
    print("=" * 80)
    print(f"Gate Status: {gate_result.status.value.upper()}")
    print(f"Verdict: {'PASSED' if gate_result.passed else 'FAILED'}")
    print("\nReasons / Diagnostic Notes:")
    for r in gate_result.reasons:
        print(f"  - {r}")

    if gate_result.critical_regressions:
        print("\nCritical Regressions Detected:")
        for cr in gate_result.critical_regressions:
            print(f"  [CRITICAL] {cr}")

    if gate_result.non_critical_regressions:
        print("\nNon-Critical Regressions Detected:")
        for ncr in gate_result.non_critical_regressions:
            print(f"  [WARN] {ncr}")

    if gate_result.newly_failing_cases:
        print("\nNewly Failing Cases:")
        for nfc in gate_result.newly_failing_cases:
            print(f"  [FAIL] {nfc}")

    # 4. Save Outputs if requested
    if args.output_json:
        out_p = Path(args.output_json)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(evaluator.export_json(current_run), encoding="utf-8")
        print(f"\nSaved JSON run deliverable to: {out_p}")

    if args.output_md:
        out_md = Path(args.output_md)
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text(evaluator.export_markdown_report(current_run), encoding="utf-8")
        print(f"Saved Markdown report to: {out_md}")

    print("=" * 80)
    if gate_result.passed:
        print("ALL QUALITY GATE CHECKS PASSED. EXIT CODE 0.")
        return 0
    else:
        print(f"QUALITY GATE VIOLATIONS ENCOUNTERED. STATUS: {gate_result.status.value.upper()}. EXIT CODE 1.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
