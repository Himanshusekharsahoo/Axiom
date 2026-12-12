"""AXIOM Native Investigative Question Generator.

Transforms research objectives, domain profiles, and discovered perspectives into focused,
domain-aware, non-redundant investigative questions with explicit synthetic provenance.
"""

import json
import logging
import re
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple, Union

from app.engine.native.orchestrator.exceptions import (
    OrchestratorCancellationError,
    OrchestratorTimeoutError,
)
from app.engine.native.orchestrator.resource_budget import record_provider_degradation
from app.engine.native.perspective_discovery.diversity_scorer import _compute_lexical_jaccard
from app.engine.native.perspective_discovery.models import (
    DomainProfile,
    EpistemicStance,
    EvidenceType,
    PerspectiveItem,
    PerspectiveSet,
    ResearchDomain,
)
from app.engine.native.planning.models import (
    InvestigativeQuestion,
    PlanningError,
    PlanningValidationError,
    QuestionGenerationResult,
    ResearchIntent,
)
from app.engine.native.topic_utils import (
    build_prompt_topic_brief,
    derive_bounded_text,
    summarize_topic_label,
)

logger = logging.getLogger("axiom.engine.native.planning.question_generator")


def _extract_question_tokens(text: str) -> Set[Union[str, Tuple[str, str]]]:
    """Extract word unigrams and bigrams for lexical Jaccard deduplication."""
    words = re.findall(r"\b[a-z0-9_-]+\b", text.lower())
    unigrams: Set[Union[str, Tuple[str, str]]] = set(words)
    bigrams: Set[Union[str, Tuple[str, str]]] = {
        (words[i], words[i + 1]) for i in range(len(words) - 1)
    }
    return unigrams.union(bigrams)


