"""AXIOM Native — Phase E9-C: Research Coverage, Perspective Diversity & Gap Detection Package."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any, Dict, List, Tuple

if TYPE_CHECKING:
    from app.engine.native.coverage.assessor import NativeCoverageAssessor
    from app.engine.native.coverage.models import (
        CoverageAssessmentSummary,
        CoverageMetrics,
        CoverageStatus,
        EvidenceDimensionMapping,
        GapCategory,
        GapSeverity,
        PerspectiveCoverageDetail,
        PerspectiveCoverageStatus,
        ResearchDimensionRecord,
        ResearchGapRecord,
    )

_LAZY_EXPORTS: Dict[str, Tuple[str, str]] = {
    "NativeCoverageAssessor": ("app.engine.native.coverage.assessor", "NativeCoverageAssessor"),
    "CoverageAssessmentSummary": ("app.engine.native.coverage.models", "CoverageAssessmentSummary"),
    "CoverageMetrics": ("app.engine.native.coverage.models", "CoverageMetrics"),
    "CoverageStatus": ("app.engine.native.coverage.models", "CoverageStatus"),
    "EvidenceDimensionMapping": ("app.engine.native.coverage.models", "EvidenceDimensionMapping"),
    "GapCategory": ("app.engine.native.coverage.models", "GapCategory"),
    "GapSeverity": ("app.engine.native.coverage.models", "GapSeverity"),
    "PerspectiveCoverageDetail": ("app.engine.native.coverage.models", "PerspectiveCoverageDetail"),
    "PerspectiveCoverageStatus": ("app.engine.native.coverage.models", "PerspectiveCoverageStatus"),
    "ResearchDimensionRecord": ("app.engine.native.coverage.models", "ResearchDimensionRecord"),
    "ResearchGapRecord": ("app.engine.native.coverage.models", "ResearchGapRecord"),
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
