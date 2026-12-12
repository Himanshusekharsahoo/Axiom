"""AXIOM Native — Phase E9-F: Native Research Quality Benchmark & Hardened Quality Gate.

Provides:
1. Versioned benchmark cases and isolated ground truth definitions (v1.0.0 and v2.0.0).
2. Deterministic mathematical evaluation metrics and directional metric definitions.
3. Offline, reproducible benchmark evaluator across evidence, citations, claims, coverage, and backfilling.
4. Directional baseline comparison, regression detection, and versioned diff analysis.
5. Strict BenchmarkQualityGate enforcing threshold pass rates, zero critical regressions, and CI integration.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any, Dict, List, Tuple

if TYPE_CHECKING:
    from app.engine.native.evaluation.catalog_v2 import BENCHMARK_CASES_V2
    from app.engine.native.evaluation.comparator import BenchmarkBaselineComparator
    from app.engine.native.evaluation.dataset import (
        BENCHMARK_CASES_V1,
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
        build_confusion_matrix,
        calculate_aggregate_diagnostic_score,
        calculate_backfilling_metrics,
        calculate_citation_integrity_metrics,
        calculate_claim_verification_metrics,
        calculate_evidence_quality_metrics,
        calculate_precision_recall_f1,
        calculate_research_coverage_metrics,
        get_metric_definition,
    )
    from app.engine.native.evaluation.models import (
        BackfillingMetrics,
        BaselineComparisonResult,
        BenchmarkCase,
        BenchmarkCategory,
        BenchmarkDifficulty,
        BenchmarkExecutionMode,
        BenchmarkRunResult,
        CaseEvaluationResult,
        CitationIntegrityMetrics,
        ClaimVerificationMetrics,
        ConfusionMatrixRecord,
        DatasetDiffResult,
        DatasetValidationResult,
        EvaluationConfig,
        EvaluationSummary,
        EvidenceQualityMetrics,
        MetricDefinition,
        MetricDirection,
        QualityGateConfig,
        QualityGateResult,
        QualityGateStatus,
        ReferenceClaimItem,
        ReferenceDimensionItem,
        ReferenceEvidenceItem,
        ReferenceGapItem,
        ResearchCoverageMetrics,
    )

_LAZY_EXPORTS: Dict[str, Tuple[str, str]] = {
    "NativeBenchmarkEvaluator": ("app.engine.native.evaluation.evaluator", "NativeBenchmarkEvaluator"),
    "BenchmarkBaselineComparator": ("app.engine.native.evaluation.comparator", "BenchmarkBaselineComparator"),
    "BenchmarkQualityGate": ("app.engine.native.evaluation.gate", "BenchmarkQualityGate"),
    "BenchmarkDatasetRegistry": ("app.engine.native.evaluation.dataset", "BenchmarkDatasetRegistry"),
    "BENCHMARK_CASES_V1": ("app.engine.native.evaluation.dataset", "BENCHMARK_CASES_V1"),
    "BENCHMARK_CASES_V2": ("app.engine.native.evaluation.catalog_v2", "BENCHMARK_CASES_V2"),
    "compute_cases_fingerprint": ("app.engine.native.evaluation.dataset", "compute_cases_fingerprint"),
    "compute_dataset_fingerprint": ("app.engine.native.evaluation.dataset", "compute_dataset_fingerprint"),
    "validate_dataset": ("app.engine.native.evaluation.dataset", "validate_dataset"),
    "diff_datasets": ("app.engine.native.evaluation.dataset", "diff_datasets"),
    "BenchmarkCase": ("app.engine.native.evaluation.models", "BenchmarkCase"),
    "BenchmarkCategory": ("app.engine.native.evaluation.models", "BenchmarkCategory"),
    "BenchmarkDifficulty": ("app.engine.native.evaluation.models", "BenchmarkDifficulty"),
    "BenchmarkExecutionMode": ("app.engine.native.evaluation.models", "BenchmarkExecutionMode"),
    "MetricDirection": ("app.engine.native.evaluation.models", "MetricDirection"),
    "QualityGateStatus": ("app.engine.native.evaluation.models", "QualityGateStatus"),
    "MetricDefinition": ("app.engine.native.evaluation.models", "MetricDefinition"),
    "ReferenceEvidenceItem": ("app.engine.native.evaluation.models", "ReferenceEvidenceItem"),
    "ReferenceClaimItem": ("app.engine.native.evaluation.models", "ReferenceClaimItem"),
    "ReferenceDimensionItem": ("app.engine.native.evaluation.models", "ReferenceDimensionItem"),
    "ReferenceGapItem": ("app.engine.native.evaluation.models", "ReferenceGapItem"),
    "CaseEvaluationResult": ("app.engine.native.evaluation.models", "CaseEvaluationResult"),
    "EvaluationSummary": ("app.engine.native.evaluation.models", "EvaluationSummary"),
    "EvaluationConfig": ("app.engine.native.evaluation.models", "EvaluationConfig"),
    "BenchmarkRunResult": ("app.engine.native.evaluation.models", "BenchmarkRunResult"),
    "BaselineComparisonResult": ("app.engine.native.evaluation.models", "BaselineComparisonResult"),
    "QualityGateConfig": ("app.engine.native.evaluation.models", "QualityGateConfig"),
    "QualityGateResult": ("app.engine.native.evaluation.models", "QualityGateResult"),
    "DatasetValidationResult": ("app.engine.native.evaluation.models", "DatasetValidationResult"),
    "DatasetDiffResult": ("app.engine.native.evaluation.models", "DatasetDiffResult"),
    "EvidenceQualityMetrics": ("app.engine.native.evaluation.models", "EvidenceQualityMetrics"),
    "CitationIntegrityMetrics": ("app.engine.native.evaluation.models", "CitationIntegrityMetrics"),
    "ClaimVerificationMetrics": ("app.engine.native.evaluation.models", "ClaimVerificationMetrics"),
    "ResearchCoverageMetrics": ("app.engine.native.evaluation.models", "ResearchCoverageMetrics"),
    "BackfillingMetrics": ("app.engine.native.evaluation.models", "BackfillingMetrics"),
    "ConfusionMatrixRecord": ("app.engine.native.evaluation.models", "ConfusionMatrixRecord"),
    "METRIC_DEFINITIONS": ("app.engine.native.evaluation.metrics", "METRIC_DEFINITIONS"),
    "get_metric_definition": ("app.engine.native.evaluation.metrics", "get_metric_definition"),
    "calculate_precision_recall_f1": ("app.engine.native.evaluation.metrics", "calculate_precision_recall_f1"),
    "build_confusion_matrix": ("app.engine.native.evaluation.metrics", "build_confusion_matrix"),
    "calculate_evidence_quality_metrics": ("app.engine.native.evaluation.metrics", "calculate_evidence_quality_metrics"),
    "calculate_citation_integrity_metrics": ("app.engine.native.evaluation.metrics", "calculate_citation_integrity_metrics"),
    "calculate_claim_verification_metrics": ("app.engine.native.evaluation.metrics", "calculate_claim_verification_metrics"),
    "calculate_research_coverage_metrics": ("app.engine.native.evaluation.metrics", "calculate_research_coverage_metrics"),
    "calculate_backfilling_metrics": ("app.engine.native.evaluation.metrics", "calculate_backfilling_metrics"),
    "calculate_aggregate_diagnostic_score": ("app.engine.native.evaluation.metrics", "calculate_aggregate_diagnostic_score"),
}

__all__ = list(_LAZY_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = target
    value = getattr(importlib.import_module(mod_name), attr_name)
    globals()[name] = value
    return value


def __dir__() -> List[str]:
    return sorted(set(globals()) | set(__all__))
