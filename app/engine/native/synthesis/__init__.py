"""AXIOM Native Knowledge Synthesis and Claim Validation Package.

Provides independently owned native intelligence capabilities for transforming
evaluated evidence into structured, traceable research knowledge:
- Evidence-to-claim extraction (empirical, statistical, causal, descriptive, comparative, interpretive, hypothesis, opinion)
- Atomic claim generation and grounding
- Explicit claim-to-evidence mapping and polarity-aware linking
- Multi-dimensional validation (supported, partially supported, contested, unsupported, insufficient evidence)
- Contradiction-aware synthesis preserving conflicting assertions without artificial consensus
- Multi-perspective synthesis across epistemic stances
- Full provenance and source preservation for downstream report generation
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any, Dict, List, Tuple

if TYPE_CHECKING:
    from app.engine.native.synthesis.analytical_reasoning import NativeAnalyticalReasoner
    from app.engine.native.synthesis.claim_extractor import NativeClaimExtractor
    from app.engine.native.synthesis.claim_validator import NativeClaimValidator
    from app.engine.native.synthesis.computation import (
        NativeDeterministicCalculator,
        are_units_compatible,
        convert_value,
        run_conditional_calculations,
    )
    from app.engine.native.synthesis.knowledge_synthesizer import NativeKnowledgeSynthesizer
    from app.engine.native.synthesis.models import (
        AnalyticalFinding,
        AnalyticalRelationship,
        AtomicClaim,
        CalculationInput,
        CalculationRecord,
        ClaimEvidenceLink,
        ClaimRelationship,
        ClaimType,
        ClaimValidationResult,
        ClaimValidationStatus,
        ComparisonMatrixRow,
        KnowledgeSection,
        SynthesisCancelledError,
        SynthesisError,
        SynthesisExecutionError,
        SynthesisTimeoutError,
        SynthesisValidationError,
        SynthesizedKnowledge,
        validate_claim_evidence_references,
        validate_evidence_links,
    )

_LAZY_EXPORTS: Dict[str, Tuple[str, str]] = {
    "NativeKnowledgeSynthesizer": ("app.engine.native.synthesis.knowledge_synthesizer", "NativeKnowledgeSynthesizer"),
    "NativeAnalyticalReasoner": ("app.engine.native.synthesis.analytical_reasoning", "NativeAnalyticalReasoner"),
    "NativeDeterministicCalculator": ("app.engine.native.synthesis.computation", "NativeDeterministicCalculator"),
    "NativeClaimExtractor": ("app.engine.native.synthesis.claim_extractor", "NativeClaimExtractor"),
    "NativeClaimValidator": ("app.engine.native.synthesis.claim_validator", "NativeClaimValidator"),
    "AnalyticalFinding": ("app.engine.native.synthesis.models", "AnalyticalFinding"),
    "AnalyticalRelationship": ("app.engine.native.synthesis.models", "AnalyticalRelationship"),
    "CalculationInput": ("app.engine.native.synthesis.models", "CalculationInput"),
    "CalculationRecord": ("app.engine.native.synthesis.models", "CalculationRecord"),
    "ComparisonMatrixRow": ("app.engine.native.synthesis.models", "ComparisonMatrixRow"),
    "AtomicClaim": ("app.engine.native.synthesis.models", "AtomicClaim"),
    "ClaimEvidenceLink": ("app.engine.native.synthesis.models", "ClaimEvidenceLink"),
    "ClaimValidationResult": ("app.engine.native.synthesis.models", "ClaimValidationResult"),
    "KnowledgeSection": ("app.engine.native.synthesis.models", "KnowledgeSection"),
    "SynthesizedKnowledge": ("app.engine.native.synthesis.models", "SynthesizedKnowledge"),
    "ClaimType": ("app.engine.native.synthesis.models", "ClaimType"),
    "ClaimRelationship": ("app.engine.native.synthesis.models", "ClaimRelationship"),
    "ClaimValidationStatus": ("app.engine.native.synthesis.models", "ClaimValidationStatus"),
    "SynthesisError": ("app.engine.native.synthesis.models", "SynthesisError"),
    "SynthesisValidationError": ("app.engine.native.synthesis.models", "SynthesisValidationError"),
    "SynthesisExecutionError": ("app.engine.native.synthesis.models", "SynthesisExecutionError"),
    "SynthesisTimeoutError": ("app.engine.native.synthesis.models", "SynthesisTimeoutError"),
    "SynthesisCancelledError": ("app.engine.native.synthesis.models", "SynthesisCancelledError"),
    "are_units_compatible": ("app.engine.native.synthesis.computation", "are_units_compatible"),
    "convert_value": ("app.engine.native.synthesis.computation", "convert_value"),
    "run_conditional_calculations": ("app.engine.native.synthesis.computation", "run_conditional_calculations"),
    "validate_claim_evidence_references": ("app.engine.native.synthesis.models", "validate_claim_evidence_references"),
    "validate_evidence_links": ("app.engine.native.synthesis.models", "validate_evidence_links"),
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
