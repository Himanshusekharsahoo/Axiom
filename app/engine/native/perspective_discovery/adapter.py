"""Explicit Provider Adapter for AXIOM Native Perspective Discovery.

Adapts AXIOM language model providers (e.g. OpenAIProvider) to structured perspective
generation with robust timeout enforcement, strict JSON validation, secret masking,
and bidirectional sync/async execution support.
"""

import asyncio
import json
import logging
import re
from typing import Any, Dict, List, Optional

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
from app.engine.native.orchestrator.resource_budget import record_provider_degradation
from app.engine.native.perspective_discovery.models import (
    DomainProfile,
    EpistemicStance,
    EvidenceType,
    PerspectiveDiscoveryProviderError,
    PerspectiveDiscoveryTimeoutError,
    PerspectiveItem,
    PerspectiveProvenanceItem,
)
from app.engine.native.topic_utils import build_prompt_topic_brief

logger = logging.getLogger("axiom.engine.perspective_discovery.adapter")

_API_KEY_PATTERNS = [
    re.compile(r"sk-[a-zA-Z0-9_-]{15,}"),
    re.compile(r"tvly-[a-zA-Z0-9_-]{15,}"),
]


def sanitize_secret(text: Any) -> str:
    """Scrub raw API keys and secrets from strings and log representations."""
    if not text:
        return ""
    sanitized = str(text)
    for pattern in _API_KEY_PATTERNS:
        sanitized = pattern.sub("[REDACTED_API_KEY]", sanitized)
    return sanitized


