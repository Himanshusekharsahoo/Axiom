"""AXIOM Native Research Planner.

Decomposes research objectives into structured, budgeted, deterministic execution plans
modeled as Directed Acyclic Graphs (DAGs) across verified epistemic perspectives.
"""

from collections import defaultdict
from datetime import datetime, timezone
import logging
import re
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Union
import uuid

from app.engine.native.perspective_discovery.domain_analyzer import DomainAnalyzer
from app.engine.native.perspective_discovery.engine import NativePerspectiveDiscoveryEngine
from app.engine.native.perspective_discovery.models import (
    DomainProfile,
    EpistemicStance,
    PerspectiveItem,
    PerspectiveSet,
    ResearchDomain,
)
from app.engine.native.planning.models import (
    PlanningDAGError,
    PlanningError,
    PlanningTimeoutError,
    PlanningValidationError,
    ResearchPlan,
    ResearchIntent,
    IntentClaim,
    ResearchTask,
    RetrievalBudget,
    RetrievalTarget,
)
from app.engine.native.planning.question_generator import NativeQuestionGenerator
from app.engine.native.planning.validators import validate_research_plan
from app.engine.native.topic_utils import derive_bounded_text, summarize_topic_label

logger = logging.getLogger("axiom.engine.native.planning.planner")


# Epistemic tier mapping for deterministic DAG dependency construction
# Tier 1 (Foundational): Explores first-principles, formal definitions, and causal structures.
_TIER_1_STANCES = {EpistemicStance.THEORETICAL, EpistemicStance.ANALYTICAL}
# Tier 2 (Empirical & Practical): Evaluates quantitative evidence, measurements, and field implementation.
_TIER_2_STANCES = {EpistemicStance.EMPIRICAL, EpistemicStance.PRACTITIONER}
# Tier 3 (Scrutiny & Synthesis): Investigates adversarial failure modes, risks, and strategic governance.
_TIER_3_STANCES = {EpistemicStance.SKEPTICAL, EpistemicStance.STRATEGIC}


