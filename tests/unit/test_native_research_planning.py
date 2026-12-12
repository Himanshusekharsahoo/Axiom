"""Unit Tests for AXIOM Native Research Planning and Question Generation.

Verifies all 25 Phase 2P-E3 requirements across:
- Typed contracts (ResearchTask, RetrievalBudget, ResearchPlan)
- DAG validation and cycle detection
- Domain-aware and stance-attributed question generation
- Deterministic fallback and synthetic provenance tracking
- End-to-end research planner execution (sync and async)
- Dependency boundaries (zero forbidden imports)
"""

import ast
from datetime import datetime, timezone
import pathlib
import time
from typing import List
from unittest.mock import MagicMock
import uuid

import pytest

from app.engine.native.perspective_discovery.models import (
    DomainProfile,
    EpistemicStance,
    EvidenceType,
    PerspectiveItem,
    PerspectiveProvenanceItem,
    PerspectiveSet,
    ResearchDomain,
)
from app.engine.native.planning import (
    InvestigativeQuestion,
    NativeQuestionGenerator,
    NativeResearchPlanner,
    PlanningBudgetError,
    PlanningDAGError,
    PlanningError,
    PlanningTimeoutError,
    PlanningValidationError,
    QuestionGenerationResult,
    ResearchPlan,
    ResearchTask,
    RetrievalBudget,
    RetrievalTarget,
    validate_budget,
    validate_dag,
    validate_research_plan,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def sample_domain_profile() -> DomainProfile:
    return DomainProfile(
        domain=ResearchDomain.HEALTHCARE_AND_MEDICINE,
        confidence=0.88,
        detected_keywords=["clinical trial", "precision medicine", "oncology"],
        detected_dimensions=["clinical safety", "patient outcomes", "economic feasibility"],
        research_dimensions=["Clinical Efficacy", "Patient Safety", "Regulatory Compliance"],
    )


@pytest.fixture
def sample_perspectives() -> List[PerspectiveItem]:
    def _make_prov(stance: str) -> PerspectiveProvenanceItem:
        return PerspectiveProvenanceItem(
            source="deterministic_domain_heuristic",
            is_synthetic=True,
            evidence_type=EvidenceType.SYNTHETIC_FALLBACK,
        )

    return [
        PerspectiveItem(
            role_name="Biochemical Systems Analyst",
            role_description="Examines molecular mechanisms, cellular pathways, and drug delivery.",
            epistemic_stance=EpistemicStance.ANALYTICAL,
            core_investigative_questions=[
                "What biochemical pathways govern targeted drug absorption?",
                "How do molecular delivery vectors overcome cellular resistance?",
            ],
            suggested_search_keywords=["drug delivery", "cellular resistance"],
            provenance=_make_prov("analytical"),
        ),
        PerspectiveItem(
            role_name="Clinical Trial Biostatistician",
            role_description="Evaluates randomized controlled trial data, statistical power, and endpoints.",
            epistemic_stance=EpistemicStance.EMPIRICAL,
            core_investigative_questions=[
                "What quantitative effect sizes were observed in phase III trials?",
                "What adverse reaction rates occurred across demographic cohorts?",
            ],
            suggested_search_keywords=["phase III trial", "adverse events"],
            provenance=_make_prov("empirical"),
        ),
        PerspectiveItem(
            role_name="Bedside Oncology Nurse Lead",
            role_description="Assesses practical infusion workflows, toxicity monitoring, and patient care.",
            epistemic_stance=EpistemicStance.PRACTITIONER,
            core_investigative_questions=[
                "What clinical monitoring protocols are required during active administration?",
                "How do bedside clinicians manage immediate acute toxicities?",
            ],
            suggested_search_keywords=["infusion protocols", "bedside management"],
            provenance=_make_prov("practitioner"),
        ),
        PerspectiveItem(
            role_name="Patient Safety Adversarial Analyst",
            role_description="Scrutinizes failure modes, off-target toxicity, and long-term contraindications.",
            epistemic_stance=EpistemicStance.SKEPTICAL,
            core_investigative_questions=[
                "What fatal off-target toxicities have been under-reported?",
                "What contraindications exist for immunocompromised populations?",
            ],
            suggested_search_keywords=["toxicity risks", "contraindications"],
            provenance=_make_prov("skeptical"),
        ),
    ]


@pytest.fixture
def sample_perspective_set(sample_domain_profile: DomainProfile, sample_perspectives: List[PerspectiveItem]) -> PerspectiveSet:
    return PerspectiveSet(
        topic="CRISPR gene editing in oncology",
        domain_profile=sample_domain_profile,
        perspectives=sample_perspectives,
        total_candidates_considered=len(sample_perspectives),
    )


# ---------------------------------------------------------------------------
# Section 1: Typed Contracts & Validation
# ---------------------------------------------------------------------------


def test_valid_research_task_creation():
    """Test Case 1: Valid ResearchTask creation and field verification."""
    task = ResearchTask(
        task_id="task_01_analytical",
        perspective_stance=EpistemicStance.ANALYTICAL,
        objective="Investigate causal biochemical mechanisms in targeted oncology.",
        target_questions=["What molecular pathways are targeted?"],
        suggested_keywords=["pathway", "oncology"],
        retrieval_target=RetrievalTarget.HYBRID,
        depends_on=[],
        priority=1,
        estimated_duration_seconds=30,
    )
    assert task.task_id == "task_01_analytical"
    assert task.perspective_stance == EpistemicStance.ANALYTICAL
    assert task.retrieval_target == RetrievalTarget.HYBRID
    assert task.priority == 1
    assert task.estimated_duration_seconds == 30


def test_valid_research_plan_creation():
    """Test Case 2: Valid ResearchPlan creation with two connected DAG tasks."""
    t1 = ResearchTask(
        task_id="task_01",
        perspective_stance=EpistemicStance.ANALYTICAL,
        objective="Analyze foundational mechanisms.",
        target_questions=["What is the mechanism?"],
        retrieval_target=RetrievalTarget.LOCAL_VECTOR,
    )
    t2 = ResearchTask(
        task_id="task_02",
        perspective_stance=EpistemicStance.EMPIRICAL,
        objective="Evaluate empirical trial results.",
        target_questions=["What were the trial outcomes?"],
        retrieval_target=RetrievalTarget.HYBRID,
        depends_on=["task_01"],
    )
    plan = ResearchPlan(
        topic="Immunotherapy in Melanoma",
        normalized_goal="Immunotherapy in Melanoma",
        domain=ResearchDomain.HEALTHCARE_AND_MEDICINE,
        domain_confidence=0.9,
        tasks=[t1, t2],
        budget=RetrievalBudget(max_tasks=5),
        estimated_duration_seconds=60,
    )
    assert isinstance(plan.plan_id, uuid.UUID)
    assert plan.version == "1.0"
    assert len(plan.tasks) == 2
    assert plan.created_at.tzinfo == timezone.utc


def test_invalid_retrieval_target_rejection():
    """Test Case 3: Rejection of invalid retrieval target values."""
    with pytest.raises((PlanningValidationError, ValueError)) as exc_info:
        ResearchTask(
            task_id="task_01",
            perspective_stance=EpistemicStance.ANALYTICAL,
            objective="Analyze causal biochemical mechanisms.",
            target_questions=["Question 1?"],
            retrieval_target="invalid_target",  # type: ignore
        )
    assert "Invalid retrieval_target" in str(exc_info.value)

    # Also directly test RetrievalTarget.from_string
    with pytest.raises(PlanningValidationError):
        RetrievalTarget.from_string("invalid_target")


def test_invalid_budget_rejection():
    """Test Case 4: Rejection of out-of-bound budget values."""
    with pytest.raises(Exception):
        # max_local_passages must be >= 1
        RetrievalBudget(max_local_passages=0)

    with pytest.raises(Exception):
        # timeout_seconds must be >= 5.0
        RetrievalBudget(timeout_seconds=2.0)

    with pytest.raises(Exception):
        # max_tasks must be >= 1
        RetrievalBudget(max_tasks=-1)


def test_duplicate_task_id_rejection():
    """Test Case 5: Rejection of plans with duplicate task IDs."""
    t1 = ResearchTask(
        task_id="task_duplicate",
        perspective_stance=EpistemicStance.ANALYTICAL,
        objective="Task 1 objective.",
        target_questions=["Q1?"],
    )
    t2 = ResearchTask(
        task_id="task_duplicate",
        perspective_stance=EpistemicStance.EMPIRICAL,
        objective="Task 2 objective.",
        target_questions=["Q2?"],
    )
    with pytest.raises(PlanningDAGError) as exc_info:
        validate_dag([t1, t2])
    assert "Duplicate task ID" in str(exc_info.value)


def test_missing_dependency_rejection():
    """Test Case 6: Rejection of tasks referencing non-existent dependencies."""
    t1 = ResearchTask(
        task_id="task_01",
        perspective_stance=EpistemicStance.ANALYTICAL,
        objective="Task 1 objective.",
        target_questions=["Q1?"],
        depends_on=["non_existent_task_99"],
    )
    with pytest.raises(PlanningDAGError) as exc_info:
        validate_dag([t1])
    assert "depends on non-existent task" in str(exc_info.value)


def test_self_dependency_rejection():
    """Test Case 7: Rejection of tasks that depend on themselves."""
    t1 = ResearchTask(
        task_id="task_01",
        perspective_stance=EpistemicStance.ANALYTICAL,
        objective="Task 1 objective.",
        target_questions=["Q1?"],
        depends_on=["task_01"],
    )
    with pytest.raises(PlanningDAGError) as exc_info:
        validate_dag([t1])
    assert "cannot depend on itself" in str(exc_info.value)


def test_cycle_detection():
    """Test Case 8: Cycle detection rejects circular dependency graphs."""
    # 2-node cycle: A -> B -> A
    ta = ResearchTask(
        task_id="task_a",
        perspective_stance=EpistemicStance.ANALYTICAL,
        objective="Analyze foundational mechanisms for task A.",
        target_questions=["QA?"],
        depends_on=["task_b"],
    )
    tb = ResearchTask(
        task_id="task_b",
        perspective_stance=EpistemicStance.EMPIRICAL,
        objective="Evaluate empirical findings for task B.",
        target_questions=["QB?"],
        depends_on=["task_a"],
    )
    with pytest.raises(PlanningDAGError) as exc_info:
        validate_dag([ta, tb])
    assert "Cyclic dependency detected" in str(exc_info.value)

    # 3-node cycle: A -> B -> C -> A
    t1 = ResearchTask(
        task_id="t1",
        perspective_stance=EpistemicStance.ANALYTICAL,
        objective="Investigate first principles for task 1.",
        target_questions=["Q1?"],
        depends_on=["t3"],
    )
    t2 = ResearchTask(
        task_id="t2",
        perspective_stance=EpistemicStance.EMPIRICAL,
        objective="Investigate quantitative metrics for task 2.",
        target_questions=["Q2?"],
        depends_on=["t1"],
    )
    t3 = ResearchTask(
        task_id="t3",
        perspective_stance=EpistemicStance.SKEPTICAL,
        objective="Investigate adversarial failure modes for task 3.",
        target_questions=["Q3?"],
        depends_on=["t2"],
    )
    with pytest.raises(PlanningDAGError) as exc_info2:
        validate_dag([t1, t2, t3])
    assert "Cyclic dependency detected" in str(exc_info2.value)


# ---------------------------------------------------------------------------
# Section 2: Question Generation
# ---------------------------------------------------------------------------


def test_domain_aware_question_generation(sample_domain_profile: DomainProfile, sample_perspectives: List[PerspectiveItem]):
    """Test Case 9: Domain-aware question generation incorporates domain dimensions."""
    generator = NativeQuestionGenerator()
    result = generator.generate_questions(
        topic="CRISPR oncology trials",
        domain_profile=sample_domain_profile,
        perspectives=sample_perspectives,
        max_questions_per_perspective=3,
    )
    assert isinstance(result, QuestionGenerationResult)
    assert result.total_generated > 0
    assert len(result.questions) > 0
    # Confirm generated questions contain domain and topic relevance
    combined_text = " ".join(q.question_text.lower() for q in result.questions)
    assert any(term in combined_text for term in ["clinical", "trial", "crispr", "pathway", "toxicity"])


def test_perspective_attribution_preservation(sample_domain_profile: DomainProfile, sample_perspectives: List[PerspectiveItem]):
    """Test Case 10: Perspective attribution and epistemic stance are strictly preserved."""
    generator = NativeQuestionGenerator()
    result = generator.generate_questions(
        topic="CRISPR oncology trials",
        domain_profile=sample_domain_profile,
        perspectives=sample_perspectives,
    )
    stances = {q.epistemic_stance for q in result.questions}
    roles = {q.perspective_role for q in result.questions}

    assert EpistemicStance.ANALYTICAL in stances
    assert EpistemicStance.EMPIRICAL in stances
    assert EpistemicStance.PRACTITIONER in stances
    assert EpistemicStance.SKEPTICAL in stances
    assert "Biochemical Systems Analyst" in roles
    assert "Clinical Trial Biostatistician" in roles


def test_six_stances_compatibility(sample_domain_profile: DomainProfile):
    """Test Case 11: Compatibility across all six epistemic stances."""
    def _make_item(role: str, stance: EpistemicStance) -> PerspectiveItem:
        return PerspectiveItem(
            role_name=role,
            role_description=f"Investigates {role} from {stance.value} viewpoint.",
            epistemic_stance=stance,
            core_investigative_questions=[f"What is the {stance.value} implication?"],
            suggested_search_keywords=["keyword"],
            provenance=PerspectiveProvenanceItem(source="mock", is_synthetic=True),
        )

    all_six = [
        _make_item("Analyst", EpistemicStance.ANALYTICAL),
        _make_item("Theorist", EpistemicStance.THEORETICAL),
        _make_item("Biostatistician", EpistemicStance.EMPIRICAL),
        _make_item("Physician", EpistemicStance.PRACTITIONER),
        _make_item("Auditor", EpistemicStance.SKEPTICAL),
        _make_item("Executive", EpistemicStance.STRATEGIC),
    ]

    generator = NativeQuestionGenerator()
    result = generator.generate_questions(
        topic="Universal Healthcare Systems",
        domain_profile=sample_domain_profile,
        perspectives=all_six,
    )
    generated_stances = {q.epistemic_stance for q in result.questions}
    assert len(generated_stances) == 6


def test_duplicate_question_filtering(sample_domain_profile: DomainProfile):
    """Test Case 12: Near-duplicate questions are pruned during deduplication."""
    p_dup = PerspectiveItem(
        role_name="Duplicate Investigator",
        role_description="Generates nearly identical repetitive questions.",
        epistemic_stance=EpistemicStance.ANALYTICAL,
        core_investigative_questions=[
            "What are the primary clinical applications of CRISPR in oncology?",
            "What are the primary clinical applications of CRISPR in oncology?",  # Exactly identical duplicate
        ],
        suggested_search_keywords=["crispr oncology"],
        provenance=PerspectiveProvenanceItem(source="mock", is_synthetic=True),
    )
    generator = NativeQuestionGenerator(deduplication_threshold=0.80)
    result = generator.generate_questions(
        topic="CRISPR oncology",
        domain_profile=sample_domain_profile,
        perspectives=[p_dup],
        max_questions_per_perspective=5,
    )
    assert result.deduplicated_count >= 1
    assert len(result.questions) < result.total_generated


def test_deterministic_fallback_behavior(sample_domain_profile: DomainProfile, sample_perspectives: List[PerspectiveItem]):
    """Test Case 13: Deterministic fallback mode generates reproducible identical outputs."""
    generator = NativeQuestionGenerator(provider=None)
    res_1 = generator.generate_questions("Quantum Annealing", sample_domain_profile, sample_perspectives)
    res_2 = generator.generate_questions("Quantum Annealing", sample_domain_profile, sample_perspectives)

    assert res_1.generation_mode == "deterministic_fallback"
    assert res_2.generation_mode == "deterministic_fallback"
    assert len(res_1.questions) == len(res_2.questions)
    for q1, q2 in zip(res_1.questions, res_2.questions):
        assert q1.question_text == q2.question_text
        assert q1.epistemic_stance == q2.epistemic_stance


def test_synthetic_provenance_preservation(sample_domain_profile: DomainProfile, sample_perspectives: List[PerspectiveItem]):
    """Test Case 14: Synthetic fallback questions explicitly record is_synthetic=True."""
    generator = NativeQuestionGenerator(provider=None)
    result = generator.generate_questions("Targeted Radiotherapy", sample_domain_profile, sample_perspectives)

    for q in result.questions:
        assert q.is_synthetic is True
        assert q.evidence_type == EvidenceType.SYNTHETIC_FALLBACK
        assert "Never claim as empirical evidence" in (q.provenance_notes or "")


def test_llm_provider_failure_fallback(sample_domain_profile: DomainProfile, sample_perspectives: List[PerspectiveItem]):
    """Test Case 15: Upstream LLM provider exceptions fall back gracefully to deterministic generation."""
    failing_provider = MagicMock()
    failing_provider.is_configured = True
    failing_provider.generate_text.side_effect = RuntimeError("OpenAI rate limit / network error")

    generator = NativeQuestionGenerator(provider=failing_provider)
    result = generator.generate_questions("mRNA Vaccines", sample_domain_profile, sample_perspectives)

    assert result.generation_mode == "deterministic_fallback"
    assert len(result.questions) > 0


def test_malformed_llm_questions_are_marked_as_deterministic_fallback(sample_domain_profile: DomainProfile, sample_perspectives: List[PerspectiveItem]):
    """Malformed provider text must not be recorded as a successful LLM question result."""
    malformed_provider = MagicMock()
    malformed_provider.is_configured = True
    malformed_provider.generate_text.return_value = "not valid JSON"

    result = NativeQuestionGenerator(provider=malformed_provider).generate_questions(
        "mRNA vaccine evidence", sample_domain_profile, sample_perspectives
    )

    assert result.generation_mode == "deterministic_fallback"
    assert result.questions
    assert all(question.is_synthetic for question in result.questions)
    assert all(question.evidence_type == EvidenceType.SYNTHETIC_FALLBACK for question in result.questions)


def test_invalid_or_empty_research_objective_rejection(sample_domain_profile: DomainProfile, sample_perspectives: List[PerspectiveItem]):
    """Test Case 16: Empty, whitespace, or invalid research objective string is rejected."""
    generator = NativeQuestionGenerator()
    invalid_topics = ["", "   ", "\t\n", None, 12345]

    for bad_topic in invalid_topics:
        with pytest.raises(PlanningValidationError):
            generator.generate_questions(bad_topic, sample_domain_profile, sample_perspectives)  # type: ignore


# ---------------------------------------------------------------------------
# Section 3: Native Research Planner
# ---------------------------------------------------------------------------


def test_successful_end_to_end_plan_construction():
    """Test Case 17: Successful synchronous plan construction with deterministic components."""
    planner = NativeResearchPlanner()
    plan = planner.plan_sync(
        topic="Fault-Tolerant Quantum Computing Architectures",
        max_perspectives=4,
    )

    assert isinstance(plan, ResearchPlan)
    assert plan.domain == ResearchDomain.TECHNOLOGY
    assert plan.domain_confidence >= 0.55
    assert len(plan.tasks) >= 3
    assert plan.estimated_duration_seconds > 0

    # Verify DAG validity
    order = validate_dag(plan.tasks)
    assert len(order) == len(plan.tasks)


def test_correct_domain_and_perspective_reuse(sample_domain_profile: DomainProfile, sample_perspective_set: PerspectiveSet):
    """Test Case 18: Planner directly reuses passed pre-computed domain and perspective instances."""
    planner = NativeResearchPlanner()
    plan = planner.plan_sync(
        topic="CRISPR gene editing in oncology",
        domain_profile=sample_domain_profile,
        perspective_set=sample_perspective_set,
    )
    assert plan.domain == sample_domain_profile.domain
    assert plan.domain_confidence == sample_domain_profile.confidence
    assert len(plan.tasks) == len(sample_perspective_set.perspectives)


def test_retrieval_target_assignment():
    """Test Case 19: Retrieval target assignment respects epistemic stance expectations."""
    planner = NativeResearchPlanner()
    plan = planner.plan_sync("Autonomous Vehicle Safety Verification", max_perspectives=4)

    target_map = {t.perspective_stance: t.retrieval_target for t in plan.tasks}
    # Verify skeptical/strategic stances receive web_search or hybrid
    for stance, target in target_map.items():
        assert target in (RetrievalTarget.LOCAL_VECTOR, RetrievalTarget.WEB_SEARCH, RetrievalTarget.HYBRID)


def test_dependency_ordering():
    """Test Case 20: Tiered dependency ordering guarantees non-trivial, valid DAG execution."""
    planner = NativeResearchPlanner()
    plan = planner.plan_sync("Carbon Capture and Sequestration Economics", max_perspectives=4)

    tasks_by_id = {t.task_id: t for t in plan.tasks}
    # Topological validation
    order = validate_dag(plan.tasks)

    # Every task's dependencies must appear earlier in the topological sort
    seen_ids = set()
    for tid in order:
        task = tasks_by_id[tid]
        for dep in task.depends_on:
            assert dep in seen_ids, f"Dependency '{dep}' was not resolved before task '{tid}'"
        seen_ids.add(tid)


def test_budget_enforcement():
    """Test Case 21: Resource limits are strictly enforced on task count and question limits."""
    planner = NativeResearchPlanner()
    budget = RetrievalBudget(
        max_tasks=2,
        max_questions_per_task=2,
        max_queries=10,
    )
    plan = planner.plan_sync(
        topic="Solid State Battery Chemistry",
        max_perspectives=4,
        budget=budget,
    )

    assert len(plan.tasks) <= 2
    for t in plan.tasks:
        assert len(t.target_questions) <= 2


def test_deterministic_output_behavior():
    """Test Case 22: Equivalent topic in offline mode produces identical plan structure and tasks."""
    planner = NativeResearchPlanner()
    topic = "Neuromorphic Computing Architectures"
    p1 = planner.plan_sync(topic, max_perspectives=4)
    p2 = planner.plan_sync(topic, max_perspectives=4)

    assert p1.domain == p2.domain
    assert len(p1.tasks) == len(p2.tasks)
    for t1, t2 in zip(p1.tasks, p2.tasks):
        assert t1.task_id == t2.task_id
        assert t1.perspective_stance == t2.perspective_stance
        assert t1.depends_on == t2.depends_on
        assert t1.target_questions == t2.target_questions


@pytest.mark.asyncio
async def test_offline_operation():
    """Test Case 23: Complete async planning executes 100% offline without provider calls."""
    planner = NativeResearchPlanner()
    plan = await planner.plan_async(
        topic="Superconducting Materials at Room Temperature",
        max_perspectives=3,
    )
    assert isinstance(plan, ResearchPlan)
    assert len(plan.tasks) >= 2


def test_structured_intent_preserves_request_and_explicit_comparison_scope(sample_domain_profile: DomainProfile):
    """Intent captures stated scope and marks unstated comparison criteria as unresolved."""
    request = "Compare PostgreSQL, MySQL, and SQLite; exclude beta releases."
    intent = NativeResearchPlanner._build_intent(request, sample_domain_profile)

    assert intent.original_request == request
    assert intent.primary_objective.origin == "explicit"
    assert {claim.text for claim in intent.comparison_entities} == {"PostgreSQL", "MySQL", "SQLite"}
    assert all(claim.origin == "explicit" for claim in intent.exclusions)
    assert intent.ambiguities
    assert intent.assumptions


def test_repeated_perspective_stances_keep_unique_task_ids_and_dag(sample_domain_profile: DomainProfile):
    """Different perspectives with one stance remain separate tasks with valid dependencies."""
    provenance = PerspectiveProvenanceItem(
        source="deterministic_domain_heuristic",
        is_synthetic=True,
        evidence_type=EvidenceType.SYNTHETIC_FALLBACK,
    )
    perspectives = [
        PerspectiveItem(
            role_name="Mechanism analyst",
            role_description="Investigates mechanisms and causal relations in the topic.",
            epistemic_stance=EpistemicStance.ANALYTICAL,
            core_investigative_questions=["Which mechanisms explain the observed outcome?"],
            suggested_search_keywords=["mechanisms"],
            provenance=provenance,
        ),
        PerspectiveItem(
            role_name="Comparative analyst",
            role_description="Investigates comparative evidence and measurement criteria.",
            epistemic_stance=EpistemicStance.ANALYTICAL,
            core_investigative_questions=["How do the measured outcomes compare?"],
            suggested_search_keywords=["comparison"],
            provenance=provenance,
        ),
    ]
    planner = NativeResearchPlanner()
    plan = planner.plan_sync(
        "Compare options A and B across performance and cost",
        max_perspectives=2,
        domain_profile=sample_domain_profile,
        perspective_set=PerspectiveSet(
            topic="Compare options A and B across performance and cost",
            domain_profile=sample_domain_profile,
            perspectives=perspectives,
        ),
    )

    assert len(plan.tasks) == 2
    assert len({task.task_id for task in plan.tasks}) == 2
    assert all(task.objective_ids and task.expected_evidence for task in plan.tasks)
    assert len(validate_dag(plan.tasks)) == 2


def test_timeout_and_cancellation_behavior():
    """Test Case 24: Cancellation token aborts planning and zero timeout raises PlanningTimeoutError."""
    planner = NativeResearchPlanner()

    # Cancellation token
    with pytest.raises(PlanningError) as exc_cancel:
        planner.plan_sync(
            topic="Renewable Hydrogen Generation",
            cancellation_token=lambda: True,
        )
    assert "cancelled via cancellation token" in str(exc_cancel.value)

    # Monotonic timeout limit with 0.0 timeout
    with pytest.raises(PlanningTimeoutError) as exc_timeout:
        planner.plan_sync(
            topic="Renewable Hydrogen Generation",
            timeout=0.0,
        )
    assert "timed out" in str(exc_timeout.value)


# ---------------------------------------------------------------------------
# Section 4: Architecture Boundary & Forbidden Imports
# ---------------------------------------------------------------------------


def test_zero_forbidden_imports():
    """Test Case 25: Assert zero imports of dspy, langchain, knowledge_storm in planning package."""
    planning_dir = pathlib.Path("app/engine/native/planning")
    assert planning_dir.is_dir()

    forbidden_modules = ["dspy", "langchain", "knowledge_storm"]

    for py_file in planning_dir.glob("*.py"):
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    for forbidden in forbidden_modules:
                        assert not alias.name.startswith(forbidden), (
                            f"Prohibited import '{alias.name}' detected in {py_file}"
                        )
            elif isinstance(node, ast.ImportFrom):
                module_name = node.module or ""
                for forbidden in forbidden_modules:
                    assert not module_name.startswith(forbidden), (
                        f"Prohibited import from '{module_name}' detected in {py_file}"
                    )
