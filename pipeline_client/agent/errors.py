"""Typed pipeline failures. They carry no provider response body, so logs do not leak secrets."""

from __future__ import annotations


class ProviderError(RuntimeError):
    """Base class for a sanitized external-provider failure."""

    retryable = False

    def __init__(self, message: str, *, provider: str, code: str) -> None:
        super().__init__(message)
        self.provider = provider
        self.code = code


class RetryableProviderError(ProviderError):
    """Transient provider failure safe to retry in a later invocation."""

    retryable = True


class PermanentProviderError(ProviderError):
    """Request or policy failure that retrying unchanged will not fix."""


# Matched by name because two of these are defined in the backend, which imports the agent.
_CONTROL_FLOW_EXCEPTION_NAMES = {
    "AgentCancelled",
    "HandoffFailed",
    "HandoffTriggered",
    "PipelineWorkRemaining",
    "RunBudgetExceeded",
}


def is_control_flow_exception(exc: BaseException) -> bool:
    """True for exceptions that steer the run (cancel, handoff, budget), subclasses included."""
    return any(cls.__name__ in _CONTROL_FLOW_EXCEPTION_NAMES for cls in type(exc).__mro__)
