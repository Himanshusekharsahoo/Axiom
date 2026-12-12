"""Zero-dependency leaf exception hierarchy for AXIOM Native Research Orchestrator.

Kept free of model, retrieval, persistence, and provider imports so submodules
can raise and catch orchestrator cancellation/timeout/checkpoint errors
without creating package-wide circular imports.
"""


class OrchestratorError(Exception):
    """Base exception for all native orchestrator errors."""


class OrchestratorTimeoutError(OrchestratorError):
    """Raised when orchestrator total timeout or stage deadline expires."""


class OrchestratorCancellationError(OrchestratorError):
    """Raised when orchestrator execution is cooperatively cancelled."""


class CheckpointCompatibilityError(OrchestratorError):
    """An explicitly supplied checkpoint cannot safely continue this request."""


class CheckpointAuthorizationError(OrchestratorError):
    """Checkpoint persistence rejected the current execution authorization."""


class CheckpointOwnershipLostError(OrchestratorError):
    """Checkpoint persistence rejected a stale execution owner or fence."""


class CheckpointPersistenceError(OrchestratorError):
    """Expected transient checkpoint storage failure that need not abort research."""


class EngineNotFoundError(OrchestratorError):
    """Raised when an unregistered engine type is requested from EngineRegistry."""


class EngineRegistrationError(OrchestratorError):
    """Raised when an engine fails validation during registration."""
