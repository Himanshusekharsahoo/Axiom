"""AXIOM Native Perspective Discovery Module.

Provides isolated, production-grade perspective discovery and diversity optimization
for AXIOM AI research workflows.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any, Dict, List, Tuple

if TYPE_CHECKING:
    from app.engine.native.perspective_discovery.adapter import (
        PerspectiveProviderAdapter,
        sanitize_secret,
    )
    from app.engine.native.perspective_discovery.compat import (
        AxiomPersonaGeneratorFacade,
        generate_persona,
    )
    from app.engine.native.perspective_discovery.diversity_scorer import DiversityScorer
    from app.engine.native.perspective_discovery.domain_analyzer import DomainAnalyzer
    from app.engine.native.perspective_discovery.engine import NativePerspectiveDiscoveryEngine
    from app.engine.native.perspective_discovery.models import (
        DomainProfile,
        EpistemicStance,
        EvidenceType,
        PerspectiveDiscoveryCancelledError,
        PerspectiveDiscoveryError,
        PerspectiveDiscoveryProviderError,
        PerspectiveDiscoveryTimeoutError,
        PerspectiveDiscoveryValidationError,
        PerspectiveItem,
        PerspectiveProvenanceItem,
        PerspectiveSet,
        ResearchDomain,
    )
    from app.engine.native.perspective_discovery.synthesizer import PerspectiveSynthesizer

_LAZY_EXPORTS: Dict[str, Tuple[str, str]] = {
    "EpistemicStance": ("app.engine.native.perspective_discovery.models", "EpistemicStance"),
    "ResearchDomain": ("app.engine.native.perspective_discovery.models", "ResearchDomain"),
    "EvidenceType": ("app.engine.native.perspective_discovery.models", "EvidenceType"),
    "PerspectiveProvenanceItem": ("app.engine.native.perspective_discovery.models", "PerspectiveProvenanceItem"),
    "DomainProfile": ("app.engine.native.perspective_discovery.models", "DomainProfile"),
    "PerspectiveItem": ("app.engine.native.perspective_discovery.models", "PerspectiveItem"),
    "PerspectiveSet": ("app.engine.native.perspective_discovery.models", "PerspectiveSet"),
    "PerspectiveDiscoveryError": ("app.engine.native.perspective_discovery.models", "PerspectiveDiscoveryError"),
    "PerspectiveDiscoveryValidationError": ("app.engine.native.perspective_discovery.models", "PerspectiveDiscoveryValidationError"),
    "PerspectiveDiscoveryProviderError": ("app.engine.native.perspective_discovery.models", "PerspectiveDiscoveryProviderError"),
    "PerspectiveDiscoveryTimeoutError": ("app.engine.native.perspective_discovery.models", "PerspectiveDiscoveryTimeoutError"),
    "PerspectiveDiscoveryCancelledError": ("app.engine.native.perspective_discovery.models", "PerspectiveDiscoveryCancelledError"),
    "NativePerspectiveDiscoveryEngine": ("app.engine.native.perspective_discovery.engine", "NativePerspectiveDiscoveryEngine"),
    "DomainAnalyzer": ("app.engine.native.perspective_discovery.domain_analyzer", "DomainAnalyzer"),
    "PerspectiveSynthesizer": ("app.engine.native.perspective_discovery.synthesizer", "PerspectiveSynthesizer"),
    "DiversityScorer": ("app.engine.native.perspective_discovery.diversity_scorer", "DiversityScorer"),
    "PerspectiveProviderAdapter": ("app.engine.native.perspective_discovery.adapter", "PerspectiveProviderAdapter"),
    "sanitize_secret": ("app.engine.native.perspective_discovery.adapter", "sanitize_secret"),
    "AxiomPersonaGeneratorFacade": ("app.engine.native.perspective_discovery.compat", "AxiomPersonaGeneratorFacade"),
    "generate_persona": ("app.engine.native.perspective_discovery.compat", "generate_persona"),
}

__all__ = [
    "EpistemicStance",
    "ResearchDomain",
    "EvidenceType",
    "PerspectiveProvenanceItem",
    "DomainProfile",
    "PerspectiveItem",
    "PerspectiveSet",
    "PerspectiveDiscoveryError",
    "PerspectiveDiscoveryValidationError",
    "PerspectiveDiscoveryProviderError",
    "PerspectiveDiscoveryTimeoutError",
    "PerspectiveDiscoveryCancelledError",
    "NativePerspectiveDiscoveryEngine",
    "DomainAnalyzer",
    "PerspectiveSynthesizer",
    "DiversityScorer",
    "PerspectiveProviderAdapter",
    "sanitize_secret",
    "AxiomPersonaGeneratorFacade",
    "generate_persona",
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