class NativeResearchPlanner:
    """Production planner transforming research objectives into validated execution plans."""

    def __init__(
        self,
        domain_analyzer: Optional[DomainAnalyzer] = None,
        discovery_engine: Optional[NativePerspectiveDiscoveryEngine] = None,
        question_generator: Optional[NativeQuestionGenerator] = None,
        default_budget: Optional[RetrievalBudget] = None,
        default_timeout: float = 60.0,
    ) -> None:
        """Initialize the research planner.

        Args:
            domain_analyzer: DomainAnalyzer instance or None for default.
            discovery_engine: NativePerspectiveDiscoveryEngine or None for default.
            question_generator: NativeQuestionGenerator or None for default.
            default_budget: Default RetrievalBudget constraints.
            default_timeout: Default timeout in seconds for complete planning run.
        """
        self.domain_analyzer = domain_analyzer or DomainAnalyzer()
        self.discovery_engine = discovery_engine or NativePerspectiveDiscoveryEngine()
        self.question_generator = question_generator or NativeQuestionGenerator()
        self.default_budget = default_budget or RetrievalBudget()
        self.default_timeout = default_timeout

    def _check_cancellation(self, cancellation_token: Optional[Callable[[], bool]]) -> None:
        if cancellation_token and cancellation_token():
            raise PlanningError("Planning execution was cancelled via cancellation token.")

    def plan_sync(
        self,
        topic: str,
        max_perspectives: int = 4,
        budget: Optional[RetrievalBudget] = None,
        domain_profile: Optional[DomainProfile] = None,
        perspective_set: Optional[PerspectiveSet] = None,
        cancellation_token: Optional[Callable[[], bool]] = None,
        timeout: Optional[float] = None,
        intent: Optional[ResearchIntent] = None,
    ) -> ResearchPlan:
        """Synchronously construct and validate a ResearchPlan.

        Args:
            topic: Research topic or question string.
            max_perspectives: Maximum number of diverse perspectives to include.
            budget: Optional custom RetrievalBudget.
            domain_profile: Optional pre-computed DomainProfile.
            perspective_set: Optional pre-computed PerspectiveSet.
            cancellation_token: Optional callable returning True if execution should abort.
            timeout: Maximum allowed execution time in seconds.

        Returns:
            Validated, typed ResearchPlan instance.
        """
        clean_topic = self._validate_inputs(topic, max_perspectives)
        self._check_cancellation(cancellation_token)

        start_time = time.monotonic()
        effective_timeout = timeout if timeout is not None else self.default_timeout

        def _check_timeout() -> None:
            elapsed = time.monotonic() - start_time
            if effective_timeout <= 0.0 or elapsed >= effective_timeout:
                raise PlanningTimeoutError(
                    f"Research planning timed out after {effective_timeout:.2f}s (elapsed: {elapsed:.2f}s)."
                )

        _check_timeout()
        active_budget = budget or self.default_budget

        # Step 1: Obtain Domain Profile
        if domain_profile is None:
            logger.debug("Executing domain analysis for planning: '%s'", clean_topic)
            domain_profile = self.domain_analyzer.analyze(clean_topic)

        intent = intent or self._build_intent(topic, domain_profile)

        self._check_cancellation(cancellation_token)
        _check_timeout()

        # Step 2: Obtain Perspective Set
        if perspective_set is None:
            remaining_time = max(0.5, effective_timeout - (time.monotonic() - start_time))
            logger.debug("Executing perspective discovery for planning: '%s'", clean_topic)
            perspective_set = self.discovery_engine.discover_sync(
                topic=clean_topic,
                max_perspectives=max_perspectives,
                cancellation_token=cancellation_token,
                timeout=remaining_time,
                research_context=self._perspective_context(intent),
                domain_profile=domain_profile,
            )

        self._check_cancellation(cancellation_token)
        _check_timeout()

        # Step 3: Generate Investigative Questions
        logger.debug("Generating investigative questions for plan: '%s'", clean_topic)
        q_result = self.question_generator.generate_questions(
            topic=clean_topic,
            domain_profile=domain_profile,
            perspectives=perspective_set,
            max_questions_per_perspective=active_budget.max_questions_per_task,
            intent=intent,
        )

        self._check_cancellation(cancellation_token)
        _check_timeout()

        # Step 4: Decompose into Tasks and Build Dependency DAG
        tasks = self._build_tasks(
            topic=clean_topic,
            domain_profile=domain_profile,
            perspectives=perspective_set.perspectives,
            q_result=q_result,
            budget=active_budget,
            intent=intent,
        )

        # Step 5: Compute Critical-Path Duration
        duration_seconds = self._calculate_critical_path_duration(tasks)

        # Step 6: Construct and Validate ResearchPlan
        plan = ResearchPlan(
            topic=topic.strip(),
            normalized_goal=clean_topic,
            domain=domain_profile.domain,
            domain_confidence=domain_profile.confidence,
            tasks=tasks,
            budget=active_budget,
            estimated_duration_seconds=duration_seconds,
            created_at=datetime.now(timezone.utc),
            metadata={
                "domain_detected_keywords": domain_profile.detected_keywords,
                "domain_detected_dimensions": domain_profile.detected_dimensions,
                "total_perspectives_used": len(perspective_set.perspectives),
                "question_generation_mode": q_result.generation_mode,
                "total_questions_generated": q_result.total_generated,
                "deduplicated_questions_count": q_result.deduplicated_count,
                "intent_interpretation_mode": "deterministic_fallback",
            },
            intent=intent,
        )

        return plan

    async def plan_async(
        self,
        topic: str,
        max_perspectives: int = 4,
        budget: Optional[RetrievalBudget] = None,
        domain_profile: Optional[DomainProfile] = None,
        perspective_set: Optional[PerspectiveSet] = None,
        cancellation_token: Optional[Callable[[], bool]] = None,
        timeout: Optional[float] = None,
        intent: Optional[ResearchIntent] = None,
    ) -> ResearchPlan:
        """Asynchronously construct and validate a ResearchPlan."""
        clean_topic = self._validate_inputs(topic, max_perspectives)
        self._check_cancellation(cancellation_token)

        start_time = time.monotonic()
        effective_timeout = timeout if timeout is not None else self.default_timeout

        def _check_timeout() -> None:
            elapsed = time.monotonic() - start_time
            if effective_timeout <= 0.0 or elapsed >= effective_timeout:
                raise PlanningTimeoutError(
                    f"Async research planning timed out after {effective_timeout:.2f}s."
                )

        _check_timeout()
        active_budget = budget or self.default_budget

        # Step 1: Obtain Domain Profile
        if domain_profile is None:
            domain_profile = self.domain_analyzer.analyze(clean_topic)

        intent = intent or self._build_intent(topic, domain_profile)

        self._check_cancellation(cancellation_token)
        _check_timeout()

        # Step 2: Obtain Perspective Set (Async)
        if perspective_set is None:
            remaining_time = max(0.5, effective_timeout - (time.monotonic() - start_time))
            perspective_set = await self.discovery_engine.discover_async(
                topic=clean_topic,
                max_perspectives=max_perspectives,
                cancellation_token=cancellation_token,
                timeout=remaining_time,
                research_context=self._perspective_context(intent),
                domain_profile=domain_profile,
            )

        self._check_cancellation(cancellation_token)
        _check_timeout()

        # Step 3: Generate Investigative Questions (Async)
        q_result = await self.question_generator.generate_questions_async(
            topic=clean_topic,
            domain_profile=domain_profile,
            perspectives=perspective_set,
            max_questions_per_perspective=active_budget.max_questions_per_task,
            intent=intent,
        )

        self._check_cancellation(cancellation_token)
        _check_timeout()

        # Step 4: Decompose into Tasks and Build Dependency DAG
        tasks = self._build_tasks(
            topic=clean_topic,
            domain_profile=domain_profile,
            perspectives=perspective_set.perspectives,
            q_result=q_result,
            budget=active_budget,
            intent=intent,
        )

        # Step 5: Compute Critical-Path Duration
        duration_seconds = self._calculate_critical_path_duration(tasks)

        # Step 6: Construct and Validate ResearchPlan
        plan = ResearchPlan(
            topic=topic.strip(),
            normalized_goal=clean_topic,
            domain=domain_profile.domain,
            domain_confidence=domain_profile.confidence,
            tasks=tasks,
            budget=active_budget,
            estimated_duration_seconds=duration_seconds,
            created_at=datetime.now(timezone.utc),
            metadata={
                "domain_detected_keywords": domain_profile.detected_keywords,
                "domain_detected_dimensions": domain_profile.detected_dimensions,
                "total_perspectives_used": len(perspective_set.perspectives),
                "question_generation_mode": q_result.generation_mode,
                "total_questions_generated": q_result.total_generated,
                "deduplicated_questions_count": q_result.deduplicated_count,
                "intent_interpretation_mode": "deterministic_fallback",
            },
            intent=intent,
        )

        return plan

    # -----------------------------------------------------------------------
    # Task Decomposition and DAG Construction
    # -----------------------------------------------------------------------

    def _build_tasks(
        self,
        topic: str,
        domain_profile: DomainProfile,
        perspectives: Sequence[PerspectiveItem],
        q_result: Any,
        budget: RetrievalBudget,
        intent: Optional[ResearchIntent] = None,
    ) -> List[ResearchTask]:
        """Decompose perspectives and questions into budgeted, ordered research tasks."""
        intent = intent or self._build_intent(topic, domain_profile)
        # Limit perspectives to budget.max_tasks BEFORE building task graph
        active_perspectives = list(perspectives)[:budget.max_tasks]

        # Stance is not a unique perspective identity, so retain the existing role-level grouping.
        questions_by_role: Dict[str, List[str]] = defaultdict(list)
        keywords_by_role: Dict[str, Set[str]] = defaultdict(set)
        objective_ids_by_role: Dict[str, Set[str]] = defaultdict(set)

        for q in q_result.questions:
            questions_by_role[q.perspective_role].append(q.question_text)
            objective_ids_by_role[q.perspective_role].update(q.objective_ids)
            for kw in q.suggested_keywords:
                keywords_by_role[q.perspective_role].add(kw)

        # Identity belongs to the perspective slot, never its potentially repeated stance.
        task_ids = [f"task_{idx+1:02d}_{p.epistemic_stance.value}" for idx, p in enumerate(active_perspectives)]

        # Identify which task IDs belong to which tier among included tasks
        tier_1_ids = [task_ids[idx] for idx, p in enumerate(active_perspectives) if p.epistemic_stance in _TIER_1_STANCES]
        tier_2_ids = [task_ids[idx] for idx, p in enumerate(active_perspectives) if p.epistemic_stance in _TIER_2_STANCES]

        tasks: List[ResearchTask] = []

        for idx, p in enumerate(active_perspectives):
            stance = p.epistemic_stance
            tid = task_ids[idx]

            # Collect target questions
            q_list = questions_by_role.get(p.role_name, [])
            if not q_list:
                # Fallback to perspective core questions
                q_list = list(p.core_investigative_questions)
            target_questions = q_list[:budget.max_questions_per_task]

            # Collect keywords
            kw_set = keywords_by_role.get(p.role_name, set()).union(set(p.suggested_search_keywords))
            suggested_keywords = sorted(list(kw_set))[:8]

            # Assign retrieval target based on stance
            retrieval_target = self._determine_retrieval_target(stance)

            # Assign DAG dependencies based on tier
            depends_on: List[str] = []
            priority: int = 1

            if stance in _TIER_1_STANCES:
                # Tier 1 tasks have no dependencies
                depends_on = []
                priority = 1
            elif stance in _TIER_2_STANCES:
                # Tier 2 tasks depend on available Tier 1 tasks
                depends_on = sorted(list(tier_1_ids))
                priority = 2
            elif stance in _TIER_3_STANCES:
                # Tier 3 tasks depend on available Tier 2 tasks (or Tier 1 if Tier 2 is absent)
                if tier_2_ids:
                    depends_on = sorted(list(tier_2_ids))
                elif tier_1_ids:
                    depends_on = sorted(list(tier_1_ids))
                else:
                    depends_on = []
                priority = 3

            topic_label = summarize_topic_label(topic)
            task_objective = derive_bounded_text(
                f"Investigate {topic_label} from the perspective of {p.role_name}: {p.role_description}",
                max_chars=1000,
                fallback=f"Investigate {topic_label}",
            )
            objective_ids = [f"objective_{objective_idx + 1:02d}" for objective_idx in range(len(intent.secondary_objectives) + 1)]
            related_objective_ids = [objective_ids[0]]
            related_objective_ids.extend(
                objective_ids[objective_idx]
                for objective_idx in range(1, len(objective_ids))
                if objective_idx % max(1, len(active_perspectives)) == idx
            )
            related_objective_ids = sorted(set(related_objective_ids).union(objective_ids_by_role[p.role_name]))
            related_objective_text = [intent.primary_objective.text]
            related_objective_text.extend(
                claim.text
                for objective_idx, claim in enumerate(intent.secondary_objectives, start=1)
                if f"objective_{objective_idx + 1:02d}" in related_objective_ids
            )
            task_objective = derive_bounded_text(
                f"{' '.join(related_objective_text)}. Explicit constraints: "
                f"{' ; '.join(claim.text for claim in intent.constraints[:5])}. "
                f"Explicit exclusions: {' ; '.join(claim.text for claim in intent.exclusions[:5])}. {task_objective}",
                max_chars=1000,
                fallback=task_objective,
            )
            task = ResearchTask(
                task_id=tid,
                perspective_stance=stance,
                objective=task_objective,
                target_questions=target_questions,
                suggested_keywords=suggested_keywords,
                retrieval_target=retrieval_target,
                depends_on=depends_on,
                priority=priority,
                estimated_duration_seconds=30,
                objective_ids=related_objective_ids,
                expected_evidence=[f"Source-backed findings relevant to {claim[:240]}" for claim in related_objective_text[:8]],
                completion_expectation="Answer the assigned questions with traceable evidence and record unresolved gaps.",
            )
            tasks.append(task)

        # Enforce budget task limit
        return tasks[:budget.max_tasks]

    @staticmethod
    def _build_intent(original_request: str, domain_profile: DomainProfile) -> ResearchIntent:
        """Build a conservative structured intent without rewriting or augmenting user constraints."""
        source = original_request
        trimmed = source.strip()

        def explicit_claim(text: str, excerpt: Optional[str] = None) -> IntentClaim:
            quote = excerpt[:1000] if excerpt and excerpt in source else None
            return IntentClaim(text=text[:1000], origin="explicit" if quote else "inferred", source_excerpt=quote)

        objective = explicit_claim(trimmed, trimmed)
        secondary: List[IntentClaim] = []
        for fragment in re.split(r"[;\n]+", trimmed):
            part = fragment.strip(" \t-•")
            if part and part.casefold() != trimmed.casefold() and len(part) >= 12:
                secondary.append(explicit_claim(part, part))
            if len(secondary) >= 19:
                break

        questions = [explicit_claim(match.group(0).strip(), match.group(0).strip())
                     for match in re.finditer(r"[^?\n]{10,1000}\?", source)][:30]
        existing_secondary = {claim.text.casefold() for claim in secondary}
        for question in questions:
            if question.text.casefold() not in existing_secondary and len(secondary) < 19:
                secondary.append(question)
                existing_secondary.add(question.text.casefold())

        comparisons: List[str] = []
        match = re.search(r"\bbetween\s+(.{2,180}?)(?:[;.?]|$)", trimmed, re.IGNORECASE)
        if match:
            comparisons.extend(re.split(r",\s*|\s+(?:and|vs\.?|versus)\s+", match.group(1), flags=re.IGNORECASE))
        else:
            match = re.search(r"\bcompare\s+(.{2,180}?)(?:\s+(?:on|for|across|by)\b|[;?.]|$)", trimmed, re.IGNORECASE)
            if match:
                comparisons.extend(re.split(r",\s*|\s+(?:and|vs\.?|versus)\s+", match.group(1), flags=re.IGNORECASE))
            else:
                match = re.search(r"(.{2,90}?)\s+vs\.?\s+(.{2,90}?)(?:[;?.]|$)", trimmed, re.IGNORECASE)
                if match:
                    comparisons.extend((match.group(1).strip(), match.group(2).strip()))
        normalized_comparisons = [
            re.sub(r"^(?:and|or|vs\.?|versus)\s+", "", entity.strip(), flags=re.IGNORECASE)
            for entity in comparisons
        ]
        comparison_claims = [
            explicit_claim(entity, entity) for entity in normalized_comparisons if entity
        ][:10]

        has_comparison = bool(
            re.search(r"\b(?:compare|comparison|versus)\b|\bvs\.?(?=\s)", trimmed, re.IGNORECASE)
            or re.search(r"\bbetween\b.+\band\b", trimmed, re.IGNORECASE)
        )
        criteria = []
        for dimension in domain_profile.detected_dimensions:
            quoted = next((m.group(0) for m in re.finditer(re.escape(dimension), source, re.IGNORECASE)), None)
            if quoted:
                criteria.append(explicit_claim(dimension, quoted))
        if has_comparison:
            criteria_match = re.search(
                r"\b(?:in terms of|focusing on|focus on|using|across|by|on)\s+(.+?)(?:[;?.]|$)",
                source,
                re.IGNORECASE,
            )
            if criteria_match:
                criteria_text = re.sub(r"^(?:the|their|its)\s+", "", criteria_match.group(1).strip(), flags=re.IGNORECASE)
                for criterion in re.split(r",\s*|\s+(?:and|or)\s+", criteria_text, flags=re.IGNORECASE):
                    criterion = re.sub(r"^(?:and|or)\s+", "", criterion.strip(), flags=re.IGNORECASE)
                    if criterion and not any(claim.text.casefold() == criterion.casefold() for claim in criteria):
                        criteria.append(explicit_claim(criterion, criterion))

        constraints: List[IntentClaim] = []
        exclusions: List[IntentClaim] = []
        for sentence in re.split(r"(?<=[.!?])\s+|\n", source):
            clean = sentence.strip()
            if re.search(r"\b(exclud(?:e|ing)|omit|do not include|without|except)\b", clean, re.IGNORECASE):
                exclusions.append(explicit_claim(clean, clean))
            if re.search(r"\b(must|should|required|focus on|include|limit to|only)\b", clean, re.IGNORECASE):
                constraints.append(explicit_claim(clean, clean))
        exclusions = exclusions[:20]
        constraints = constraints[:20]

        temporal = None
        temporal_match = re.search(r"\b(?:since|before|after|between|during|in)\s+(?:19|20)\d{2}(?:\s*(?:-|to|and)\s*(?:19|20)\d{2})?\b", source, re.IGNORECASE)
        if temporal_match:
            temporal = explicit_claim(temporal_match.group(0), temporal_match.group(0))
        geography = None
        geography_match = re.search(r"\b(?:in|within|across|among)\s+([A-Z][\w-]*(?:\s+[A-Z][\w-]*){0,3})", source)
        if geography_match:
            geography = explicit_claim(geography_match.group(1), geography_match.group(1))

        ambiguities = []
        assumptions = []
        if has_comparison and not criteria:
            ambiguities.append(IntentClaim(text="Comparison criteria are not specified in the request.", origin="inferred"))
            assumptions.append(IntentClaim(text="Do not assume a particular workload or evaluation weighting.", origin="inferred"))
        deliverable_match = re.search(r"\b(report|analysis|review|comparison|summary|brief|assessment)\b", source, re.IGNORECASE)
        deliverable = explicit_claim(deliverable_match.group(0), deliverable_match.group(0)) if deliverable_match else IntentClaim(
            text="Evidence-grounded research findings", origin="inferred"
        )
        analytic = [IntentClaim(text=f"Evaluate the explicitly requested {claim.text}.", origin="inferred") for claim in criteria]
        if not analytic:
            analytic = [IntentClaim(text="Establish relevant context, evaluate evidence quality, and identify limitations and counterevidence.", origin="inferred")]

        entities = comparison_claims[:]
        return ResearchIntent(
            original_request=source,
            primary_objective=objective,
            secondary_objectives=secondary,
            research_questions=questions,
            entities=entities,
            comparison_entities=comparison_claims,
            comparison_criteria=criteria,
            constraints=constraints,
            exclusions=exclusions,
            temporal_scope=temporal,
            geographical_scope=geography,
            expected_deliverable=deliverable,
            assumptions=assumptions,
            ambiguities=ambiguities,
            analytical_requirements=analytic,
        )

    @staticmethod
    def _perspective_context(intent: ResearchIntent) -> str:
        """Render bounded, source-grounded intent for existing perspective synthesis."""
        sections = [
            "Primary objective: " + intent.primary_objective.text,
            "Secondary objectives: " + "; ".join(item.text for item in intent.secondary_objectives[:8]),
            "Entities: " + "; ".join(item.text for item in intent.entities[:8]),
            "Explicit criteria: " + "; ".join(item.text for item in intent.comparison_criteria[:8]),
            "Temporal scope: " + (intent.temporal_scope.text if intent.temporal_scope else "not stated"),
            "Geographical scope: " + (intent.geographical_scope.text if intent.geographical_scope else "not stated"),
            "Explicit constraints: " + "; ".join(item.text for item in intent.constraints[:8]),
            "Explicit exclusions: " + "; ".join(item.text for item in intent.exclusions[:8]),
            "Analytical needs: " + "; ".join(item.text for item in intent.analytical_requirements[:8]),
            "Unresolved ambiguities: " + "; ".join(item.text for item in intent.ambiguities[:8]),
            "Assumptions requiring disclosure: " + "; ".join(item.text for item in intent.assumptions[:8]),
        ]
        return "\n".join(section for section in sections if not section.endswith(": "))[:4000]

    @staticmethod
    def _determine_retrieval_target(stance: EpistemicStance) -> RetrievalTarget:
        """Assign appropriate retrieval target based on epistemic stance."""
        if stance in (EpistemicStance.EMPIRICAL, EpistemicStance.PRACTITIONER):
            # Empirical and practitioner tasks benefit from both local vault documents and web evidence
            return RetrievalTarget.HYBRID
        elif stance in (EpistemicStance.THEORETICAL, EpistemicStance.ANALYTICAL):
            # Foundational mechanisms benefit from literature and internal documentation
            return RetrievalTarget.HYBRID
        elif stance in (EpistemicStance.SKEPTICAL, EpistemicStance.STRATEGIC):
            # Adversarial risks and strategic positioning require both internal document verification and web scrutiny
            return RetrievalTarget.HYBRID
        return RetrievalTarget.HYBRID

    @staticmethod
    def _calculate_critical_path_duration(tasks: List[ResearchTask]) -> int:
        """Calculate critical-path duration through the task DAG in seconds."""
        if not tasks:
            return 0

        task_by_id = {t.task_id: t for t in tasks}
        # Memoized critical path calculation
        memo: Dict[str, int] = {}

        def _get_path_duration(tid: str) -> int:
            if tid in memo:
                return memo[tid]
            task = task_by_id[tid]
            if not task.depends_on:
                memo[tid] = task.estimated_duration_seconds
                return memo[tid]
            max_dep_duration = max(
                (_get_path_duration(dep) for dep in task.depends_on if dep in task_by_id),
                default=0,
            )
            memo[tid] = max_dep_duration + task.estimated_duration_seconds
            return memo[tid]

        return max((_get_path_duration(t.task_id) for t in tasks), default=0)

    @staticmethod
    def _validate_inputs(topic: str, max_perspectives: int) -> str:
        if not topic or not isinstance(topic, str) or not topic.strip():
            raise PlanningValidationError("Topic cannot be empty or whitespace only for research planning.")
        if max_perspectives < 1 or max_perspectives > 20:
            raise PlanningValidationError(
                f"max_perspectives must be between 1 and 20 (got {max_perspectives})."
            )
        return topic.strip()
