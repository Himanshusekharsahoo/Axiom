"""AXIOM Research Engine Protocol.

Defines the formal protocol implemented by all research execution engines in the AXIOM platform.
"""

from typing import Protocol, runtime_checkable

from app.engine.native.orchestrator.models import (
    NativeResearchRequest,
    NativeResearchResult,
    ResearchExecutionContext,
)


@runtime_checkable
class ResearchEngineProtocol(Protocol):
    """Formal protocol for asynchronous research engine execution in AXIOM.

    Enforces a uniform interface across independent native execution pipelines
    and any optional third-party adapters registered at runtime.
    """

    async def execute_async(
        self,
        request: NativeResearchRequest,
        context: ResearchExecutionContext,
    ) -> NativeResearchResult:
        """Execute a complete research job asynchronously.

        Args:
            request: Validated serializable research request.
            context: Runtime execution context containing session factory,
                     cancellation event, event callback bridge, and monotonic deadline.

        Returns:
            Structured NativeResearchResult with terminal status and stage artifacts.
        """
        ...
