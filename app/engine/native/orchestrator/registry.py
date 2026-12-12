"""AXIOM Engine Registry.

Provides thread-safe registration and typed lookup for research engines
conforming to the ResearchEngineProtocol.
"""

from __future__ import annotations

import logging
import threading
from typing import Dict, List, Optional

from app.engine.native.orchestrator.models import (
    EngineNotFoundError,
    EngineRegistrationError,
)
from app.engine.native.orchestrator.protocol import ResearchEngineProtocol

logger = logging.getLogger("axiom.engine.native.orchestrator.registry")


class EngineRegistry:
    """Thread-safe registry for research engines implementing ResearchEngineProtocol."""

    def __init__(self) -> None:
        """Initialize empty engine registry."""
        self._engines: Dict[str, ResearchEngineProtocol] = {}
        self._lock = threading.Lock()

    def register(
        self,
        engine_type: str,
        engine: ResearchEngineProtocol,
        overwrite: bool = False,
    ) -> None:
        """Register a research engine under a unique engine type name.

        Args:
            engine_type: Normalized engine identifier (e.g. 'native').
            engine: Engine instance implementing ResearchEngineProtocol.
            overwrite: If True, allows replacing an existing registration.

        Raises:
            EngineRegistrationError: If engine_type is empty, invalid, already registered,
                                     or does not satisfy the protocol.
        """
        if not isinstance(engine_type, str) or not engine_type.strip():
            raise EngineRegistrationError("engine_type must be a non-empty string.")

        clean_type = engine_type.strip().lower()

        if not hasattr(engine, "execute_async") or not callable(getattr(engine, "execute_async")):
            raise EngineRegistrationError(
                f"Engine registered for '{clean_type}' does not implement callable 'execute_async'."
            )

        with self._lock:
            if clean_type in self._engines and not overwrite:
                raise EngineRegistrationError(
                    f"Engine '{clean_type}' is already registered. Set overwrite=True to replace."
                )
            self._engines[clean_type] = engine
            logger.info("Registered research engine: '%s'", clean_type)

    def get(self, engine_type: str) -> ResearchEngineProtocol:
        """Retrieve a registered research engine by type name.

        Args:
            engine_type: Engine identifier to look up.

        Returns:
            The registered ResearchEngineProtocol instance.

        Raises:
            EngineNotFoundError: If engine_type is not registered. Never falls back silently.
        """
        if not isinstance(engine_type, str) or not engine_type.strip():
            raise EngineNotFoundError(f"Engine type '{engine_type}' is invalid.")

        clean_type = engine_type.strip().lower()

        with self._lock:
            engine = self._engines.get(clean_type)
            if engine is None:
                raise EngineNotFoundError(
                    f"Research engine '{clean_type}' is not registered. "
                    f"Available engines: {sorted(list(self._engines.keys()))}"
                )
            return engine

    def unregister(self, engine_type: str) -> bool:
        """Remove an engine from the registry.

        Args:
            engine_type: Engine identifier to remove.

        Returns:
            True if removed, False if it was not registered.
        """
        if not isinstance(engine_type, str):
            return False

        clean_type = engine_type.strip().lower()

        with self._lock:
            if clean_type in self._engines:
                del self._engines[clean_type]
                logger.info("Unregistered research engine: '%s'", clean_type)
                return True
            return False

    def has_engine(self, engine_type: str) -> bool:
        """Check if an engine type is registered.

        Args:
            engine_type: Engine identifier to check.
        """
        if not isinstance(engine_type, str):
            return False
        clean_type = engine_type.strip().lower()
        with self._lock:
            return clean_type in self._engines

    def list_engines(self) -> List[str]:
        """Return a sorted list of registered engine type identifiers."""
        with self._lock:
            return sorted(list(self._engines.keys()))

    def clear(self) -> None:
        """Clear all registered engines (used primarily in test teardown)."""
        with self._lock:
            self._engines.clear()
