"""AXIOM Native Research Orchestrator and Engine Registry.

Independently owned AXIOM Native Intelligence layer connecting:
E2 (Perspective Discovery) -> E3 (Planning) -> E4 (Hybrid Retrieval) ->
E5 (Knowledge Synthesis) -> E6 (Report Generation).
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any, Dict, List, Tuple

from app.engine.native.orchestrator.exceptions import (
    EngineNotFoundError,
    EngineRegistrationError,
    OrchestratorCancellationError,
    OrchestratorError,
    OrchestratorTimeoutError,
)

if TYPE_CHECKING:
    from app.engine.native.orchestrator.models import (
        NativeResearchEvent,
        NativeResearchRequest,
        NativeResearchResult,
        ResearchExecutionContext,
    )
    from app.engine.native.orchestrator.orchestrator import NativeResearchOrchestrator
    from app.engine.native.orchestrator.protocol import ResearchEngineProtocol
    from app.engine.native.orchestrator.registry import EngineRegistry

_LAZY_EXPORTS: Dict[str, Tuple[str, str]] = {
    "NativeResearchOrchestrator": ("app.engine.native.orchestrator.orchestrator", "NativeResearchOrchestrator"),
    "EngineRegistry": ("app.engine.native.orchestrator.registry", "EngineRegistry"),
    "ResearchEngineProtocol": ("app.engine.native.orchestrator.protocol", "ResearchEngineProtocol"),
    "NativeResearchRequest": ("app.engine.native.orchestrator.models", "NativeResearchRequest"),
    "NativeResearchResult": ("app.engine.native.orchestrator.models", "NativeResearchResult"),
    "NativeResearchEvent": ("app.engine.native.orchestrator.models", "NativeResearchEvent"),
    "ResearchExecutionContext": ("app.engine.native.orchestrator.models", "ResearchExecutionContext"),
}

__all__ = [
    "NativeResearchOrchestrator",
    "EngineRegistry",
    "ResearchEngineProtocol",
    "NativeResearchRequest",
    "NativeResearchResult",
    "NativeResearchEvent",
    "ResearchExecutionContext",
    "OrchestratorError",
    "OrchestratorTimeoutError",
    "OrchestratorCancellationError",
    "EngineNotFoundError",
    "EngineRegistrationError",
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
