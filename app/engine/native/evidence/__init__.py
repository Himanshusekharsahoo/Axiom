"""AXIOM Native Evidence and Retrieval Package.

Provides unified hybrid retrieval, multi-dimensional evidence evaluation,
provenance tracking, deduplication, and explainable contradiction detection.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any, Dict, List, Tuple

if TYPE_CHECKING:
    from app.engine.native.evidence.evaluator import NativeEvidenceEvaluator
    from app.engine.native.evidence.models import (
        ContradictionGroup,
        EvaluatedEvidenceCollection,
        EvidenceError,
        EvidenceEvaluation,
        EvidencePassage,
        EvidenceSource,
        EvidenceValidationError,
        RetrievalExecutionError,
        SourceType,
    )
    from app.engine.native.evidence.quality_assessor import NativeEvidenceQualityAssessor
    from app.engine.native.evidence.quality_models import (
        CitationIntegrityAudit,
        EvidenceCompletenessMetrics,
        EvidencePassageQuality,
        EvidenceQualityAssessment,
        PerspectiveEvidenceCoverage,
        RedundancyClassification,
        SourceProvenanceClassification,
    )
    from app.engine.native.evidence.retriever import NativeHybridRetriever

_LAZY_EXPORTS: Dict[str, Tuple[str, str]] = {
    "NativeHybridRetriever": ("app.engine.native.evidence.retriever", "NativeHybridRetriever"),
    "NativeEvidenceEvaluator": ("app.engine.native.evidence.evaluator", "NativeEvidenceEvaluator"),
    "NativeEvidenceQualityAssessor": ("app.engine.native.evidence.quality_assessor", "NativeEvidenceQualityAssessor"),
    "EvidenceQualityAssessment": ("app.engine.native.evidence.quality_models", "EvidenceQualityAssessment"),
    "EvidencePassageQuality": ("app.engine.native.evidence.quality_models", "EvidencePassageQuality"),
    "EvidenceCompletenessMetrics": ("app.engine.native.evidence.quality_models", "EvidenceCompletenessMetrics"),
    "CitationIntegrityAudit": ("app.engine.native.evidence.quality_models", "CitationIntegrityAudit"),
    "PerspectiveEvidenceCoverage": ("app.engine.native.evidence.quality_models", "PerspectiveEvidenceCoverage"),
    "SourceProvenanceClassification": ("app.engine.native.evidence.quality_models", "SourceProvenanceClassification"),
    "RedundancyClassification": ("app.engine.native.evidence.quality_models", "RedundancyClassification"),
    "EvidenceSource": ("app.engine.native.evidence.models", "EvidenceSource"),
    "EvidencePassage": ("app.engine.native.evidence.models", "EvidencePassage"),
    "EvidenceEvaluation": ("app.engine.native.evidence.models", "EvidenceEvaluation"),
    "ContradictionGroup": ("app.engine.native.evidence.models", "ContradictionGroup"),
    "EvaluatedEvidenceCollection": ("app.engine.native.evidence.models", "EvaluatedEvidenceCollection"),
    "SourceType": ("app.engine.native.evidence.models", "SourceType"),
    "EvidenceError": ("app.engine.native.evidence.models", "EvidenceError"),
    "EvidenceValidationError": ("app.engine.native.evidence.models", "EvidenceValidationError"),
    "RetrievalExecutionError": ("app.engine.native.evidence.models", "RetrievalExecutionError"),
}

__all__ = [
    "NativeHybridRetriever",
    "NativeEvidenceEvaluator",
    "NativeEvidenceQualityAssessor",
    "EvidenceQualityAssessment",
    "EvidencePassageQuality",
    "EvidenceCompletenessMetrics",
    "CitationIntegrityAudit",
    "PerspectiveEvidenceCoverage",
    "SourceProvenanceClassification",
    "RedundancyClassification",
    "EvidenceSource",
    "EvidencePassage",
    "EvidenceEvaluation",
    "ContradictionGroup",
    "EvaluatedEvidenceCollection",
    "SourceType",
    "EvidenceError",
    "EvidenceValidationError",
    "RetrievalExecutionError",
]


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
