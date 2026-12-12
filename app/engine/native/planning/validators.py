"""AXIOM Native Research Planning Validation Module.

Enforces deterministic Directed Acyclic Graph (DAG) validation, cycle detection,
dependency resolution, self-referential check, and resource budget constraints.
"""

from collections import deque
from typing import Dict, List, Sequence, Set

from app.engine.native.planning.models import (
    PlanningBudgetError,
    PlanningDAGError,
    ResearchPlan,
    ResearchTask,
    RetrievalBudget,
)


def validate_dag(tasks: Sequence[ResearchTask]) -> List[str]:
    """Validate that tasks form a valid Directed Acyclic Graph (DAG) and return topological sort.

    Checks:
    1. At least one task is present.
    2. All task IDs are unique.
    3. No task depends on itself (self-dependency).
    4. All dependencies reference valid, existing task IDs.
    5. The graph contains zero cycles (Kahn's algorithm).

    Args:
        tasks: Sequence of ResearchTask objects.

    Returns:
        List of task_ids in a valid topological execution order.

    Raises:
        PlanningDAGError: If any DAG constraint is violated.
    """
    if not tasks:
        raise PlanningDAGError("Research plan must contain at least one task.")

    task_ids: Set[str] = set()
    id_to_task: Dict[str, ResearchTask] = {}

    for task in tasks:
        tid = task.task_id
        if tid in task_ids:
            raise PlanningDAGError(f"Duplicate task ID detected in plan: '{tid}'.")
        task_ids.add(tid)
        id_to_task[tid] = task

    # Build adjacency list and in-degree counts
    # Edge A -> B means B depends on A (A must execute before B)
    adj: Dict[str, List[str]] = {tid: [] for tid in task_ids}
    in_degree: Dict[str, int] = {tid: 0 for tid in task_ids}

    for task in tasks:
        tid = task.task_id
        for dep in task.depends_on:
            if dep == tid:
                raise PlanningDAGError(
                    f"Self-referential dependency detected: task '{tid}' cannot depend on itself."
                )
            if dep not in task_ids:
                raise PlanningDAGError(
                    f"Invalid dependency reference: task '{tid}' depends on non-existent task '{dep}'."
                )
            adj[dep].append(tid)
            in_degree[tid] += 1

    # Kahn's algorithm for topological sorting and cycle detection
    # Sort initial zero in-degree nodes deterministically by priority, then by task_id
    zero_in_degree = [
        tid for tid, deg in in_degree.items() if deg == 0
    ]
    zero_in_degree.sort(key=lambda t: (id_to_task[t].priority, t))
    queue: deque[str] = deque(zero_in_degree)

    topological_order: List[str] = []

    while queue:
        curr = queue.popleft()
        topological_order.append(curr)

        # Process outgoing neighbors in deterministic order
        neighbors = sorted(adj[curr], key=lambda t: (id_to_task[t].priority, t))
        for neighbor in neighbors:
            in_degree[neighbor] -= 1
            if in_degree[neighbor] == 0:
                queue.append(neighbor)

    if len(topological_order) < len(task_ids):
        # A cycle exists; identify cycle members
        cycle_nodes = sorted(list(task_ids - set(topological_order)))
        raise PlanningDAGError(
            f"Cyclic dependency detected in research plan among tasks: {cycle_nodes}."
        )

    return topological_order


def validate_budget(tasks: Sequence[ResearchTask], budget: RetrievalBudget) -> None:
    """Validate research tasks against allocated resource and retrieval budgets.

    Args:
        tasks: Sequence of ResearchTask objects.
        budget: Configured RetrievalBudget.

    Raises:
        PlanningBudgetError: If any budget constraint is exceeded.
    """
    if len(tasks) > budget.max_tasks:
        raise PlanningBudgetError(
            f"Plan task count ({len(tasks)}) exceeds allocated budget.max_tasks ({budget.max_tasks})."
        )

    total_questions = 0
    for task in tasks:
        q_count = len(task.target_questions)
        if q_count > budget.max_questions_per_task:
            raise PlanningBudgetError(
                f"Task '{task.task_id}' has {q_count} questions, exceeding budget.max_questions_per_task "
                f"({budget.max_questions_per_task})."
            )
        total_questions += q_count

    if total_questions > budget.max_queries:
        raise PlanningBudgetError(
            f"Total investigative questions ({total_questions}) exceeds allocated budget.max_queries "
            f"({budget.max_queries})."
        )


def validate_research_plan(plan: ResearchPlan) -> List[str]:
    """Perform comprehensive validation on a ResearchPlan instance.

    Validates:
    1. Budget constraints.
    2. Directed Acyclic Graph (DAG) integrity and absence of cycles.

    Returns:
        Topologically sorted list of task IDs.
    """
    validate_budget(plan.tasks, plan.budget)
    return validate_dag(plan.tasks)
