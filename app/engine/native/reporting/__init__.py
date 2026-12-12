"""AXIOM Native Report Generation Package.

Provides independently owned native intelligence capabilities for transforming
Phase E5 SynthesizedKnowledge into structured, traceable research reports:
- Evidence-grounded section hierarchy and paragraph composition
- Sequential citation numbering and inline marker resolution
- Multi-perspective analysis preservation across epistemic stances
- Dedicated contested findings and disagreement preservation
- Clear demarcation of working hypotheses from verified findings
- Comprehensive validation against hallucinated claims or evidence IDs
- Deterministic offline generation and safe provider-assisted polishing
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any, Dict, List, Tuple

if TYPE_CHECKING:
    from app.engine.native.reporting.citation_renderer import NativeCitationRenderer
    from app.engine.native.reporting.models import (
        PlannedReportSection,
        ReportCancelledError,
        ReportCitation,
        ReportError,
        ReportExecutionError,
        ReportGenerationConfig,
        ReportMetadata,
        ReportOutline,
        ReportParagraph,
        ReportSection,
        ReportTimeoutError,
        ReportValidationError,
        ReportValidationResult,
        ResearchReport,
    )
    from app.engine.native.reporting.outline_planner import NativeReportOutlinePlanner
    from app.engine.native.reporting.report_builder import NativeReportBuilder
    from app.engine.native.reporting.report_reviser import NativeReportReviser
    from app.engine.native.reporting.report_validator import NativeReportValidator
    from app.engine.native.reporting.section_generator import NativeSectionGenerator

_LAZY_EXPORTS: Dict[str, Tuple[str, str]] = {
    "NativeReportBuilder": ("app.engine.native.reporting.report_builder", "NativeReportBuilder"),
    "NativeReportOutlinePlanner": ("app.engine.native.reporting.outline_planner", "NativeReportOutlinePlanner"),
    "NativeReportReviser": ("app.engine.native.reporting.report_reviser", "NativeReportReviser"),
    "NativeSectionGenerator": ("app.engine.native.reporting.section_generator", "NativeSectionGenerator"),
    "NativeCitationRenderer": ("app.engine.native.reporting.citation_renderer", "NativeCitationRenderer"),
    "NativeReportValidator": ("app.engine.native.reporting.report_validator", "NativeReportValidator"),
    "ResearchReport": ("app.engine.native.reporting.models", "ResearchReport"),
    "ReportOutline": ("app.engine.native.reporting.models", "ReportOutline"),
    "PlannedReportSection": ("app.engine.native.reporting.models", "PlannedReportSection"),
    "ReportSection": ("app.engine.native.reporting.models", "ReportSection"),
    "ReportParagraph": ("app.engine.native.reporting.models", "ReportParagraph"),
    "ReportCitation": ("app.engine.native.reporting.models", "ReportCitation"),
    "ReportMetadata": ("app.engine.native.reporting.models", "ReportMetadata"),
    "ReportGenerationConfig": ("app.engine.native.reporting.models", "ReportGenerationConfig"),
    "ReportValidationResult": ("app.engine.native.reporting.models", "ReportValidationResult"),
    "ReportError": ("app.engine.native.reporting.models", "ReportError"),
    "ReportValidationError": ("app.engine.native.reporting.models", "ReportValidationError"),
    "ReportExecutionError": ("app.engine.native.reporting.models", "ReportExecutionError"),
    "ReportTimeoutError": ("app.engine.native.reporting.models", "ReportTimeoutError"),
    "ReportCancelledError": ("app.engine.native.reporting.models", "ReportCancelledError"),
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
