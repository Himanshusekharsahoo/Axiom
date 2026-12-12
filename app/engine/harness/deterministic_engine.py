"""AXIOM Offline Deterministic Research Engine.

Explicitly test-only research engine implementation adhering to the AXIOM engine
contract and result structure. Used for hermetic, deterministic backend integration testing
without external network or paid LLM/search API dependencies.
"""

import logging
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Union

from app.engine.contracts import (
    EngineExecutionError,
    EngineStateError,
    EngineType,
    EngineValidationError,
    ResearchEvent,
    ResearchRequest,
    ResearchResult,
    ResearchStatus,
)

logger = logging.getLogger("axiom.engine.harness.deterministic_engine")


class DeterministicCoStormSession:
    """Offline, deterministic collaborative research session for testing."""

    def __init__(
        self,
        request: ResearchRequest,
        output_dir: str,
        on_event: Optional[Callable[[ResearchEvent], None]] = None,
    ):
        self.request = request
        self.output_dir = output_dir
        self.on_event = on_event
        self._is_warm_started = False
        self._is_completed = False
        self._is_closed = False
        self._created_at = time.time()

    @property
    def is_warm_started(self) -> bool:
        return self._is_warm_started

    @property
    def is_completed(self) -> bool:
        return self._is_completed

    @property
    def is_closed(self) -> bool:
        return self._is_closed

    def warm_start(self) -> None:
        if self._is_closed:
            raise EngineStateError("Cannot warm start a closed session.")
        if self._is_completed:
            raise EngineStateError("Cannot warm start a completed session.")
        self._is_warm_started = True

    def get_result(self) -> ResearchResult:
        engine = DeterministicResearchEngine(base_output_dir=self.output_dir)
        res = engine.execute(self.request, self.on_event)
        self._is_completed = True
        return res

    finish = get_result

    def close(self) -> None:
        self._is_closed = True


