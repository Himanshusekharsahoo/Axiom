"""Engine Coordinator for AXIOM Native Perspective Discovery.

Orchestrates end-to-end perspective discovery pipelines across:
1. Deterministic heuristic domain classification.
2. Structured perspective synthesis (LLM-driven with heuristic fallback).
3. Diversity-maximizing MMR candidate selection with redundancy filtering.
4. Full audit provenance tracking.

Provides clean sync (discover_sync) and async (discover_async) interfaces with explicit
timeout controls, error propagation, and cancellation token support.
Never creates nested event loops or unmanaged threads.
"""

import asyncio
import logging
import time
from typing import Callable, Optional

from app.engine.native.perspective_discovery.adapter import PerspectiveProviderAdapter
from app.engine.native.perspective_discovery.diversity_scorer import DiversityScorer
from app.engine.native.perspective_discovery.domain_analyzer import DomainAnalyzer
from app.engine.native.perspective_discovery.models import (
    DomainProfile,
    PerspectiveDiscoveryCancelledError,
    PerspectiveDiscoveryError,
    PerspectiveDiscoveryTimeoutError,
    PerspectiveDiscoveryValidationError,
    PerspectiveSet,
)
from app.engine.native.perspective_discovery.synthesizer import PerspectiveSynthesizer

logger = logging.getLogger("axiom.engine.perspective_discovery.engine")


