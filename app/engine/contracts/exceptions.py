"""AXIOM Engine Exceptions.

Standardized exception hierarchy for AXIOM research engines and legacy adapters.
Independent of Stanford STORM and DSPy.
"""


class StormAdapterError(Exception):
    """Base exception for all research engine adapter operations."""

    pass


# AXIOM-native aliases
AxiomAdapterError = StormAdapterError
EngineAdapterError = StormAdapterError


class EngineValidationError(StormAdapterError):
    """Raised when request parameters fail validation."""

    pass


class EngineExecutionError(StormAdapterError):
    """Raised when an underlying engine crashes during execution."""

    pass


class EngineStateError(StormAdapterError):
    """Raised when an operation is attempted in an invalid session or runner state."""

    pass


# Compatibility exception alias
SessionError = EngineStateError
