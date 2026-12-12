"""AXIOM Native Execution-Wide LLM Resource Management and Final-Stage Protection.

Provides unified, thread-safe request admission, conservative token/context sizing,
concurrency limits, retry accounting, final-stage capacity protection, provider
degradation provenance, and conservative checkpoint recovery accounting across all
active Native research engine LLM dispatch paths.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import inspect
import math
import threading
import time
from typing import Any, Callable, Dict, Iterator, List, Literal, Optional, Tuple
import uuid

from app.core.exceptions import (
    ProviderAuthenticationError,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderError,
    ProviderQuotaError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from app.engine.native.orchestrator.exceptions import (
    OrchestratorCancellationError,
    OrchestratorTimeoutError,
)


LLMStageTier = Literal["initial", "adaptive", "mandatory_finalization", "optional_enrichment"]

# Centralized, bounded internal defaults (no tokenizer dependency; character-based
# estimates are explicitly tracked as estimates, never exact token counts).
DEFAULT_MAX_LLM_REQUESTS = 24
DEFAULT_MAX_TOTAL_TOKENS = 120_000
DEFAULT_MAX_INPUT_TOKENS_PER_REQUEST = 16_000
DEFAULT_MAX_CONTEXT_TOKENS_PER_REQUEST = 20_000
DEFAULT_MAX_CONCURRENCY = 2
DEFAULT_RESERVED_FINAL_REQUESTS = 4
DEFAULT_RESERVED_FINAL_TOKENS = 20_000
DEFAULT_CHARS_PER_ESTIMATED_TOKEN = 4
DEFAULT_MESSAGE_FRAMING_TOKENS = 32


class LLMAdmissionDeniedError(ProviderError):
    """Raised when an LLM request is denied admission by execution resource controls."""

    def __init__(
        self,
        reason_code: str,
        message: str,
        *,
        stage_tier: str = "initial",
        operation_name: str = "llm_generate",
    ) -> None:
        self.reason_code = reason_code
        self.stage_tier = stage_tier
        self.operation_name = operation_name
        super().__init__(message)


def estimate_tokens_from_chars(char_count: int, framing_tokens: int = DEFAULT_MESSAGE_FRAMING_TOKENS) -> int:
    """Conservatively estimate input token count from character length without a tokenizer."""
    if char_count <= 0:
        return framing_tokens
    return int(math.ceil(char_count / float(DEFAULT_CHARS_PER_ESTIMATED_TOKEN))) + max(0, framing_tokens)


@dataclass
class LLMRequestReservation:
    """Tracks one admitted LLM request reservation through dispatch and settlement."""

    reservation_id: str
    operation_name: str
    stage_tier: LLMStageTier
    estimated_input_tokens: int
    reserved_output_tokens: int
    is_retry: bool = False
    dispatched: bool = False
    settled: bool = False
    outcome: Optional[str] = None
    error_category: Optional[str] = None
    actual_input_tokens: Optional[int] = None
    actual_output_tokens: Optional[int] = None

    @property
    def reserved_total_tokens(self) -> int:
        return self.estimated_input_tokens + self.reserved_output_tokens


@dataclass
class LLMResourceBudget:
    """Execution-wide thread-safe LLM request, token, concurrency, and final-stage budget."""

    max_requests: int = DEFAULT_MAX_LLM_REQUESTS
    max_total_tokens: int = DEFAULT_MAX_TOTAL_TOKENS
    max_input_tokens_per_request: int = DEFAULT_MAX_INPUT_TOKENS_PER_REQUEST
    max_context_tokens_per_request: int = DEFAULT_MAX_CONTEXT_TOKENS_PER_REQUEST
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY
    reserved_final_requests: int = DEFAULT_RESERVED_FINAL_REQUESTS
    reserved_final_tokens: int = DEFAULT_RESERVED_FINAL_TOKENS
    reserved_final_seconds: float = 10.0
    deadline_monotonic: float = 0.0
    total_timeout_seconds: float = 300.0
    cancellation_token: Optional[Callable[[], bool]] = None

    current_stage_tier: LLMStageTier = "initial"
    admitted_requests: int = 0
    dispatched_requests: int = 0
    successful_requests: int = 0
    failed_requests: int = 0
    retried_requests: int = 0
    cancelled_requests: int = 0
    rejected_requests: int = 0
    outstanding_reservations: int = 0
    in_flight_requests: int = 0
    reserved_tokens_in_flight: int = 0
    known_input_tokens: int = 0
    known_output_tokens: int = 0
    unknown_usage_requests: int = 0
    estimated_input_tokens_total: int = 0
    reserved_output_tokens_total: int = 0
    consumed_token_budget: int = 0
    uncertain_in_flight_requests: int = 0
    uncertain_reserved_tokens: int = 0
    historical_checkpoint_without_accounting: bool = False
    usage_certain: bool = True
    last_denial_reason: Optional[str] = None
    degradation_categories: List[str] = field(default_factory=list)
    degradation_events: List[Dict[str, Any]] = field(default_factory=list)
    operation_counts: Dict[str, int] = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock, init=False, repr=False)
    _active_reservations: Dict[str, LLMRequestReservation] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        self.max_requests = max(0, int(self.max_requests))
        self.max_total_tokens = max(0, int(self.max_total_tokens))
        self.max_input_tokens_per_request = max(1, int(self.max_input_tokens_per_request))
        self.max_context_tokens_per_request = max(1, int(self.max_context_tokens_per_request))
        self.max_concurrency = max(1, int(self.max_concurrency))
        self.reserved_final_requests = max(0, min(self.max_requests, int(self.reserved_final_requests)))
        self.reserved_final_tokens = max(0, min(self.max_total_tokens, int(self.reserved_final_tokens)))
        self.reserved_final_seconds = max(0.0, float(self.reserved_final_seconds))

    def set_stage_tier(self, tier: LLMStageTier) -> None:
        with self._lock:
            self.current_stage_tier = tier

    @contextmanager
    def stage_scope(self, tier: LLMStageTier) -> Iterator[None]:
        with self._lock:
            prior = self.current_stage_tier
            self.current_stage_tier = tier
        try:
            yield
        finally:
            with self._lock:
                self.current_stage_tier = prior

    def remaining_seconds(self) -> float:
        if self.deadline_monotonic <= 0.0:
            return max(0.0, self.total_timeout_seconds)
        return max(0.0, self.deadline_monotonic - time.monotonic())

    def committed_requests(self) -> int:
        with self._lock:
            return max(0, self.admitted_requests + self.uncertain_in_flight_requests)

    def remaining_requests(self, stage_tier: Optional[LLMStageTier] = None) -> int:
        with self._lock:
            tier = stage_tier or self.current_stage_tier
            total_left = max(0, self.max_requests - self.committed_requests())
            if tier in ("initial", "adaptive"):
                return max(0, total_left - self.reserved_final_requests)
            return total_left

    def committed_tokens(self) -> int:
        with self._lock:
            return max(
                0,
                self.consumed_token_budget
                + self.reserved_tokens_in_flight
                + self.uncertain_reserved_tokens,
            )

    def remaining_tokens(self, stage_tier: Optional[LLMStageTier] = None) -> int:
        with self._lock:
            tier = stage_tier or self.current_stage_tier
            total_left = max(0, self.max_total_tokens - self.committed_tokens())
            if tier in ("initial", "adaptive"):
                return max(0, total_left - self.reserved_final_tokens)
            return total_left

    def can_admit_adaptive_operation(self, min_extra_seconds: float = 2.0) -> Tuple[bool, Optional[str]]:
        """Check whether adaptive work can proceed without encroaching on final-stage reserves."""
        if self.cancellation_token and self.cancellation_token():
            return False, "cancelled"
        if self.deadline_monotonic > 0.0 and self.remaining_seconds() <= self.reserved_final_seconds + min_extra_seconds:
            return False, "execution_deadline_approaching"
        with self._lock:
            if self.remaining_requests("adaptive") <= 0:
                return False, "llm_request_budget_exhausted"
            if self.remaining_tokens("adaptive") < 512:
                return False, "token_budget_exhausted"
        return True, None

    def has_capacity_for_optional_enrichment(
        self,
        *,
        reserve_mandatory_requests: int = 1,
        reserve_mandatory_tokens: int = 1500,
        min_extra_seconds: float = 1.5,
    ) -> Tuple[bool, Optional[str]]:
        """Protect mandatory finalization requests/tokens ahead of optional report enrichment."""
        if self.cancellation_token and self.cancellation_token():
            return False, "cancelled"
        if self.deadline_monotonic > 0.0 and self.remaining_seconds() <= min_extra_seconds:
            return False, "final_stage_time_reserved"
        with self._lock:
            if self.remaining_requests("mandatory_finalization") <= max(0, reserve_mandatory_requests):
                return False, "mandatory_final_report_request_reserved"
            if self.remaining_tokens("mandatory_finalization") <= max(512, reserve_mandatory_tokens):
                return False, "mandatory_final_report_token_reserved"
        return True, None

    def record_degradation(
        self,
        category: str,
        operation_name: str,
        detail: Optional[str] = None,
    ) -> None:
        with self._lock:
            if category and category not in self.degradation_categories:
                self.degradation_categories.append(category)
            if len(self.degradation_events) < 50:
                self.degradation_events.append({
                    "category": category,
                    "operation": operation_name,
                    "detail": (detail or "")[:240],
                })

    def admit_and_reserve(
        self,
        *,
        operation_name: str,
        prompt_chars: int,
        system_prompt_chars: int = 0,
        max_output_tokens: int = 1000,
        stage_tier: Optional[LLMStageTier] = None,
        is_retry: bool = False,
        required_reserve_seconds: float = 0.0,
    ) -> Tuple[bool, Optional[LLMRequestReservation], Optional[str]]:
        """Evaluate all execution limits and reserve capacity atomically before dispatch."""
        if self.cancellation_token and self.cancellation_token():
            with self._lock:
                self.rejected_requests += 1
                self.last_denial_reason = "cancelled"
            return False, None, "cancelled"

        rem_time = self.remaining_seconds()
        if self.deadline_monotonic > 0.0 and rem_time <= 0.0:
            with self._lock:
                self.rejected_requests += 1
                self.last_denial_reason = "deadline_exceeded"
                self.record_degradation("provider_timeout", operation_name, "Execution deadline exceeded prior to LLM dispatch.")
            return False, None, "deadline_exceeded"

        with self._lock:
            tier = stage_tier or self.current_stage_tier
            if (
                tier == "adaptive"
                and self.deadline_monotonic > 0.0
                and rem_time <= self.reserved_final_seconds + max(0.0, required_reserve_seconds)
            ):
                self.rejected_requests += 1
                self.last_denial_reason = "final_stage_time_reserved"
                self.record_degradation("resource_admission_denied", operation_name, "Remaining time reserved for final synthesis and reporting.")
                return False, None, "final_stage_time_reserved"

            if tier == "optional_enrichment" and self.deadline_monotonic > 0.0 and rem_time <= 1.5:
                self.rejected_requests += 1
                self.last_denial_reason = "final_stage_time_reserved"
                self.record_degradation("resource_admission_denied", operation_name, "Insufficient remaining time for optional report enrichment.")
                return False, None, "final_stage_time_reserved"

            est_input = estimate_tokens_from_chars(prompt_chars + system_prompt_chars)
            res_output = max(1, int(max_output_tokens or 1000))
            req_total_tokens = est_input + res_output

            if est_input > self.max_input_tokens_per_request or req_total_tokens > self.max_context_tokens_per_request:
                self.rejected_requests += 1
                self.last_denial_reason = "context_capacity_exceeded"
                self.record_degradation(
                    "context_capacity_exceeded",
                    operation_name,
                    f"Estimated request size ({est_input} input + {res_output} output) exceeded per-request limit.",
                )
                return False, None, "context_capacity_exceeded"

            if self.in_flight_requests >= self.max_concurrency:
                self.rejected_requests += 1
                self.last_denial_reason = "concurrency_limit_reached"
                self.record_degradation("resource_admission_denied", operation_name, "Active provider concurrency limit reached.")
                return False, None, "concurrency_limit_reached"

            total_req_after = self.committed_requests() + 1
            if total_req_after > self.max_requests:
                self.rejected_requests += 1
                self.last_denial_reason = "request_budget_exhausted"
                self.record_degradation("resource_admission_denied", operation_name, "Execution LLM request budget exhausted.")
                return False, None, "request_budget_exhausted"

            if tier in ("initial", "adaptive"):
                req_left_after = self.max_requests - total_req_after
                if req_left_after < self.reserved_final_requests:
                    self.rejected_requests += 1
                    self.last_denial_reason = "final_stage_request_reserved"
                    self.record_degradation(
                        "resource_admission_denied",
                        operation_name,
                        "Remaining LLM request capacity is reserved for final synthesis and reporting.",
                    )
                    return False, None, "final_stage_request_reserved"

            total_tok_after = self.committed_tokens() + req_total_tokens
            if total_tok_after > self.max_total_tokens:
                self.rejected_requests += 1
                self.last_denial_reason = "token_budget_exhausted"
                self.record_degradation("resource_admission_denied", operation_name, "Execution LLM token budget exhausted.")
                return False, None, "token_budget_exhausted"

            if tier in ("initial", "adaptive"):
                tok_left_after = self.max_total_tokens - total_tok_after
                if tok_left_after < self.reserved_final_tokens:
                    self.rejected_requests += 1
                    self.last_denial_reason = "final_stage_token_reserved"
                    self.record_degradation(
                        "resource_admission_denied",
                        operation_name,
                        "Remaining LLM token capacity is reserved for final synthesis and reporting.",
                    )
                    return False, None, "final_stage_token_reserved"

            reservation = LLMRequestReservation(
                reservation_id=f"llm_res_{uuid.uuid4().hex[:10]}",
                operation_name=operation_name,
                stage_tier=tier,
                estimated_input_tokens=est_input,
                reserved_output_tokens=res_output,
                is_retry=is_retry,
            )
            self.admitted_requests += 1
            if is_retry:
                self.retried_requests += 1
            self.outstanding_reservations += 1
            self.reserved_tokens_in_flight += req_total_tokens
            self.estimated_input_tokens_total += est_input
            self.reserved_output_tokens_total += res_output
            self.operation_counts[operation_name] = self.operation_counts.get(operation_name, 0) + 1
            self._active_reservations[reservation.reservation_id] = reservation
            return True, reservation, None

    def mark_dispatched(self, reservation: LLMRequestReservation) -> None:
        with self._lock:
            if reservation.dispatched or reservation.settled:
                return
            reservation.dispatched = True
            self.dispatched_requests += 1
            self.in_flight_requests += 1

    def settle(
        self,
        reservation: Optional[LLMRequestReservation],
        *,
        outcome: Literal["succeeded", "failed", "cancelled", "released"],
        usage: Optional[Dict[str, Any]] = None,
        error_category: Optional[str] = None,
        detail: Optional[str] = None,
    ) -> None:
        """Idempotently settle an admitted reservation, releasing unused reserve safely."""
        if reservation is None:
            return
        with self._lock:
            if reservation.settled:
                return
            reservation.settled = True
            reservation.outcome = outcome
            reservation.error_category = error_category
            self._active_reservations.pop(reservation.reservation_id, None)

            self.outstanding_reservations = max(0, self.outstanding_reservations - 1)
            if reservation.dispatched:
                self.in_flight_requests = max(0, self.in_flight_requests - 1)
            self.reserved_tokens_in_flight = max(
                0, self.reserved_tokens_in_flight - reservation.reserved_total_tokens
            )

            if outcome == "released":
                # Released before dispatch (should rarely happen; still adjust counters safely)
                return

            if outcome == "succeeded":
                self.successful_requests += 1
            elif outcome == "failed":
                self.failed_requests += 1
                if error_category:
                    self.record_degradation(error_category, reservation.operation_name, detail)
            elif outcome == "cancelled":
                self.cancelled_requests += 1

            in_tok = usage.get("input_tokens") if isinstance(usage, dict) else None
            out_tok = usage.get("output_tokens") if isinstance(usage, dict) else None
            if (
                isinstance(in_tok, int)
                and not isinstance(in_tok, bool)
                and in_tok >= 0
                and isinstance(out_tok, int)
                and not isinstance(out_tok, bool)
                and out_tok >= 0
            ):
                reservation.actual_input_tokens = in_tok
                reservation.actual_output_tokens = out_tok
                self.known_input_tokens += in_tok
                self.known_output_tokens += out_tok
                self.consumed_token_budget += (in_tok + out_tok)
            else:
                # Unknown provider usage: keep known tokens strictly separate and charge
                # a conservative estimate so failed or un-metered calls are never treated as free.
                self.unknown_usage_requests += 1
                self.usage_certain = False
                self.record_degradation(
                    "provider_usage_unknown",
                    reservation.operation_name,
                    "Provider did not report exact token usage; conservative estimate retained.",
                )
                if outcome == "succeeded":
                    charge = reservation.estimated_input_tokens + reservation.reserved_output_tokens
                elif outcome == "failed":
                    charge = reservation.estimated_input_tokens + max(1, reservation.reserved_output_tokens // 2)
                else:
                    charge = reservation.estimated_input_tokens
                self.consumed_token_budget += max(0, charge)

    def to_summary_dict(self) -> Dict[str, Any]:
        """Return a serializable, honest resource accounting summary."""
        with self._lock:
            return {
                "schema_version": 1,
                "max_requests": self.max_requests,
                "max_total_tokens": self.max_total_tokens,
                "max_concurrency": self.max_concurrency,
                "reserved_final_requests": self.reserved_final_requests,
                "reserved_final_tokens": self.reserved_final_tokens,
                "reserved_final_seconds": round(self.reserved_final_seconds, 2),
                "admitted_requests": self.admitted_requests,
                "dispatched_requests": self.dispatched_requests,
                "successful_requests": self.successful_requests,
                "failed_requests": self.failed_requests,
                "retried_requests": self.retried_requests,
                "cancelled_requests": self.cancelled_requests,
                "rejected_requests": self.rejected_requests,
                "outstanding_reservations": self.outstanding_reservations,
                "in_flight_requests": self.in_flight_requests,
                "reserved_tokens_in_flight": self.reserved_tokens_in_flight,
                "known_input_tokens": self.known_input_tokens,
                "known_output_tokens": self.known_output_tokens,
                "unknown_usage_requests": self.unknown_usage_requests,
                "estimated_input_tokens_total": self.estimated_input_tokens_total,
                "reserved_output_tokens_total": self.reserved_output_tokens_total,
                "consumed_token_budget": self.consumed_token_budget,
                "remaining_requests_total": max(0, self.max_requests - self.committed_requests()),
                "remaining_requests_adaptive": self.remaining_requests("adaptive"),
                "remaining_tokens_total": max(0, self.max_total_tokens - self.committed_tokens()),
                "remaining_tokens_adaptive": self.remaining_tokens("adaptive"),
                "remaining_seconds": round(self.remaining_seconds(), 2),
                "uncertain_in_flight_requests": self.uncertain_in_flight_requests,
                "uncertain_reserved_tokens": self.uncertain_reserved_tokens,
                "historical_checkpoint_without_accounting": self.historical_checkpoint_without_accounting,
                "usage_certain": bool(
                    self.usage_certain
                    and self.uncertain_in_flight_requests == 0
                    and self.unknown_usage_requests == 0
                    and not self.historical_checkpoint_without_accounting
                ),
                "token_estimation_basis": "conservative_char_estimate_4chars_per_token_plus_framing",
                "last_denial_reason": self.last_denial_reason,
                "degradation_categories": list(self.degradation_categories),
                "operation_counts": dict(self.operation_counts),
            }

    def to_checkpoint_snapshot(self) -> Dict[str, Any]:
        """Serialize resource state for durable checkpoint persistence."""
        return self.to_summary_dict()

    @classmethod
    def from_checkpoint_snapshot(
        cls,
        snapshot: Optional[Dict[str, Any]],
        *,
        prior_stage: Literal["evidence_ready", "knowledge_ready", "none"] = "none",
        deadline_monotonic: float = 0.0,
        total_timeout_seconds: float = 300.0,
        reserved_final_seconds: float = 10.0,
        cancellation_token: Optional[Callable[[], bool]] = None,
    ) -> "LLMResourceBudget":
        """Restore budget conservatively from checkpoint metadata or historical baseline."""
        budget = cls(
            deadline_monotonic=deadline_monotonic,
            total_timeout_seconds=total_timeout_seconds,
            reserved_final_seconds=reserved_final_seconds,
            cancellation_token=cancellation_token,
        )
        if not isinstance(snapshot, dict) or not snapshot:
            if prior_stage != "none":
                # Historical checkpoint without resource metadata: never assume zero usage.
                baseline_reqs = 2 if prior_stage == "evidence_ready" else 4
                baseline_tokens = 6_000 if prior_stage == "evidence_ready" else 14_000
                budget.historical_checkpoint_without_accounting = True
                budget.usage_certain = False
                budget.admitted_requests = min(budget.max_requests, baseline_reqs)
                budget.dispatched_requests = budget.admitted_requests
                budget.unknown_usage_requests = budget.admitted_requests
                budget.consumed_token_budget = min(budget.max_total_tokens, baseline_tokens)
                budget.record_degradation(
                    "provider_usage_unknown",
                    "checkpoint_recovery",
                    f"Historical '{prior_stage}' checkpoint lacked resource accounting; conservative prior usage applied.",
                )
            return budget

        budget.max_requests = max(0, int(snapshot.get("max_requests", budget.max_requests)))
        budget.max_total_tokens = max(0, int(snapshot.get("max_total_tokens", budget.max_total_tokens)))
        budget.max_concurrency = max(1, int(snapshot.get("max_concurrency", budget.max_concurrency)))
        budget.reserved_final_requests = max(
            0, min(budget.max_requests, int(snapshot.get("reserved_final_requests", budget.reserved_final_requests)))
        )
        budget.reserved_final_tokens = max(
            0, min(budget.max_total_tokens, int(snapshot.get("reserved_final_tokens", budget.reserved_final_tokens)))
        )
        budget.admitted_requests = max(0, int(snapshot.get("admitted_requests", 0)))
        budget.dispatched_requests = max(0, int(snapshot.get("dispatched_requests", 0)))
        budget.successful_requests = max(0, int(snapshot.get("successful_requests", 0)))
        budget.failed_requests = max(0, int(snapshot.get("failed_requests", 0)))
        budget.retried_requests = max(0, int(snapshot.get("retried_requests", 0)))
        budget.cancelled_requests = max(0, int(snapshot.get("cancelled_requests", 0)))
        budget.rejected_requests = max(0, int(snapshot.get("rejected_requests", 0)))
        budget.known_input_tokens = max(0, int(snapshot.get("known_input_tokens", 0)))
        budget.known_output_tokens = max(0, int(snapshot.get("known_output_tokens", 0)))
        budget.unknown_usage_requests = max(0, int(snapshot.get("unknown_usage_requests", 0)))
        budget.estimated_input_tokens_total = max(0, int(snapshot.get("estimated_input_tokens_total", 0)))
        budget.reserved_output_tokens_total = max(0, int(snapshot.get("reserved_output_tokens_total", 0)))
        budget.consumed_token_budget = max(0, int(snapshot.get("consumed_token_budget", 0)))
        budget.historical_checkpoint_without_accounting = bool(
            snapshot.get("historical_checkpoint_without_accounting", False)
        )
        budget.last_denial_reason = snapshot.get("last_denial_reason")
        budget.degradation_categories = [
            str(item) for item in (snapshot.get("degradation_categories") or []) if str(item)
        ]
        op_counts = snapshot.get("operation_counts")
        if isinstance(op_counts, dict):
            budget.operation_counts = {str(k): max(0, int(v)) for k, v in op_counts.items()}

        # Any reservation still outstanding/in-flight at checkpoint time has uncertain
        # completion/usage and must be treated conservatively on recovery.
        prior_uncertain_reqs = max(0, int(snapshot.get("uncertain_in_flight_requests", 0)))
        prior_outstanding = max(0, int(snapshot.get("outstanding_reservations", 0)))
        prior_in_flight = max(0, int(snapshot.get("in_flight_requests", 0)))
        extra_uncertain_reqs = max(prior_outstanding, prior_in_flight)
        prior_uncertain_toks = max(0, int(snapshot.get("uncertain_reserved_tokens", 0)))
        extra_uncertain_toks = max(0, int(snapshot.get("reserved_tokens_in_flight", 0)))

        budget.uncertain_in_flight_requests = prior_uncertain_reqs + extra_uncertain_reqs
        budget.uncertain_reserved_tokens = prior_uncertain_toks + extra_uncertain_toks
        budget.usage_certain = bool(
            snapshot.get("usage_certain", True)
            and budget.uncertain_in_flight_requests == 0
            and budget.unknown_usage_requests == 0
            and not budget.historical_checkpoint_without_accounting
        )
        if extra_uncertain_reqs > 0 or extra_uncertain_toks > 0:
            budget.usage_certain = False
            budget.record_degradation(
                "provider_usage_unknown",
                "checkpoint_recovery",
                f"Recovered {extra_uncertain_reqs} in-flight reservation(s) with uncertain provider usage.",
            )
        return budget


def record_provider_degradation(
    provider: Any,
    category: str,
    operation_name: str,
    detail: Optional[str] = None,
) -> None:
    """Safely record provider degradation only when provider is governed by an LLMResourceBudget."""
    if isinstance(provider, GovernedLLMProvider):
        provider.budget.record_degradation(category, operation_name, detail)


def _extract_provider_usage(provider: Any) -> Optional[Dict[str, Any]]:
    getter = getattr(provider, "get_last_usage", None)
    if callable(getter):
        try:
            usage = getter()
            if isinstance(usage, dict):
                return usage
        except Exception:
            return None
    raw_usage = getattr(provider, "last_usage", None)
    return raw_usage if isinstance(raw_usage, dict) else None


def _classify_provider_exception(exc: Exception) -> str:
    if isinstance(exc, ProviderAuthenticationError):
        return "authentication_failure"
    if isinstance(exc, ProviderQuotaError):
        return "quota_exhaustion"
    if isinstance(exc, ProviderRateLimitError):
        return "quota_exhaustion"
    if isinstance(exc, (ProviderTimeoutError, TimeoutError)):
        return "provider_timeout"
    if isinstance(exc, (ProviderConnectionError, ProviderConfigurationError)):
        return "provider_unavailable"
    return "provider_unavailable"


def _is_transient_retryable(exc: Exception) -> bool:
    return isinstance(exc, (ProviderTimeoutError, ProviderRateLimitError, ProviderConnectionError))


class GovernedLLMProvider:
    """Transparent execution-governed proxy around an existing AXIOM LLM provider."""

    def __init__(
        self,
        provider: Any,
        budget: LLMResourceBudget,
        *,
        operation_name: str = "llm_generate",
        stage_tier: Optional[LLMStageTier] = None,
        max_retries: Optional[int] = None,
    ) -> None:
        self.underlying_provider = provider
        self.budget = budget
        self.default_operation_name = operation_name
        self.fixed_stage_tier = stage_tier
        self._explicit_max_retries = max_retries

    @property
    def is_configured(self) -> bool:
        return bool(getattr(self.underlying_provider, "is_configured", False))

    @property
    def model(self) -> str:
        return str(getattr(self.underlying_provider, "model", "gpt-4o-mini"))

    @property
    def timeout(self) -> float:
        return float(getattr(self.underlying_provider, "timeout", 60.0))

    @property
    def max_retries(self) -> int:
        if self._explicit_max_retries is not None:
            return max(0, int(self._explicit_max_retries))
        return max(0, int(getattr(self.underlying_provider, "max_retries", 0) or 0))

    def __getattr__(self, name: str) -> Any:
        return getattr(self.underlying_provider, name)

    def _raise_for_denial(self, reason: str, tier: str, operation_name: str) -> None:
        if reason == "cancelled":
            raise OrchestratorCancellationError(f"Execution cancelled before '{operation_name}' provider dispatch.")
        if reason == "deadline_exceeded":
            raise OrchestratorTimeoutError(f"Execution deadline exceeded before '{operation_name}' provider dispatch.")
        raise LLMAdmissionDeniedError(
            reason,
            f"LLM request '{operation_name}' denied by resource admission ({reason}).",
            stage_tier=tier,
            operation_name=operation_name,
        )

    def _effective_single_attempt_provider(self) -> Tuple[Any, Optional[int]]:
        """Ensure underlying provider avoids hidden SDK retries without racy attribute mutation when possible."""
        return self.underlying_provider, None

    def _supports_per_call_retries(self, fn: Any) -> bool:
        try:
            sig = inspect.signature(fn)
            return "max_retries" in sig.parameters
        except (TypeError, ValueError):
            return False

    def _restore_underlying_retries(self, orig_retries: Optional[int]) -> None:
        if orig_retries is not None:
            try:
                self.underlying_provider.max_retries = orig_retries
            except Exception:
                pass

    def generate_text(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        max_tokens: int = 1000,
        model: Optional[str] = None,
        temperature: Optional[float] = None,
        *,
        operation_name: Optional[str] = None,
        stage_tier: Optional[LLMStageTier] = None,
    ) -> str:
        op = operation_name or self.default_operation_name
        tier = stage_tier or self.fixed_stage_tier or self.budget.current_stage_tier
        retries_allowed = self.max_retries
        last_exc: Optional[Exception] = None

        for attempt in range(retries_allowed + 1):
            ok, reservation, reason = self.budget.admit_and_reserve(
                operation_name=op,
                prompt_chars=len(prompt or ""),
                system_prompt_chars=len(system_prompt or ""),
                max_output_tokens=max_tokens,
                stage_tier=tier,
                is_retry=(attempt > 0),
            )
            if not ok or reservation is None:
                self._raise_for_denial(reason or "resource_admission_denied", tier, op)

            self.budget.mark_dispatched(reservation)
            underlying, orig_retries = self._effective_single_attempt_provider()
            try:
                kwargs: Dict[str, Any] = {
                    "prompt": prompt,
                    "system_prompt": system_prompt,
                    "max_tokens": max_tokens,
                }
                if model is not None:
                    kwargs["model"] = model
                if temperature is not None:
                    kwargs["temperature"] = temperature
                if self._supports_per_call_retries(underlying.generate_text):
                    kwargs["max_retries"] = 0
                text = underlying.generate_text(**kwargs)
                usage = _extract_provider_usage(underlying)
                self.budget.settle(reservation, outcome="succeeded", usage=usage)
                return text
            except OrchestratorCancellationError:
                self.budget.settle(reservation, outcome="cancelled")
                raise
            except Exception as exc:
                if self.budget.cancellation_token and self.budget.cancellation_token():
                    self.budget.settle(reservation, outcome="cancelled")
                    raise OrchestratorCancellationError(f"Execution cancelled during '{op}'.") from exc
                cat = _classify_provider_exception(exc)
                self.budget.settle(reservation, outcome="failed", error_category=cat, detail=str(exc))
                last_exc = exc
                if attempt < retries_allowed and _is_transient_retryable(exc):
                    continue
                raise
            finally:
                self._restore_underlying_retries(orig_retries)

        assert last_exc is not None
        raise last_exc

    async def generate_text_async(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        max_tokens: int = 1000,
        model: Optional[str] = None,
        temperature: Optional[float] = None,
        *,
        operation_name: Optional[str] = None,
        stage_tier: Optional[LLMStageTier] = None,
    ) -> str:
        op = operation_name or self.default_operation_name
        tier = stage_tier or self.fixed_stage_tier or self.budget.current_stage_tier
        retries_allowed = self.max_retries
        last_exc: Optional[Exception] = None

        for attempt in range(retries_allowed + 1):
            ok, reservation, reason = self.budget.admit_and_reserve(
                operation_name=op,
                prompt_chars=len(prompt or ""),
                system_prompt_chars=len(system_prompt or ""),
                max_output_tokens=max_tokens,
                stage_tier=tier,
                is_retry=(attempt > 0),
            )
            if not ok or reservation is None:
                self._raise_for_denial(reason or "resource_admission_denied", tier, op)

            self.budget.mark_dispatched(reservation)
            underlying, orig_retries = self._effective_single_attempt_provider()
            try:
                kwargs: Dict[str, Any] = {
                    "prompt": prompt,
                    "system_prompt": system_prompt,
                    "max_tokens": max_tokens,
                }
                if model is not None:
                    kwargs["model"] = model
                if temperature is not None:
                    kwargs["temperature"] = temperature
                if hasattr(underlying, "generate_text_async"):
                    if self._supports_per_call_retries(underlying.generate_text_async):
                        kwargs["max_retries"] = 0
                    text = await underlying.generate_text_async(**kwargs)
                else:
                    if self._supports_per_call_retries(underlying.generate_text):
                        kwargs["max_retries"] = 0
                    text = underlying.generate_text(**kwargs)
                usage = _extract_provider_usage(underlying)
                self.budget.settle(reservation, outcome="succeeded", usage=usage)
                return text
            except OrchestratorCancellationError:
                self.budget.settle(reservation, outcome="cancelled")
                raise
            except Exception as exc:
                if self.budget.cancellation_token and self.budget.cancellation_token():
                    self.budget.settle(reservation, outcome="cancelled")
                    raise OrchestratorCancellationError(f"Execution cancelled during '{op}'.") from exc
                cat = _classify_provider_exception(exc)
                self.budget.settle(reservation, outcome="failed", error_category=cat, detail=str(exc))
                last_exc = exc
                if attempt < retries_allowed and _is_transient_retryable(exc):
                    continue
                raise
            finally:
                self._restore_underlying_retries(orig_retries)

        assert last_exc is not None
        raise last_exc