class NativePerspectiveDiscoveryEngine:
    """Production-grade coordinator for native perspective discovery."""

    def __init__(
        self,
        domain_analyzer: Optional[DomainAnalyzer] = None,
        synthesizer: Optional[PerspectiveSynthesizer] = None,
        diversity_scorer: Optional[DiversityScorer] = None,
        provider_adapter: Optional[PerspectiveProviderAdapter] = None,
        default_timeout: float = 30.0,
        candidate_oversampling_factor: int = 2,
    ) -> None:
        """Initialize engine components.

        Args:
            domain_analyzer: DomainAnalyzer instance or None for default.
            synthesizer: PerspectiveSynthesizer instance or None.
            diversity_scorer: DiversityScorer instance or None for default.
            provider_adapter: Optional PerspectiveProviderAdapter if constructing synthesizer.
            default_timeout: Default timeout in seconds for complete discovery run.
            candidate_oversampling_factor: Multiple of target perspectives to synthesize before MMR.
        """
        self.domain_analyzer = domain_analyzer or DomainAnalyzer()
        self.diversity_scorer = diversity_scorer or DiversityScorer()
        self.default_timeout = default_timeout
        self.candidate_oversampling_factor = candidate_oversampling_factor

        if synthesizer is not None:
            self.synthesizer = synthesizer
        else:
            self.synthesizer = PerspectiveSynthesizer(adapter=provider_adapter)

    def _validate_inputs(self, topic: str, max_perspectives: int) -> str:
        if not topic or not isinstance(topic, str) or not topic.strip():
            raise PerspectiveDiscoveryValidationError(
                "Topic cannot be empty or whitespace only for perspective discovery."
            )
        if max_perspectives < 1:
            raise PerspectiveDiscoveryValidationError(
                f"max_perspectives must be at least 1, received {max_perspectives}."
            )
        return topic.strip()

    def _check_cancellation(self, cancellation_token: Optional[Callable[[], bool]]) -> None:
        if cancellation_token and cancellation_token():
            raise PerspectiveDiscoveryCancelledError(
                "Perspective discovery execution was cancelled via cancellation token."
            )

    def discover_sync(
        self,
        topic: str,
        max_perspectives: int = 4,
        cancellation_token: Optional[Callable[[], bool]] = None,
        timeout: Optional[float] = None,
        research_context: Optional[str] = None,
        domain_profile: Optional[DomainProfile] = None,
    ) -> PerspectiveSet:
        """Synchronously execute perspective discovery pipeline.

        Strictly avoids creating nested event loops or unmanaged threads.

        Args:
            topic: Research subject or query string.
            max_perspectives: Maximum number of diverse perspectives to select.
            cancellation_token: Optional callable returning True if execution should abort.
            timeout: Maximum allowed execution time in seconds.

        Returns:
            PerspectiveSet containing domain profile, selected perspectives, and metadata.

        Raises:
            PerspectiveDiscoveryValidationError: Invalid input topic or count.
            PerspectiveDiscoveryTimeoutError: Discovery exceeded timeout limit.
            PerspectiveDiscoveryCancelledError: Operation was aborted via token.
            PerspectiveDiscoveryProviderError: Upstream provider failure.
        """
        clean_topic = self._validate_inputs(topic, max_perspectives)
        self._check_cancellation(cancellation_token)

        start_time = time.monotonic()
        effective_timeout = timeout if timeout is not None else self.default_timeout

        def _check_timeout() -> None:
            elapsed = time.monotonic() - start_time
            if effective_timeout <= 0.0 or elapsed >= effective_timeout:
                raise PerspectiveDiscoveryTimeoutError(
                    f"Perspective discovery timed out after {effective_timeout:.4f}s (elapsed: {elapsed:.4f}s)."
                )

        _check_timeout()

        # Stage 1: Heuristic Domain Classification
        logger.debug("Executing domain analysis for topic: %s", clean_topic)
        domain_profile = domain_profile or self.domain_analyzer.analyze(clean_topic)

        self._check_cancellation(cancellation_token)
        _check_timeout()

        # Stage 2: Perspective Candidate Synthesis
        target_candidates = max(max_perspectives * self.candidate_oversampling_factor, 6)
        remaining_timeout = max(0.1, effective_timeout - (time.monotonic() - start_time))

        logger.debug(
            "Synthesizing %d candidate perspectives for topic '%s' in domain '%s'",
            target_candidates,
            clean_topic,
            domain_profile.domain.value,
        )

        candidates = self.synthesizer.generate_candidates(
            topic=clean_topic,
            domain_profile=domain_profile,
            target_count=target_candidates,
            research_context=research_context,
        )

        self._check_cancellation(cancellation_token)
        _check_timeout()

        # Stage 3: Diversity-Maximizing MMR Selection
        logger.debug(
            "Selecting %d diverse perspectives from %d candidates via MMR",
            max_perspectives,
            len(candidates),
        )

        selected_perspectives, metadata = self.diversity_scorer.select_perspectives(
            candidates=candidates,
            target_count=max_perspectives,
        )

        self._check_cancellation(cancellation_token)
        _check_timeout()

        # Stage 4: Assembly of PerspectiveSet
        return PerspectiveSet(
            topic=clean_topic,
            domain_profile=domain_profile,
            perspectives=selected_perspectives,
            total_candidates_considered=len(candidates),
            selection_strategy="mmr",
            redundancy_threshold_used=self.diversity_scorer.redundancy_threshold,
            similarity_method_used=metadata.get("method", "lexical"),
            diversity_score=metadata.get("diversity_score"),
        )

    async def discover_async(
        self,
        topic: str,
        max_perspectives: int = 4,
        cancellation_token: Optional[Callable[[], bool]] = None,
        timeout: Optional[float] = None,
        research_context: Optional[str] = None,
        domain_profile: Optional[DomainProfile] = None,
    ) -> PerspectiveSet:
        """Asynchronously execute perspective discovery pipeline with native async support.

        Args:
            topic: Research subject or query string.
            max_perspectives: Maximum number of diverse perspectives to select.
            cancellation_token: Optional callable returning True if execution should abort.
            timeout: Maximum allowed execution time in seconds.

        Returns:
            PerspectiveSet containing domain profile, selected perspectives, and metadata.
        """
        clean_topic = self._validate_inputs(topic, max_perspectives)
        self._check_cancellation(cancellation_token)

        start_time = time.monotonic()
        effective_timeout = timeout if timeout is not None else self.default_timeout

        def _check_timeout() -> None:
            elapsed = time.monotonic() - start_time
            if effective_timeout <= 0.0 or elapsed >= effective_timeout:
                raise PerspectiveDiscoveryTimeoutError(
                    f"Async perspective discovery timed out after {effective_timeout:.4f}s."
                )

        _check_timeout()

        # Stage 1: Domain Analysis (deterministic and CPU-light)
        domain_profile = domain_profile or self.domain_analyzer.analyze(clean_topic)

        self._check_cancellation(cancellation_token)
        _check_timeout()

        # Stage 2: Async Perspective Candidate Synthesis
        target_candidates = max(max_perspectives * self.candidate_oversampling_factor, 6)
        remaining_timeout = max(0.1, effective_timeout - (time.monotonic() - start_time))

        try:
            candidates = await asyncio.wait_for(
                self.synthesizer.generate_candidates_async(
                    topic=clean_topic,
                    domain_profile=domain_profile,
                    target_count=target_candidates,
                    research_context=research_context,
                ),
                timeout=remaining_timeout,
            )
        except asyncio.TimeoutError as exc:
            raise PerspectiveDiscoveryTimeoutError(
                f"Async candidate synthesis timed out after {remaining_timeout:.1f}s."
            ) from exc

        self._check_cancellation(cancellation_token)
        _check_timeout()

        # Stage 3: Diversity-Maximizing MMR Selection
        selected_perspectives, metadata = self.diversity_scorer.select_perspectives(
            candidates=candidates,
            target_count=max_perspectives,
        )

        self._check_cancellation(cancellation_token)
        _check_timeout()

        return PerspectiveSet(
            topic=clean_topic,
            domain_profile=domain_profile,
            perspectives=selected_perspectives,
            total_candidates_considered=len(candidates),
            selection_strategy="mmr",
            redundancy_threshold_used=self.diversity_scorer.redundancy_threshold,
            similarity_method_used=metadata.get("method", "lexical"),
            diversity_score=metadata.get("diversity_score"),
        )