class DeterministicResearchEngine:
    """Offline, deterministic research engine adhering strictly to the AXIOM engine contract.

    Emits realistic progress events, generates structured outlines, citations,
    and reports without external API dependencies.

    STRICTLY TEST-ONLY: Never to be used in production environments.
    """

    def __init__(self, base_output_dir: Optional[str] = None):
        self.base_output_dir = os.path.abspath(base_output_dir or "./runtime/test_jobs")

    def execute(
        self,
        request: ResearchRequest,
        on_event: Optional[Callable[[ResearchEvent], None]] = None,
    ) -> ResearchResult:
        """Execute deterministic research synchronously with event emission."""
        request.validate()
        start_time = time.time()

        def _emit(event_type: str, stage: str, message: str, payload: Optional[Dict[str, Any]] = None):
            if on_event:
                on_event(
                    ResearchEvent(
                        event_type=event_type,
                        stage=stage,
                        message=message,
                        timestamp=time.time(),
                        payload=payload or {},
                    )
                )

        _emit(
            event_type="RESEARCH_STARTED",
            stage="initialization",
            message=f"Starting deterministic research on topic '{request.topic}' using engine '{request.engine_type.value}'.",
            payload={"topic": request.topic, "engine_type": request.engine_type.value},
        )

        # Check for simulated failure trigger
        if "__SIMULATE_FAILURE__" in request.topic or getattr(request, "simulate_failure", False):
            _emit(
                event_type="RESEARCH_FAILED",
                stage="failure",
                message=f"Simulated execution failure for topic '{request.topic}'",
                payload={"error": "Simulated engine execution error"},
            )
            raise EngineExecutionError(f"Simulated research execution failure for topic '{request.topic}'")

        # Stage 1: Research / Source Discovery
        _emit(
            event_type="RESEARCH_STAGE_STARTED",
            stage="research",
            message=f"Collecting and analyzing source information for '{request.topic}'...",
        )

        clean_topic = request.topic.strip()
        ref_slug = clean_topic.lower().replace(" ", "-")[:30]
        ref_1_url = f"https://arxiv.org/abs/deterministic-{ref_slug}-1"
        ref_2_url = f"https://doi.org/10.1000/deterministic-{ref_slug}-2"

        _emit(
            event_type="SOURCE_DISCOVERED",
            stage="research",
            message=f"Discovered foundational reference: Overview of {clean_topic}",
            payload={"url": ref_1_url, "title": f"Foundational Principles of {clean_topic}"},
        )

        _emit(
            event_type="SOURCE_DISCOVERED",
            stage="research",
            message=f"Discovered comparative study for: {clean_topic}",
            payload={"url": ref_2_url, "title": f"Empirical Benchmarking in {clean_topic}"},
        )

        _emit(
            event_type="RESEARCH_STAGE_COMPLETED",
            stage="research",
            message="Information collection and perspective synthesis completed.",
        )

        # Stage 2: Outline Generation
        _emit(
            event_type="RESEARCH_STAGE_STARTED",
            stage="outline",
            message=f"Synthesizing hierarchical outline for '{clean_topic}'...",
        )
        outline_dict = {
            "title": f"Comprehensive Research: {clean_topic}",
            "sections": [
                "Executive Summary",
                "Methodological Foundations",
                "Comparative Analysis & Evidence",
                "Synthesized Findings",
                "References",
            ],
        }
        outline_str = (
            f"# {clean_topic}\n\n"
            f"## Executive Summary\n"
            f"## Methodological Foundations\n"
            f"## Comparative Analysis & Evidence\n"
            f"## Synthesized Findings\n"
            f"## References\n"
        )
        _emit(
            event_type="RESEARCH_STAGE_COMPLETED",
            stage="outline",
            message="Hierarchical research outline successfully synthesized.",
            payload={"outline": outline_dict},
        )

        # Stage 3: Article Generation & Polishing
        _emit(
            event_type="ARTICLE_GENERATION_STARTED",
            stage="article",
            message=f"Drafting full research report for '{clean_topic}'...",
        )
        draft_article = (
            f"# {clean_topic}\n\n"
            f"## Executive Summary\n"
            f"Preliminary draft exploration of {clean_topic}.\n\n"
            f"## Methodological Foundations\n"
            f"Initial draft observations and notes.\n"
        )
        _emit(
            event_type="ARTICLE_POLISHING_STARTED",
            stage="polish",
            message=f"Polishing and verifying citations for '{clean_topic}'...",
        )
        polished_article = (
            f"# {clean_topic}\n\n"
            f"## Executive Summary\n"
            f"This deterministic research report analyzes '{clean_topic}' using offline structured evidence.\n\n"
            f"## Methodological Foundations\n"
            f"Key theoretical and empirical tenets governing {clean_topic}.\n\n"
            f"## Comparative Analysis & Evidence\n"
            f"Rigorous evaluation based on verified academic citations and domain benchmarks.\n\n"
            f"## Synthesized Findings\n"
            f"Synthesized conclusions regarding '{clean_topic}', confirming end-to-end operational readiness.\n\n"
            f"## References\n"
            f"- [1] Foundational Principles of {clean_topic} ({ref_1_url})\n"
            f"- [2] Empirical Benchmarking in {clean_topic} ({ref_2_url})\n"
        )

        # Write output files if output_dir is provided
        if request.output_dir:
            try:
                out_dir = Path(request.output_dir)
                out_dir.mkdir(parents=True, exist_ok=True)
                (out_dir / "article.md").write_text(polished_article, encoding="utf-8")
                (out_dir / "outline.txt").write_text(outline_str, encoding="utf-8")
            except Exception as io_err:
                logger.warning("Failed to write output files to %s: %s", request.output_dir, io_err)

        references = {
            ref_1_url: {
                "title": f"Foundational Principles of {clean_topic}",
                "url": ref_1_url,
                "snippet": f"Core principles, methodology, and theoretical validation for {clean_topic}.",
                "description": "Primary academic reference.",
            },
            ref_2_url: {
                "title": f"Empirical Benchmarking in {clean_topic}",
                "url": ref_2_url,
                "snippet": f"Quantitative benchmarks, ablation studies, and comparative performance for {clean_topic}.",
                "description": "Empirical validation dataset.",
            },
        }

        exec_time = max(0.01, time.time() - start_time)
        _emit(
            event_type="RESEARCH_COMPLETED",
            stage="completion",
            message=f"Research on topic '{clean_topic}' completed successfully.",
            payload={"execution_time": exec_time, "references_count": len(references)},
        )

        return ResearchResult(
            topic=clean_topic,
            engine_type=request.engine_type.value,
            status=ResearchStatus.COMPLETED,
            article_text=polished_article,
            raw_article_text=draft_article,
            outline=outline_dict,
            references=references,
            conversation_log=[
                {"role": "user", "utterance": f"Initiate research on {clean_topic}"},
                {"role": "assistant", "utterance": f"Synthesized research report on {clean_topic}."},
            ],
            mindmap_tree={
                "name": clean_topic,
                "children": [
                    {"name": "Foundations", "children": []},
                    {"name": "Analysis", "children": []},
                ],
            },
            output_dir=request.output_dir,
            execution_time_seconds=exec_time,
            metadata=dict(request.metadata),
        )

    def create_costorm_session(
        self,
        request: ResearchRequest,
        on_event: Optional[Callable[[ResearchEvent], None]] = None,
    ) -> DeterministicCoStormSession:
        """Create offline deterministic Co-STORM session."""
        request.engine_type = EngineType.CO_STORM
        request.validate()
        output_dir = request.output_dir or os.path.join(self.base_output_dir, "deterministic_costorm")
        return DeterministicCoStormSession(request=request, output_dir=output_dir, on_event=on_event)

    def __enter__(self) -> "DeterministicResearchEngine":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        pass
