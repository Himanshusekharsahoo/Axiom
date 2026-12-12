"""AXIOM Native — Semantic Claim Verification and Evidence Entailment Package.

Provides Native-owned semantic claim verification, multi-source entailment reasoning,
prompt-injection shielded evidence evaluation, and explainable grounding metrics.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any, Dict, List, Tuple

if TYPE_CHECKING:
    from app.engine.native.verification.models import (
        CalculationVerificationRecord,
        ClaimVerificationRecord,
        ClaimVerificationSummary,
        EntailmentRelation,
        ObjectiveFulfillmentRecord,
        PassageEntailmentDetail,
        ReportStatementTarget,
        ReportStatementVerificationRecord,
        VerificationStatus,
    )
    from app.engine.native.verification.verifier import NativeSemanticClaimVerifier

_LAZY_EXPORTS: Dict[str, Tuple[str, str]] = {
    "NativeSemanticClaimVerifier": ("app.engine.native.verification.verifier", "NativeSemanticClaimVerifier"),
    "VerificationStatus": ("app.engine.native.verification.models", "VerificationStatus"),
    "EntailmentRelation": ("app.engine.native.verification.models", "EntailmentRelation"),
    "PassageEntailmentDetail": ("app.engine.native.verification.models", "PassageEntailmentDetail"),
    "ClaimVerificationRecord": ("app.engine.native.verification.models", "ClaimVerificationRecord"),
    "ClaimVerificationSummary": ("app.engine.native.verification.models", "ClaimVerificationSummary"),
    "ReportStatementTarget": ("app.engine.native.verification.models", "ReportStatementTarget"),
    "ReportStatementVerificationRecord": ("app.engine.native.verification.models", "ReportStatementVerificationRecord"),
    "CalculationVerificationRecord": ("app.engine.native.verification.models", "CalculationVerificationRecord"),
    "ObjectiveFulfillmentRecord": ("app.engine.native.verification.models", "ObjectiveFulfillmentRecord"),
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