class PerspectiveProviderAdapter:
    """Explicit provider adapter adhering strictly to AXIOM's provider interface."""

    def __init__(
        self,
        provider: Optional[Any] = None,
        default_timeout: float = 30.0,
        model_name: Optional[str] = None,
    ) -> None:
        """Initialize adapter with an AXIOM-compatible provider instance.

        Args:
            provider: LLM provider instance (e.g. OpenAIProvider).
            default_timeout: Default timeout in seconds for requests.
            model_name: Explicit model identifier override.
        """
        self.provider = provider
        self.default_timeout = default_timeout
        self._model_name = model_name

    @property
    def model_name(self) -> str:
        """Resolve current model identifier."""
        if self._model_name:
            return self._model_name
        if self.provider and hasattr(self.provider, "model"):
            return str(self.provider.model)
        return "axiom-native-default"

    @property
    def is_configured(self) -> bool:
        """Check whether underlying provider is initialized and configured."""
        if self.provider is None:
            return False
        if hasattr(self.provider, "is_configured"):
            return bool(self.provider.is_configured)
        return True

    def _build_system_prompt(self, domain_profile: DomainProfile) -> str:
        dimensions_list = "\n".join(f"- {d}" for d in domain_profile.research_dimensions)
        return (
            "You are an expert research strategist and perspective analyst for AXIOM AI.\n"
            f"The research domain has been classified as '{domain_profile.domain.value}'.\n"
            f"Relevant research dimensions include:\n{dimensions_list}\n\n"
            "Your mandate is to formulate distinct investigative perspectives for the topic.\n"
            "Each perspective MUST adopt one of the following epistemic stances:\n"
            "- 'analytical': Architectural breakdown, quantitative mechanics, metrics.\n"
            "- 'skeptical': Failure modes, adversarial risks, bias, counter-evidence.\n"
            "- 'strategic': Ecosystem adoption, policy constraints, macro dynamics.\n"
            "- 'practitioner': Operational feasibility, real-world deployment, maintenance.\n"
            "- 'empirical': Observational validation, statistical power, experiment design.\n"
            "- 'theoretical': Foundational principles, conceptual models, formal theory.\n\n"
            "OUTPUT FORMAT:\n"
            "Return ONLY a strictly valid JSON array of perspective objects adhering to this schema:\n"
            "[\n"
            "  {\n"
            '    "role_name": "Title of the perspective / role (2-120 chars)",\n'
            '    "role_description": "Detailed investigative mandate (10-1000 chars)",\n'
            '    "epistemic_stance": "analytical|skeptical|strategic|practitioner|empirical|theoretical",\n'
            '    "core_investigative_questions": ["Question 1", "Question 2"],\n'
            '    "suggested_search_keywords": ["keyword1", "keyword2"]\n'
            "  }\n"
            "]\n"
            "Do NOT include markdown fences, backticks, or any conversational preamble."
        )

    def _build_user_prompt(
        self, topic: str, num_candidates: int, research_context: Optional[str] = None
    ) -> str:
        topic_brief = build_prompt_topic_brief(topic)
        return (
            f"Topic of investigation: {topic_brief}\n"
            f"Objective-linked research context:\n{(research_context or 'No separately parsed context; use the original topic only.')[:4000]}\n"
            f"Please generate {num_candidates} diverse candidate perspectives covering analytical, "
            "skeptical, strategic, and practitioner viewpoints. Return valid JSON only."
        )

    def _parse_and_validate_response(
        self,
        raw_text: str,
        topic: str,
    ) -> List[PerspectiveItem]:
        """Safely parse model text into validated PerspectiveItem models."""
        if not raw_text or not raw_text.strip():
            raise PerspectiveDiscoveryProviderError("Provider returned an empty response.")

        cleaned = raw_text.strip()

        # Strip markdown fences if present
        if cleaned.startswith("```"):
            lines = cleaned.split("\n")
            if lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            cleaned = "\n".join(lines).strip()

        try:
            data = json.loads(cleaned)
        except json.JSONDecodeError:
            # Fallback regex extraction of outer JSON array
            array_match = re.search(r"\[\s*\{.*\}\s*\]", cleaned, re.DOTALL)
            if array_match:
                try:
                    data = json.loads(array_match.group(0))
                except json.JSONDecodeError as exc:
                    raise PerspectiveDiscoveryProviderError(
                        f"Malformed model response: failed to parse extracted JSON array. "
                        f"Details: {sanitize_secret(str(exc))}"
                    ) from exc
            else:
                raise PerspectiveDiscoveryProviderError(
                    "Malformed model response: response could not be parsed as a JSON array."
                )

        if not isinstance(data, list):
            raise PerspectiveDiscoveryProviderError(
                f"Malformed model response: expected JSON array, received {type(data).__name__}."
            )

        if not data:
            raise PerspectiveDiscoveryProviderError(
                "Malformed model response: received empty perspective array."
            )

        candidates: List[PerspectiveItem] = []
        parsing_errors: List[str] = []

        for idx, item in enumerate(data):
            if not isinstance(item, dict):
                parsing_errors.append(f"Item {idx} is not a dictionary.")
                continue

            try:
                # Normalize stance
                raw_stance = str(item.get("epistemic_stance", "analytical")).lower().strip()
                try:
                    stance = EpistemicStance(raw_stance)
                except ValueError:
                    stance = EpistemicStance.ANALYTICAL

                provenance = PerspectiveProvenanceItem(
                    source="llm_generation",
                    generator_id="axiom_native_perspective_v1",
                    model_id=self.model_name,
                    is_synthetic=False,
                    evidence_type=EvidenceType.GENERATED_HYPOTHESIS,
                    notes="Generated by upstream LLM via AXIOM provider adapter. Exploratory hypothesis.",
                )

                candidate = PerspectiveItem(
                    role_name=item.get("role_name", ""),
                    role_description=item.get("role_description", ""),
                    epistemic_stance=stance,
                    core_investigative_questions=item.get("core_investigative_questions", []),
                    suggested_search_keywords=item.get("suggested_search_keywords", []),
                    provenance=provenance,
                    confidence_score=0.85,
                    is_hypothesis=True,
                )
                candidates.append(candidate)
            except Exception as item_err:
                parsing_errors.append(f"Item {idx} failed validation: {sanitize_secret(str(item_err))}")

        if not candidates:
            err_summary = "; ".join(parsing_errors[:3])
            raise PerspectiveDiscoveryProviderError(
                f"Malformed model response: all candidate items failed validation ({err_summary})."
            )

        return candidates

    def generate_candidates(
        self,
        topic: str,
        domain_profile: DomainProfile,
        num_candidates: int = 5,
        timeout: Optional[float] = None,
        research_context: Optional[str] = None,
    ) -> List[PerspectiveItem]:
        """Synchronously generate and validate candidate perspectives using existing provider methods."""
        if not self.is_configured:
            raise PerspectiveDiscoveryProviderError(
                "LLM provider is not configured. An API key must be supplied in environment or settings."
            )

        effective_timeout = timeout or self.default_timeout
        system_prompt = self._build_system_prompt(domain_profile)
        user_prompt = self._build_user_prompt(topic, num_candidates, research_context)

        try:
            if hasattr(self.provider, "generate_text"):
                raw_output = self.provider.generate_text(
                    prompt=user_prompt,
                    system_prompt=system_prompt,
                    max_tokens=2000,
                )
            else:
                raise PerspectiveDiscoveryProviderError(
                    "Provider does not implement verified 'generate_text' method."
                )

            return self._parse_and_validate_response(raw_output, topic)

        except (OrchestratorCancellationError, OrchestratorTimeoutError):
            raise
        except (ProviderTimeoutError, TimeoutError) as exc:
            raise PerspectiveDiscoveryTimeoutError(
                f"Provider timed out after {effective_timeout}s: {sanitize_secret(str(exc))}"
            ) from exc
        except (
            ProviderAuthenticationError,
            ProviderQuotaError,
            ProviderRateLimitError,
            ProviderConnectionError,
            ProviderConfigurationError,
            ProviderError,
        ) as exc:
            raise PerspectiveDiscoveryProviderError(
                f"Provider failed ({type(exc).__name__}): {sanitize_secret(str(exc))}"
            ) from exc
        except PerspectiveDiscoveryProviderError as exc:
            record_provider_degradation(self.provider, "invalid_provider_response", "perspective_discovery", str(exc))
            raise
        except Exception as exc:
            raise PerspectiveDiscoveryProviderError(
                f"Unexpected provider adapter error: {sanitize_secret(str(exc))}"
            ) from exc

    async def generate_candidates_async(
        self,
        topic: str,
        domain_profile: DomainProfile,
        num_candidates: int = 5,
        timeout: Optional[float] = None,
        research_context: Optional[str] = None,
    ) -> List[PerspectiveItem]:
        """Asynchronously generate and validate candidate perspectives with explicit timeout."""
        if not self.is_configured:
            raise PerspectiveDiscoveryProviderError(
                "LLM provider is not configured. An API key must be supplied in environment or settings."
            )

        effective_timeout = timeout or self.default_timeout
        system_prompt = self._build_system_prompt(domain_profile)
        user_prompt = self._build_user_prompt(topic, num_candidates, research_context)

        try:
            if hasattr(self.provider, "generate_text_async"):
                coro = self.provider.generate_text_async(
                    prompt=user_prompt,
                    system_prompt=system_prompt,
                    max_tokens=2000,
                )
                raw_output = await asyncio.wait_for(coro, timeout=effective_timeout)
            elif hasattr(self.provider, "generate_text"):
                # If provider only supports sync, execute in worker thread to prevent loop blocking
                raw_output = await asyncio.to_thread(
                    self.provider.generate_text,
                    prompt=user_prompt,
                    system_prompt=system_prompt,
                    max_tokens=2000,
                )
            else:
                raise PerspectiveDiscoveryProviderError(
                    "Provider does not implement verified 'generate_text_async' or 'generate_text' methods."
                )

            return self._parse_and_validate_response(raw_output, topic)

        except (asyncio.TimeoutError, ProviderTimeoutError, TimeoutError) as exc:
            raise PerspectiveDiscoveryTimeoutError(
                f"Provider timed out after {effective_timeout}s: {sanitize_secret(str(exc))}"
            ) from exc
        except (
            ProviderAuthenticationError,
            ProviderQuotaError,
            ProviderRateLimitError,
            ProviderConnectionError,
            ProviderConfigurationError,
            ProviderError,
        ) as exc:
            raise PerspectiveDiscoveryProviderError(
                f"Provider failed ({type(exc).__name__}): {sanitize_secret(str(exc))}"
            ) from exc
        except PerspectiveDiscoveryProviderError as exc:
            record_provider_degradation(self.provider, "invalid_provider_response", "perspective_discovery", str(exc))
            raise
        except Exception as exc:
            raise PerspectiveDiscoveryProviderError(
                f"Unexpected async provider adapter error: {sanitize_secret(str(exc))}"
            ) from exc
