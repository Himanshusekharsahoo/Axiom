"""AXIOM Native — Phase E9-D: Autonomous Research Gap Backfilling & Evidence Acquisition.

Provides bounded, gap-driven follow-up query generation, targeted retrieval,
cumulative evidence reassessment, and audit metadata preservation without
unbounded recursion or infinite loops.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any, Dict, List, Tuple

if TYPE_CHECKING:
    from app.engine.native.backfilling.backfiller import NativeGapBackfiller
    from app.engine.native.backfilling.models import (
        BackfillTerminationReason,
        BackfillingConfig,
        BackfillingRoundRecord,
        GapBackfillingSummary,
        GapResolutionStatus,
        TargetedQueryRecord,
    )
    from app.engine.native.backfilling.query_generator import (
        TargetedQueryGenerator,
        _sanitize_query_text,
    )

_LAZY_EXPORTS: Dict[str, Tuple[str, str]] = {
    "NativeGapBackfiller": ("app.engine.native.backfilling.backfiller", "NativeGapBackfiller"),
    "BackfillingConfig": ("app.engine.native.backfilling.models", "BackfillingConfig"),
    "TargetedQueryGenerator": ("app.engine.native.backfilling.query_generator", "TargetedQueryGenerator"),
    "_sanitize_query_text": ("app.engine.native.backfilling.query_generator", "_sanitize_query_text"),
    "TargetedQueryRecord": ("app.engine.native.backfilling.models", "TargetedQueryRecord"),
    "BackfillingRoundRecord": ("app.engine.native.backfilling.models", "BackfillingRoundRecord"),
    "GapBackfillingSummary": ("app.engine.native.backfilling.models", "GapBackfillingSummary"),
    "GapResolutionStatus": ("app.engine.native.backfilling.models", "GapResolutionStatus"),
    "BackfillTerminationReason": ("app.engine.native.backfilling.models", "BackfillTerminationReason"),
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
