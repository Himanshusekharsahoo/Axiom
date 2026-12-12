"""Stanford STORM Compatibility Facade for AXIOM Native Perspective Discovery.

Exposes the legacy `generate_persona(topic, max_num_persona)` interface expected by
Stanford STORM components while internally executing native AXIOM perspective discovery
and retaining structured provenance records.

NOTE: As per Phase 2C constraints, this compatibility facade is NOT yet wired into
the active production runner.
"""

from typing import List, Optional

from app.engine.native.perspective_discovery.engine import NativePerspectiveDiscoveryEngine
from app.engine.native.perspective_discovery.models import (
    PerspectiveDiscoveryValidationError,
    PerspectiveSet,
)

DEFAULT_BASIC_FACT_WRITER_PERSONA = (
    "Basic fact writer: Basic fact writer focusing on broadly covering the basic facts about the topic."
)


class AxiomPersonaGeneratorFacade:
    """Compatibility facade presenting a legacy StormPersonaGenerator-compliant API."""

    def __init__(
        self,
        engine: Optional[NativePerspectiveDiscoveryEngine] = None,
        prepend_basic_fact_writer: bool = True,
    ) -> None:
        """Initialize compatibility facade.

        Args:
            engine: Configured NativePerspectiveDiscoveryEngine instance or None for default.
            prepend_basic_fact_writer: If True, prepends the canonical 'Basic fact writer'
                                       persona to match Stanford STORM engine contracts.
        """
        self.engine = engine or NativePerspectiveDiscoveryEngine()
        self.prepend_basic_fact_writer = prepend_basic_fact_writer
        self.last_perspective_set: Optional[PerspectiveSet] = None

    def generate_persona(self, topic: str, max_num_persona: int = 3) -> List[str]:
        """Generate formatted persona strings adhering to legacy Stanford contracts.

        Args:
            topic: Research subject or topic.
            max_num_persona: Maximum number of candidate personas to return (excluding the
                             default 'Basic fact writer' if prepended). Must be non-negative.

        Returns:
            List of formatted persona strings:
            ['Basic fact writer: ...', 'Role Name: Description', ...]

        Raises:
            PerspectiveDiscoveryValidationError: If topic is empty/whitespace or max_num_persona < 0.
        """
        # Input validation: Topic must be non-empty string
        if not topic or not isinstance(topic, str) or not topic.strip():
            raise PerspectiveDiscoveryValidationError(
                "Topic cannot be empty or whitespace only for persona generation."
            )

        # Validation policy: max_num_persona must be non-negative
        if max_num_persona < 0:
            raise PerspectiveDiscoveryValidationError(
                f"max_num_persona must be non-negative (>= 0), received {max_num_persona}."
            )

        # Stanford compatibility: When max_num_persona == 0, return only the default Basic Fact Writer
        # without invoking unnecessary perspective generation.
        if max_num_persona == 0:
            self.last_perspective_set = None
            if self.prepend_basic_fact_writer:
                return [DEFAULT_BASIC_FACT_WRITER_PERSONA]
            return []

        # Execute native discovery synchronously for max_num_persona >= 1
        perspective_set = self.engine.discover_sync(
            topic=topic.strip(),
            max_perspectives=max_num_persona,
        )

        # Retain complete structured provenance internally
        self.last_perspective_set = perspective_set

        # Format perspectives as legacy strings
        formatted_personas = [
            p.to_persona_string() for p in perspective_set.perspectives[:max_num_persona]
        ]

        if self.prepend_basic_fact_writer:
            return [DEFAULT_BASIC_FACT_WRITER_PERSONA] + formatted_personas

        return formatted_personas

    def get_last_perspective_set(self) -> Optional[PerspectiveSet]:
        """Retrieve complete structured PerspectiveSet from the most recent run."""
        return self.last_perspective_set


# Module-level convenience function
_DEFAULT_FACADE = AxiomPersonaGeneratorFacade()


def generate_persona(topic: str, max_num_persona: int = 3) -> List[str]:
    """Module-level compatibility entry point generating legacy persona strings.

    Args:
        topic: Research subject or topic.
        max_num_persona: Maximum number of generated personas.

    Returns:
        List of persona strings compatible with Stanford STORM.
    """
    return _DEFAULT_FACADE.generate_persona(topic=topic, max_num_persona=max_num_persona)
