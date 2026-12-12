"""AXIOM Native Research Planning Package.

Provides dedicated research planning capabilities, task decomposition,
DAG validation, resource budgeting, and investigative question generation.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any, Dict, List, Tuple

if TYPE_CHECKING:
    from app.engine.native.planning.models import (
        InvestigativeQuestion,
        PlanningBudgetError,
        PlanningDAGError,
        PlanningError,
        PlanningTimeoutError,
        PlanningValidationError,
        QuestionGenerationResult,
        ResearchPlan,
        ResearchTask,
        RetrievalBudget,
        RetrievalTarget,
    )
    from app.engine.native.planning.planner import NativeResearchPlanner
    from app.engine.native.planning.question_generator import NativeQuestionGenerator
    from app.engine.native.planning.validators import (
        validate_budget,
        validate_dag,
        validate_research_plan,
    )

_LAZY_EXPORTS: Dict[str, Tuple[str, str]] = {
    "NativeResearchPlanner": ("app.engine.native.planning.planner", "NativeResearchPlanner"),
    "NativeQuestionGenerator": ("app.engine.native.planning.question_generator", "NativeQuestionGenerator"),
    "ResearchPlan": ("app.engine.native.planning.models", "ResearchPlan"),
    "ResearchTask": ("app.engine.native.planning.models", "ResearchTask"),
    "RetrievalBudget": ("app.engine.native.planning.models", "RetrievalBudget"),
    "RetrievalTarget": ("app.engine.native.planning.models", "RetrievalTarget"),
    "InvestigativeQuestion": ("app.engine.native.planning.models", "InvestigativeQuestion"),
    "QuestionGenerationResult": ("app.engine.native.planning.models", "QuestionGenerationResult"),
    "validate_dag": ("app.engine.native.planning.validators", "validate_dag"),
    "validate_budget": ("app.engine.native.planning.validators", "validate_budget"),
    "validate_research_plan": ("app.engine.native.planning.validators", "validate_research_plan"),
    "PlanningError": ("app.engine.native.planning.models", "PlanningError"),
    "PlanningValidationError": ("app.engine.native.planning.models", "PlanningValidationError"),
    "PlanningDAGError": ("app.engine.native.planning.models", "PlanningDAGError"),
    "PlanningBudgetError": ("app.engine.native.planning.models", "PlanningBudgetError"),
    "PlanningTimeoutError": ("app.engine.native.planning.models", "PlanningTimeoutError"),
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