class NativeQuestionGenerator:
    """Generates focused, non-redundant investigative questions across epistemic perspectives."""

    def __init__(
        self,
        provider: Optional[Any] = None,
        deduplication_threshold: float = 0.80,
    ) -> None:
        """Initialize the question generator.

        Args:
            provider: Optional LLM provider (e.g. OpenAIProvider). If unconfigured or None,
                      the generator operates in deterministic fallback mode.
            deduplication_threshold: Jaccard similarity threshold above which a candidate
                                     question is pruned as redundant (default: 0.80).
        """
        self.provider = provider
        self.deduplication_threshold = deduplication_threshold

    def _is_provider_ready(self) -> bool:
        """Check whether an upstream LLM provider is configured and available."""
        if self.provider is None:
            return False
        return bool(getattr(self.provider, "is_configured", False))

    def generate_questions(
        self,
        topic: str,
        domain_profile: DomainProfile,
        perspectives: Union[PerspectiveSet, Sequence[PerspectiveItem]],
        max_questions_per_perspective: int = 4,
        intent: Optional[ResearchIntent] = None,
    ) -> QuestionGenerationResult:
        """Synchronously generate investigative questions across all provided perspectives.

        Args:
            topic: Research topic or question string.
            domain_profile: Analyzed domain profile.
            perspectives: PerspectiveSet or sequence of PerspectiveItem instances.
            max_questions_per_perspective: Maximum questions to retain per perspective.

        Returns:
            QuestionGenerationResult containing deduplicated questions and audit metrics.
        """
        clean_topic = self._validate_inputs(topic, max_questions_per_perspective)
        perspective_items = self._extract_perspective_items(perspectives)

        if not perspective_items:
            raise PlanningValidationError("Cannot generate questions: perspective set is empty.")

        # Attempt LLM generation if provider is configured
        if self._is_provider_ready():
            try:
                return self._generate_via_llm(
                    topic=clean_topic,
                    domain_profile=domain_profile,
                    perspectives=perspective_items,
                    max_questions=max_questions_per_perspective,
                    intent=intent,
                )
            except (OrchestratorCancellationError, OrchestratorTimeoutError):
                raise
            except Exception as exc:
                logger.warning(
                    "LLM question generation failed (%s); switching to deterministic fallback.",
                    exc,
                )

        # Deterministic domain fallback
        return self._generate_deterministic_fallback(
            topic=clean_topic,
            domain_profile=domain_profile,
            perspectives=perspective_items,
            max_questions=max_questions_per_perspective,
            intent=intent,
        )

    async def generate_questions_async(
        self,
        topic: str,
        domain_profile: DomainProfile,
        perspectives: Union[PerspectiveSet, Sequence[PerspectiveItem]],
        max_questions_per_perspective: int = 4,
        intent: Optional[ResearchIntent] = None,
    ) -> QuestionGenerationResult:
        """Asynchronously generate investigative questions with graceful fallback."""
        clean_topic = self._validate_inputs(topic, max_questions_per_perspective)
        perspective_items = self._extract_perspective_items(perspectives)

        if not perspective_items:
            raise PlanningValidationError("Cannot generate questions: perspective set is empty.")

        if self._is_provider_ready():
            try:
                return await self._generate_via_llm_async(
                    topic=clean_topic,
                    domain_profile=domain_profile,
                    perspectives=perspective_items,
                    max_questions=max_questions_per_perspective,
                    intent=intent,
                )
            except (OrchestratorCancellationError, OrchestratorTimeoutError):
                raise
            except Exception as exc:
                logger.warning(
                    "Async LLM question generation failed (%s); switching to deterministic fallback.",
                    exc,
                )

        return self._generate_deterministic_fallback(
            topic=clean_topic,
            domain_profile=domain_profile,
            perspectives=perspective_items,
            max_questions=max_questions_per_perspective,
            intent=intent,
        )

    # -----------------------------------------------------------------------
    # Deterministic Fallback Generation
    # -----------------------------------------------------------------------

    def _generate_deterministic_fallback(
        self,
        topic: str,
        domain_profile: DomainProfile,
        perspectives: List[PerspectiveItem],
        max_questions: int,
        intent: Optional[ResearchIntent] = None,
    ) -> QuestionGenerationResult:
        """Generate questions deterministically using domain templates and perspective questions."""
        raw_candidates: List[InvestigativeQuestion] = []
        detected_aspects = domain_profile.detected_dimensions or []
        topic_label = summarize_topic_label(topic)

        for p in perspectives:
            stance = p.epistemic_stance
            explicit_questions = [claim.text for claim in intent.research_questions] if intent is not None else []
            base_questions = explicit_questions + list(p.core_investigative_questions)
            keywords = list(p.suggested_search_keywords)

            # Prioritize questions grounded in explicit detected topic dimensions so
            # requested evaluation criteria are not crowded out by generic base questions.
            aspect_questions: List[str] = []
            if intent is not None and len(intent.comparison_entities) >= 2:
                entities = ", ".join(claim.text for claim in intent.comparison_entities[:8])
                criteria = ", ".join(claim.text for claim in intent.comparison_criteria[:8])
                criteria_clause = (
                    f"against the stated criteria ({criteria})"
                    if criteria
                    else "without assuming unstated evaluation criteria"
                )
                aspect_questions.append(
                    f"What evidence and limitations distinguish {entities} {criteria_clause}?"
                )
            if detected_aspects:
                for aspect in detected_aspects:
                    if stance == EpistemicStance.ANALYTICAL:
                        aspect_questions.append(f"What underlying technical mechanisms and trade-offs govern {aspect} in {topic_label}?")
                    elif stance == EpistemicStance.EMPIRICAL:
                        aspect_questions.append(f"What benchmark measurements and empirical evidence evaluate {aspect} for {topic_label}?")
                    elif stance == EpistemicStance.SKEPTICAL:
                        aspect_questions.append(f"What failure modes, contention bottlenecks, and limitations arise concerning {aspect} in {topic_label}?")
                    elif stance == EpistemicStance.PRACTITIONER:
                        aspect_questions.append(f"How do operators implement, configure, and troubleshoot {aspect} in production {topic_label}?")
                    elif stance == EpistemicStance.STRATEGIC:
                        aspect_questions.append(f"What architectural, operational, and governance constraints shape {aspect} in {topic_label}?")
                    elif stance == EpistemicStance.THEORETICAL:
                        aspect_questions.append(f"What formal models and invariants govern {aspect} within {topic_label}?")

            if len(detected_aspects) >= 2 and aspect_questions:
                combined = explicit_questions + aspect_questions + [q for q in base_questions if q not in aspect_questions and q not in explicit_questions]
                all_p_questions = combined[:max_questions]
            else:
                all_p_questions = (base_questions + aspect_questions)[:max_questions]

            for q_text in all_p_questions:
                objective_ids = self._objective_ids_for_perspective(intent, p)
                bounded_q = derive_bounded_text(q_text, max_chars=1000, fallback=f"Investigate {topic_label}")
                raw_candidates.append(
                    InvestigativeQuestion(
                        question_text=bounded_q,
                        epistemic_stance=stance,
                        perspective_role=p.role_name,
                        suggested_keywords=keywords[:5],
                        is_synthetic=True,
                        evidence_type=EvidenceType.SYNTHETIC_FALLBACK,
                        provenance_notes=(
                            f"Deterministic synthetic question generated from {stance.value} perspective. "
                            f"Domain: '{domain_profile.domain.value}'. Never claim as empirical evidence."
                        ),
                        objective_ids=objective_ids,
                    )
                )

        # Apply deduplication across all candidate questions
        deduped, pruned_count = self._deduplicate_questions(raw_candidates)

        return QuestionGenerationResult(
            questions=deduped,
            total_generated=len(raw_candidates),
            deduplicated_count=pruned_count,
            generation_mode="deterministic_fallback",
        )

    # -----------------------------------------------------------------------
    # LLM-Driven Generation
    # -----------------------------------------------------------------------

    def _generate_via_llm(
        self,
        topic: str,
        domain_profile: DomainProfile,
        perspectives: List[PerspectiveItem],
        max_questions: int,
        intent: Optional[ResearchIntent] = None,
    ) -> QuestionGenerationResult:
        """Generate investigative questions via synchronous LLM provider completion."""
        raw_candidates: List[InvestigativeQuestion] = []
        provider_question_count = 0
        fallback_question_count = 0

        for p in perspectives:
            prompt = self._build_llm_prompt(topic, domain_profile, p, max_questions, intent)
            system = "You are an expert research methodologist. Output only valid JSON."

            response_text = self.provider.generate_text(
                prompt=prompt,
                system_prompt=system,
                max_tokens=800,
                temperature=0.2,
            )

            parsed_q = self._parse_llm_response(response_text)
            provider_generated = bool(parsed_q)
            if not parsed_q:
                record_provider_degradation(
                    self.provider,
                    "invalid_provider_response",
                    "question_generation",
                    f"Malformed or empty provider question output for perspective '{p.role_name}'.",
                )
                # Fall back to perspective base questions if parse fails
                parsed_q = p.core_investigative_questions[:max_questions]
                fallback_question_count += len(parsed_q)
            else:
                provider_question_count += len(parsed_q)

            for q_item in parsed_q:
                raw_candidates.append(
                    InvestigativeQuestion(
                        question_text=q_item,
                        epistemic_stance=p.epistemic_stance,
                        perspective_role=p.role_name,
                        suggested_keywords=p.suggested_search_keywords[:5],
                        is_synthetic=not provider_generated,
                        evidence_type=(EvidenceType.GENERATED_HYPOTHESIS if provider_generated else EvidenceType.SYNTHETIC_FALLBACK),
                        provenance_notes=(
                            f"LLM-generated question for perspective '{p.role_name}'."
                            if provider_generated
                            else f"Deterministic perspective question used after malformed provider output for '{p.role_name}'."
                        ),
                        objective_ids=self._objective_ids_for_perspective(intent, p),
                    )
                )

        deduped, pruned_count = self._deduplicate_questions(raw_candidates)
        return QuestionGenerationResult(
            questions=deduped,
            total_generated=len(raw_candidates),
            deduplicated_count=pruned_count,
            generation_mode=self._generation_mode(provider_question_count, fallback_question_count),
        )

    async def _generate_via_llm_async(
        self,
        topic: str,
        domain_profile: DomainProfile,
        perspectives: List[PerspectiveItem],
        max_questions: int,
        intent: Optional[ResearchIntent] = None,
    ) -> QuestionGenerationResult:
        """Generate investigative questions via asynchronous LLM provider completion."""
        raw_candidates: List[InvestigativeQuestion] = []
        provider_question_count = 0
        fallback_question_count = 0

        for p in perspectives:
            prompt = self._build_llm_prompt(topic, domain_profile, p, max_questions, intent)
            system = "You are an expert research methodologist. Output only valid JSON."

            response_text = await self.provider.generate_text_async(
                prompt=prompt,
                system_prompt=system,
                max_tokens=800,
                temperature=0.2,
            )

            parsed_q = self._parse_llm_response(response_text)
            provider_generated = bool(parsed_q)
            if not parsed_q:
                record_provider_degradation(
                    self.provider,
                    "invalid_provider_response",
                    "question_generation",
                    f"Malformed or empty provider question output for perspective '{p.role_name}'.",
                )
                parsed_q = p.core_investigative_questions[:max_questions]
                fallback_question_count += len(parsed_q)
            else:
                provider_question_count += len(parsed_q)

            for q_item in parsed_q:
                raw_candidates.append(
                    InvestigativeQuestion(
                        question_text=q_item,
                        epistemic_stance=p.epistemic_stance,
                        perspective_role=p.role_name,
                        suggested_keywords=p.suggested_search_keywords[:5],
                        is_synthetic=not provider_generated,
                        evidence_type=(EvidenceType.GENERATED_HYPOTHESIS if provider_generated else EvidenceType.SYNTHETIC_FALLBACK),
                        provenance_notes=(
                            f"LLM-generated question for perspective '{p.role_name}'."
                            if provider_generated
                            else f"Deterministic perspective question used after malformed provider output for '{p.role_name}'."
                        ),
                        objective_ids=self._objective_ids_for_perspective(intent, p),
                    )
                )

        deduped, pruned_count = self._deduplicate_questions(raw_candidates)
        return QuestionGenerationResult(
            questions=deduped,
            total_generated=len(raw_candidates),
            deduplicated_count=pruned_count,
            generation_mode=self._generation_mode(provider_question_count, fallback_question_count),
        )

    # -----------------------------------------------------------------------
    # Deduplication and Helpers
    # -----------------------------------------------------------------------

    def _deduplicate_questions(
        self,
        questions: List[InvestigativeQuestion],
    ) -> Tuple[List[InvestigativeQuestion], int]:
        """Prune redundant or near-duplicate questions using pairwise token Jaccard similarity."""
        selected: List[InvestigativeQuestion] = []
        selected_token_sets: List[Set[Union[str, Tuple[str, str]]]] = []
        pruned_count = 0

        for q in questions:
            tokens = _extract_question_tokens(q.question_text)
            is_redundant = False

            for existing_tokens in selected_token_sets:
                sim = _compute_lexical_jaccard(tokens, existing_tokens)
                if sim >= self.deduplication_threshold:
                    is_redundant = True
                    pruned_count += 1
                    break

            if not is_redundant:
                selected.append(q)
                selected_token_sets.append(tokens)

        return selected, pruned_count

    @staticmethod
    def _build_llm_prompt(
        topic: str,
        domain_profile: DomainProfile,
        perspective: PerspectiveItem,
        max_questions: int,
        intent: Optional[ResearchIntent] = None,
    ) -> str:
        """Construct structured prompt for LLM question generation."""
        topic_brief = build_prompt_topic_brief(topic)
        objective_context = ""
        if intent:
            objectives = [intent.primary_objective.text] + [item.text for item in intent.secondary_objectives]
            objective_context = "\nResearch objectives to address without adding requirements:\n" + "\n".join(
                f"- {item}" for item in objectives[:8]
            )
            if intent.constraints or intent.exclusions:
                objective_context += "\nExplicit constraints: " + "; ".join(item.text for item in intent.constraints[:8])
                objective_context += "\nExplicit exclusions: " + "; ".join(item.text for item in intent.exclusions[:8])
            if intent.research_questions:
                objective_context += "\nQuestions explicitly asked by the user:\n" + "\n".join(
                    f"- {item.text}" for item in intent.research_questions[:8]
                )
            if intent.comparison_entities:
                objective_context += "\nComparison entities explicitly present:\n" + ", ".join(
                    item.text for item in intent.comparison_entities[:8]
                )
            if intent.analytical_requirements:
                objective_context += "\nAnalytical requirements:\n" + "\n".join(
                    f"- {item.text}" for item in intent.analytical_requirements[:8]
                )
            if intent.temporal_scope or intent.geographical_scope:
                objective_context += "\nExplicit scope: " + "; ".join(
                    claim.text for claim in (intent.temporal_scope, intent.geographical_scope) if claim is not None
                )
            if intent.ambiguities:
                objective_context += "\nUnresolved ambiguities to avoid silently assuming:\n" + "\n".join(
                    f"- {item.text}" for item in intent.ambiguities[:8]
                )
            if intent.assumptions:
                objective_context += "\nDisclose these working assumptions:\n" + "\n".join(
                    f"- {item.text}" for item in intent.assumptions[:8]
                )
        return (
            f"Topic: {topic_brief}\n"
            f"Domain: {domain_profile.domain.value}\n"
            f"Role: {perspective.role_name} ({perspective.epistemic_stance.value} stance)\n"
            f"Role Description: {perspective.role_description}\n"
            f"{objective_context}\n"
            f"Generate exactly {max_questions} precise, non-overlapping investigative research questions "
            f"from this perspective. Return as JSON array of strings: [\"Question 1\", \"Question 2\", ...]"
        )

    @staticmethod
    def _objective_ids_for_perspective(
        intent: Optional[ResearchIntent], perspective: PerspectiveItem
    ) -> List[str]:
        if intent is None:
            return []
        claims = [intent.primary_objective] + intent.secondary_objectives
        role_terms = set(re.findall(r"\b[a-z0-9]{4,}\b", f"{perspective.role_name} {perspective.role_description}".lower()))
        matched = [idx for idx, claim in enumerate(claims[1:], start=2)
                   if role_terms.intersection(re.findall(r"\b[a-z0-9]{4,}\b", claim.text.lower()))]
        return ["objective_01", *(f"objective_{idx:02d}" for idx in matched)]

    @staticmethod
    def _generation_mode(provider_question_count: int, fallback_question_count: int) -> str:
        if provider_question_count and fallback_question_count:
            return "mixed_llm_fallback"
        if provider_question_count:
            return "llm"
        return "deterministic_fallback"

    @staticmethod
    def _parse_llm_response(text: str) -> List[str]:
        """Parse JSON array of questions from LLM response text."""
        try:
            match = re.search(r"\[.*\]", text, re.DOTALL)
            if match:
                data = json.loads(match.group(0))
                if isinstance(data, list):
                    return [str(q).strip() for q in data if str(q).strip()]
        except Exception:
            pass
        return []

    @staticmethod
    def _validate_inputs(topic: str, max_questions: int) -> str:
        if not topic or not isinstance(topic, str) or not topic.strip():
            raise PlanningValidationError("Research topic cannot be empty or whitespace only.")
        if max_questions < 1 or max_questions > 20:
            raise PlanningValidationError(
                f"max_questions_per_perspective must be between 1 and 20 (got {max_questions})."
            )
        return topic.strip()

    @staticmethod
    def _extract_perspective_items(
        perspectives: Union[PerspectiveSet, Sequence[PerspectiveItem]],
    ) -> List[PerspectiveItem]:
        if isinstance(perspectives, PerspectiveSet):
            return list(perspectives.perspectives)
        if isinstance(perspectives, (list, tuple)):
            return list(perspectives)
        raise PlanningValidationError(
            f"Expected PerspectiveSet or sequence of PerspectiveItem, got {type(perspectives).__name__}."
        )
