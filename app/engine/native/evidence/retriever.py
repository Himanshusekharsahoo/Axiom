"""AXIOM Native Hybrid Retrieval Coordinator.

Coordinates local pgvector document retrieval and external web search across research tasks,
enforcing workspace isolation, budget constraints, partial failure resilience, and safe provenance.
"""

from datetime import datetime, timezone
import html
import hashlib
import inspect
import logging
import math
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple, Union
from urllib.parse import urlparse
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.native.evidence.models import (
    EvidencePassage,
    EvidenceSource,
    EvidenceValidationError,
    EvaluatedEvidenceCollection,
    RetrievalExecutionError,
    SourceType,
)
from app.engine.native.evidence.evaluator import NativeEvidenceEvaluator
from app.engine.native.perspective_discovery.models import EpistemicStance
from app.engine.native.planning.models import (
    ResearchPlan,
    ResearchSourceMode,
    ResearchTask,
    RetrievalBudget,
    RetrievalTarget,
)
from app.services.providers.tavily_provider import TavilySearchProvider
from app.services.retrieval.attribution import extract_page_number
from app.services.retrieval.lexical_search import (
    DEFAULT_MIN_LEXICAL_SCORE,
    NativeLexicalSearchService,
)
from app.services.retrieval.vector_search import (
    EmbeddingCompatibilityError,
    NativeVectorSearchService,
    RetrievalError,
    RetrievedPassage,
    _sanitize_metadata,
)

logger = logging.getLogger("axiom.engine.native.evidence.retriever")

DEFAULT_MIN_SEMANTIC_SIMILARITY: float = 0.25
MAX_WEB_CONTENT_CHARS_PER_SOURCE = 40_000
MAX_WEB_CONTENT_CHARS_PER_EXECUTION = 400_000
MAX_PASSAGES_PER_WEB_SOURCE = 5
MAX_WEB_PASSAGES_PER_EXECUTION = 120
_NON_CONTENT_TAGS = re.compile(r"<(script|style|nav|header|footer|noscript|svg)[^>]*>.*?</\1\s*>", re.I | re.S)
_HTML_TAGS = re.compile(r"<[^>]+>")
_BOILERPLATE_LINE = re.compile(r"^(menu|home|sign in|log in|subscribe|cookie settings|privacy policy|terms of service|all rights reserved)\b", re.I)
_WORD = re.compile(r"[\w'-]{3,}", re.UNICODE)


class NativeHybridRetriever:
    """Coordinates hybrid retrieval across local storage and external web search."""

    def __init__(
        self,
        vector_service: Optional[NativeVectorSearchService] = None,
        web_provider: Optional[TavilySearchProvider] = None,
        lexical_service: Optional[NativeLexicalSearchService] = None,
        is_offline: bool = False,
        is_mock_mode: Optional[bool] = None,
        min_semantic_similarity: float = DEFAULT_MIN_SEMANTIC_SIMILARITY,
        min_lexical_score: float = DEFAULT_MIN_LEXICAL_SCORE,
        source_mode: ResearchSourceMode = ResearchSourceMode.HYBRID,
    ) -> None:
        """Initialize the hybrid retrieval coordinator.

        Args:
            vector_service: NativeVectorSearchService instance for pgvector queries.
            web_provider: TavilySearchProvider for web search queries.
            lexical_service: NativeLexicalSearchService for deterministic lexical retrieval in Mock Mode.
            is_offline: If True, operates in strict offline mode with zero network requests.
            is_mock_mode: Explicit Mock Mode indicator. When None, inferred if vector_service uses MockEmbeddingProvider.
            min_semantic_similarity: Minimum cosine similarity threshold for semantic vector retrieval.
            min_lexical_score: Minimum normalized lexical relevance threshold for Mock Mode retrieval.
        """
        self.vector_service = vector_service or NativeVectorSearchService()
        self.web_provider = web_provider or TavilySearchProvider()
        self.lexical_service = lexical_service or NativeLexicalSearchService()
        self.is_offline = is_offline
        self.is_mock_mode = is_mock_mode
        self.min_semantic_similarity = float(min_semantic_similarity)
        self.min_lexical_score = float(min_lexical_score)
        self.source_mode = ResearchSourceMode(source_mode)
        self._rejected_low_relevance_count: int = 0
        self._local_retrieval_mode: str = "none"
        self._lexical_fallback_reason: Optional[str] = None
        self._local_retrieval_attempted = False

    def set_source_mode(self, source_mode: ResearchSourceMode) -> None:
        """Set the execution contract enforced at every retrieval entry point."""
        self.source_mode = ResearchSourceMode(source_mode)

    def _task_for_source_mode(self, task: ResearchTask) -> ResearchTask:
        target = task.retrieval_target
        if self.source_mode == ResearchSourceMode.KNOWLEDGE_BASE:
            target = RetrievalTarget.LOCAL_VECTOR
        elif self.source_mode == ResearchSourceMode.INTERNET:
            target = RetrievalTarget.WEB_SEARCH
        return task if target == task.retrieval_target else task.model_copy(update={"retrieval_target": target})

    def _should_use_lexical_mode(self) -> bool:
        """Avoid treating mock or unknown embedding spaces as semantic evidence."""
        provider = getattr(self.vector_service, "provider", None)
        provider_name = getattr(provider, "provider_name", None)
        model_name = getattr(provider, "model_name", None)
        dimension = getattr(provider, "dimension", None)
        return (
            bool(self.is_mock_mode)
            or provider_name == "mock"
            or not isinstance(provider_name, str)
            or not provider_name.strip()
            or not isinstance(model_name, str)
            or not model_name.strip()
            or isinstance(dimension, bool)
            or not isinstance(dimension, int)
            or dimension != 1536
        )

    def _lexical_mode_reason(self) -> str:
        provider = getattr(self.vector_service, "provider", None)
        if self.is_mock_mode:
            return "engine_mock_mode"
        if getattr(provider, "provider_name", None) == "mock":
            return "mock_embedding_provider"
        return "semantic_provider_unavailable"

    @staticmethod
    def _task_queries(task: ResearchTask, budget: RetrievalBudget, intent: Any = None) -> List[str]:
        """Keep planned questions intact and add only relevant bounded context."""
        questions = task.target_questions[:budget.max_questions_per_task] or [task.objective]
        candidates: List[Tuple[str, bool]] = []
        if intent is not None:
            candidates.extend(
                (claim.text, getattr(claim, "origin", None) == "explicit")
                for claim in (getattr(intent, "entities", []) or [])[:8]
            )
            candidates.extend(
                (claim.text, getattr(claim, "origin", None) == "explicit")
                for claim in (getattr(intent, "comparison_criteria", []) or [])[:6]
            )
            candidates.extend(
                (claim.text, getattr(claim, "origin", None) == "explicit")
                for claim in (getattr(intent, "constraints", []) or [])[:6]
            )
            for claim in (getattr(intent, "temporal_scope", None), getattr(intent, "geographical_scope", None)):
                if claim is not None:
                    candidates.append((claim.text, getattr(claim, "origin", None) == "explicit"))
        candidates.extend((value, False) for value in task.expected_evidence)
        candidates.extend((value, False) for value in task.suggested_keywords)
        # A narrow deterministic overlap filter avoids appending every planning keyword.
        query_context = f"{task.objective} {' '.join(questions)}"
        context_terms = {token.casefold() for token in _WORD.findall(query_context)}
        keywords: List[str] = []
        for candidate, explicit in candidates:
            if not isinstance(candidate, str) or not candidate.strip():
                continue
            clean = " ".join(candidate.split())
            if len(clean) > 120:
                continue
            terms = {token.casefold() for token in _WORD.findall(clean)}
            if explicit or clean.casefold() in query_context.casefold() or terms.intersection(context_terms):
                if clean.casefold() not in {item.casefold() for item in keywords}:
                    keywords.append(clean)
            if len(keywords) >= 3:
                break
        result: List[str] = []
        seen: Set[str] = set()
        for question in questions:
            clean = " ".join(question.split())
            additions = [kw for kw in keywords if kw.casefold() not in clean.casefold()]
            query = " ".join([clean, *additions]) if additions else clean
            identity = NativeHybridRetriever._query_identity(query)
            if clean and identity not in seen:
                seen.add(identity)
                result.append(query)
        return result

    @staticmethod
    def _query_identity(query: str) -> str:
        """Conservatively normalize case, whitespace, and terminal punctuation for local reuse."""
        return re.sub(r"\s+", " ", query).strip().casefold().rstrip(" ?.!")

    @staticmethod
    def create_acquisition_state() -> Dict[str, Any]:
        """Create bounded, job-local state for query/source reuse and acquisition accounting."""
        return {
            "query_cache": {}, "source_cache": {}, "retained_content_chars": 0,
            "retained_passages": 0, "retained_passage_chars": 0, "operations_dispatched": 0,
            "failed_operations": 0,
            "preliminary_status": "not_attempted", "preliminary_operations": 0,
            "adaptive_rounds_started": 0, "adaptive_queries_executed": 0,
            "adaptive_investigated_gap_ids": [], "adaptive_executed_queries": [],
        }

    @staticmethod
    def _extract_relevant_passages(content: str, query: str, objective: str) -> List[str]:
        """Extract exact, relevant text fragments from provider-extracted content."""
        return NativeHybridRetriever._rank_relevant_fragments(
            NativeHybridRetriever._source_text_segments(content), query, objective
        )

    @staticmethod
    def _source_text_segments(content: str) -> List[str]:
        """Normalize provider text into bounded substantive source fragments."""
        cleaned = _NON_CONTENT_TAGS.sub(" ", content or "")
        cleaned = html.unescape(_HTML_TAGS.sub(" ", cleaned)).replace("\r", "\n")
        fragments = [" ".join(line.split()) for line in re.split(r"\n+|(?<=[.!?])\s+(?=[A-Z0-9])", cleaned)]
        return [
            fragment for fragment in fragments
            if len(fragment) >= 45 and not _BOILERPLATE_LINE.match(fragment)
        ][:1_000]

    @staticmethod
    def _rank_relevant_fragments(fragments: Sequence[str], query: str, objective: str) -> List[str]:
        """Rank already-extracted source text for one query without reprocessing the source."""
        terms = {token.casefold() for token in _WORD.findall(f"{query} {objective}")}
        candidates: List[Tuple[float, int, str]] = []
        for index, fragment in enumerate(fragments):
            words = {token.casefold() for token in _WORD.findall(fragment)}
            overlap = len(words & terms) / max(1, len(terms))
            # Keep substantive passages even at zero lexical overlap as a conservative fallback.
            if overlap > 0 or len(fragment) >= 120:
                candidates.append((overlap, index, fragment[:MAX_WEB_CONTENT_CHARS_PER_SOURCE]))
        candidates.sort(key=lambda item: (-item[0], item[1]))
        selected: List[str] = []
        seen: Set[str] = set()
        for _, _, fragment in candidates:
            key = " ".join(fragment.casefold().split())
            if key in seen:
                continue
            seen.add(key)
            selected.append(fragment)
            if len(selected) >= MAX_PASSAGES_PER_WEB_SOURCE:
                break
        return selected

    @staticmethod
    def _canonical_web_url(url: str) -> str:
        """Normalize only host casing and fragments; retain meaningful URL parameters."""
        parsed = urlparse(url.strip())
        return parsed._replace(scheme=parsed.scheme.lower(), netloc=parsed.netloc.lower(), fragment="").geturl()

    @staticmethod
    def _reuse_exact_evidence(passages: List[EvidencePassage]) -> List[EvidencePassage]:
        """Reuse exact source-version passages while retaining every query/task relationship."""
        unique: List[EvidencePassage] = []
        positions: Dict[Tuple[str, str], int] = {}
        for passage in passages:
            source_key = (
                f"local:{passage.source.workspace_id}:{passage.source.document_id}:{passage.source.chunk_id}"
                if passage.source.source_type == SourceType.LOCAL_DOCUMENT
                else f"web:{passage.metadata.get('canonical_source_id') or passage.source.url}"
            )
            content_hash = hashlib.sha256(" ".join(passage.text.split()).encode("utf-8")).hexdigest()
            key = (source_key, content_hash)
            if key not in positions:
                positions[key] = len(unique)
                unique.append(passage)
                continue
            index = positions[key]
            canonical = unique[index]
            merged = dict(canonical.metadata)
            for field, value in (
                ("queries", passage.metadata.get("queries") or [passage.query]),
                ("task_ids", passage.metadata.get("task_ids") or [passage.metadata.get("task_id")]),
                ("objective_ids", passage.metadata.get("objective_ids")),
                ("task_objectives", passage.metadata.get("task_objectives")),
            ):
                values = list(merged.get(field, []))
                candidates = value if isinstance(value, list) else [value]
                for candidate in candidates:
                    if candidate and candidate not in values:
                        values.append(candidate)
                merged[field] = values
            unique[index] = canonical.model_copy(update={"metadata": merged})
        return unique

    @staticmethod
    def _fuse_modalities(
        local: List[EvidencePassage], web: List[EvidencePassage]
    ) -> List[EvidencePassage]:
        """Apply deterministic reciprocal-rank fusion without conflating raw score scales."""
        ranked: List[Tuple[float, int, int, EvidencePassage]] = []
        for modality_rank, candidates in enumerate((local, web)):
            for index, passage in enumerate(candidates, start=1):
                ranked.append((1.0 / (60 + index), modality_rank, index, passage))
        ranked.sort(key=lambda item: (-item[0], item[1], item[2]))
        return [
            passage.model_copy(update={
                "metadata": {
                    **passage.metadata,
                    "modality_rank": rank,
                    "fusion_score": round(score, 8),
                }
            })
            for score, _, rank, passage in ranked
        ]

    async def retrieve_for_plan_async(
        self,
        plan: ResearchPlan,
        session: Optional[AsyncSession] = None,
        workspace_id: Optional[Union[uuid.UUID, str]] = None,
        project_id: Optional[Union[uuid.UUID, str]] = None,
        cancellation_token: Optional[Callable[[], bool]] = None,
        timeout: Optional[float] = None,
        allowed_document_ids: Optional[Sequence[uuid.UUID]] = None,
        acquisition_state: Optional[Dict[str, Any]] = None,
        initial_passages: Optional[Sequence[EvidencePassage]] = None,
        intent: Any = None,
        operations_left: Optional[int] = None,
    ) -> EvaluatedEvidenceCollection:
        """Execute hybrid retrieval for all tasks in a ResearchPlan.

        Args:
            plan: Validated ResearchPlan containing research tasks and budget.
            session: AsyncSession for authorized local vector queries.
            workspace_id: Authorized tenant workspace UUID.
            project_id: Optional project filter UUID.
            cancellation_token: Callable returning True if execution should abort.
            timeout: Maximum allowed execution time in seconds.

        Returns:
            EvaluatedEvidenceCollection containing normalized passages and retrieval statistics.
        """
        self._check_cancellation(cancellation_token)

        budget = plan.budget or RetrievalBudget()
        ws_uuid = self._parse_uuid(workspace_id) if workspace_id else None
        proj_uuid = self._parse_uuid(project_id) if project_id else None

        acquisition_state = acquisition_state if acquisition_state is not None else self.create_acquisition_state()
        all_passages: List[EvidencePassage] = [
            passage for passage in (initial_passages or [])
            if not (
                self.source_mode == ResearchSourceMode.INTERNET
                and passage.source.source_type == SourceType.LOCAL_DOCUMENT
            )
        ]
        all_warnings: List[str] = []

        queries_executed = 0
        operation_budget_left = budget.max_queries if operations_left is None else max(0, operations_left)
        total_local = 0
        total_web = 0
        self._rejected_low_relevance_count = 0
        lexical_mode = self._should_use_lexical_mode()
        lexical_reason = self._lexical_mode_reason() if lexical_mode else None
        self._local_retrieval_mode = "none"
        self._lexical_fallback_reason = None
        self._local_retrieval_attempted = False

        # Allocate actual modality-call capacity fairly so a hybrid question cannot
        # consume more than its share before later objectives receive a query.
        effective_tasks = [self._task_for_source_mode(task) for task in plan.tasks]
        num_tasks = len(effective_tasks)
        task_queries = [self._task_queries(task, budget, intent=intent or plan.intent) for task in effective_tasks]
        task_costs: List[List[int]] = []
        for task, queries in zip(effective_tasks, task_queries):
            use_local = (
                task.retrieval_target in (RetrievalTarget.LOCAL_VECTOR, RetrievalTarget.HYBRID)
                or (
                    self.is_offline and task.retrieval_target == RetrievalTarget.WEB_SEARCH
                    and self.source_mode != ResearchSourceMode.INTERNET
                    and session is not None and ws_uuid is not None
                )
            )
            use_web = (
                task.retrieval_target in (RetrievalTarget.WEB_SEARCH, RetrievalTarget.HYBRID)
                and not self.is_offline and budget.max_web_results > 0
                and self.web_provider is not None
                and bool(getattr(self.web_provider, "is_configured", False))
                and bool(getattr(self.web_provider, "allow_live_execution", True))
            )
            costs = []
            for query in queries:
                key_base = (
                    self._query_identity(query), str(ws_uuid) if ws_uuid else "none",
                    str(proj_uuid) if proj_uuid else "none",
                    ",".join(sorted(str(value) for value in (allowed_document_ids or []))),
                    self.is_offline,
                )
                cache = acquisition_state.get("query_cache", {})
                cost = int(
                    use_local and session is not None and ws_uuid is not None
                    and ("local",) + key_base not in cache
                ) + int(use_web and ("web",) + key_base not in cache)
                costs.append(cost)
            task_costs.append(costs)
        task_quotas = [0] * num_tasks
        operation_slots = min(budget.max_queries, operation_budget_left)
        logical_slots = budget.max_queries
        while operation_slots >= 0 and logical_slots > 0:
            progressed = False
            for task_index, costs in enumerate(task_costs):
                next_index = task_quotas[task_index]
                if next_index >= len(costs) or logical_slots <= 0:
                    continue
                cost = costs[next_index]
                if cost > operation_slots:
                    continue
                task_quotas[task_index] += 1
                operation_slots -= cost
                logical_slots -= 1
                progressed = True
            if not progressed:
                break

        # Execute tasks in plan order respecting balanced per-task quotas
        for t_idx, task in enumerate(effective_tasks):
            self._check_cancellation(cancellation_token)

            # Check if query budget exhausted
            if queries_executed >= budget.max_queries:
                all_warnings.append(
                    f"Retrieval budget max_queries ({budget.max_queries}) reached; skipping remaining tasks."
                )
                break

            q_budget = min(task_quotas[t_idx], budget.max_queries - queries_executed)
            if q_budget <= 0:
                if task_queries[t_idx] and any(task_costs[t_idx]):
                    all_warnings.append(
                        f"Provider-operation budget prevented retrieval for task '{task.task_id}'."
                    )
                continue

            operations_before = int(acquisition_state.get("operations_dispatched", 0))
            task_passages, task_warnings, q_count = await self.retrieve_for_task_async(
                task=task,
                budget=budget,
                session=session,
                workspace_id=ws_uuid,
                project_id=proj_uuid,
                queries_left=q_budget,
                allowed_document_ids=allowed_document_ids,
                cancellation_token=cancellation_token,
                acquisition_state=acquisition_state,
                intent=intent or plan.intent,
                operations_left=operation_budget_left,
            )

            queries_executed += q_count
            operation_budget_left = max(
                0,
                operation_budget_left
                - (int(acquisition_state.get("operations_dispatched", 0)) - operations_before),
            )
            all_passages.extend(task_passages)
            all_warnings.extend(task_warnings)

        if self._lexical_fallback_reason == "embedding_compatibility_rejected":
            all_warnings.append(
                "Incompatible embedding metadata was rejected; workspace-scoped lexical retrieval was used instead."
            )
        elif self._local_retrieval_attempted and lexical_mode and lexical_reason == "semantic_provider_unavailable":
            all_warnings.append(
                "Semantic embeddings are unavailable; workspace-scoped lexical retrieval was used instead."
            )
        elif self._local_retrieval_attempted and lexical_reason == "mock_embedding_provider" and self.is_mock_mode is False:
            all_warnings.append(
                "A mock embedding provider is configured outside engine Mock Mode; local retrieval used lexical matching."
            )

        all_passages = self._reuse_exact_evidence(all_passages)

        # Count canonical execution-scoped evidence sources after reuse.
        source_counts: Dict[str, int] = {"local_document": 0, "web": 0, "unique_domains": 0}
        unique_domains: Set[str] = set()

        for p in all_passages:
            if p.source.source_type == SourceType.LOCAL_DOCUMENT:
                total_local += 1
                source_counts["local_document"] += 1
            elif p.source.source_type == SourceType.WEB:
                total_web += 1
                source_counts["web"] += 1
            if p.source.domain:
                unique_domains.add(p.source.domain)

        source_counts["unique_domains"] = len(unique_domains)

        retrieval_stats = {
            "total_retrieved": len(all_passages),
            "total_local": total_local,
            "total_web": total_web,
            "queries_executed": queries_executed,
            "provider_operations_dispatched": int(acquisition_state.get("operations_dispatched", 0)),
            "provider_operations_budget": int(acquisition_state.get("provider_operations_budget", budget.max_queries)),
            "acquisition_failures": int(acquisition_state.get("failed_operations", 0)),
            "retained_provider_content_chars": int(acquisition_state.get("retained_content_chars", 0)),
            "retained_web_passages": int(acquisition_state.get("retained_passages", 0)),
            "retained_web_passage_chars": int(acquisition_state.get("retained_passage_chars", 0)),
            "preliminary_discovery_status": acquisition_state.get("preliminary_status", "not_attempted"),
            "preliminary_discovery_operations": int(acquisition_state.get("preliminary_operations", 0)),
            "adaptive_rounds_started": int(acquisition_state.get("adaptive_rounds_started", 0)),
            "adaptive_queries_executed": int(acquisition_state.get("adaptive_queries_executed", 0)),
            "adaptive_investigated_gap_ids": list(acquisition_state.get("adaptive_investigated_gap_ids", [])),
            "adaptive_executed_queries": list(acquisition_state.get("adaptive_executed_queries", [])),
            "max_queries_budget": budget.max_queries,
            "is_offline_mode": self.is_offline,
            "mock_mode_active": bool(self.is_mock_mode) or getattr(
                getattr(self.vector_service, "provider", None), "provider_name", None
            ) == "mock",
            "lexical_fallback_reason": self._lexical_fallback_reason,
            "local_retrieval_mode": self._local_retrieval_mode if self._local_retrieval_attempted else "none",
            "rejected_low_relevance_count": self._rejected_low_relevance_count,
            "min_relevance_threshold": (
                self.min_lexical_score
                if self._local_retrieval_mode in ("lexical_bm25", "lexical_fallback")
                else self.min_semantic_similarity if self._local_retrieval_mode == "vector_cosine" else None
            ),
        }

        collection = EvaluatedEvidenceCollection(
            objective=plan.normalized_goal,
            plan_id=plan.plan_id,
            passages=all_passages,
            retrieval_stats=retrieval_stats,
            source_counts=source_counts,
            warnings=all_warnings,
            metadata={
                "retrieved_at": datetime.now(timezone.utc).isoformat(),
                "plan_version": plan.version,
                "domain": plan.domain.value,
            },
        )
        # Existing evaluator is now active for transparent heuristic quality signals.
        # Exact execution-scoped source reuse above avoids dropping independent corroboration here.
        evaluated = NativeEvidenceEvaluator().evaluate_collection(
            collection, deduplicate=False, detect_contradictions=False
        )
        return self._order_for_coverage(evaluated)

    @staticmethod
    def _order_for_coverage(collection: EvaluatedEvidenceCollection) -> EvaluatedEvidenceCollection:
        """Order high-relevance evidence first while using near-ties for objective/source coverage."""
        remaining = list(collection.passages)
        selected: List[EvidencePassage] = []
        seen_objectives: Set[str] = set()
        seen_sources: Set[str] = set()
        seen_modalities: Set[str] = set()
        while remaining:
            scored = []
            for passage in remaining:
                evaluation = collection.evaluations.get(passage.evidence_id)
                relevance = evaluation.relevance_score if evaluation and evaluation.relevance_score is not None else 0.0
                authority = evaluation.source_authority_score if evaluation and evaluation.source_authority_score is not None else 0.0
                strength = evaluation.evidence_strength_score if evaluation and evaluation.evidence_strength_score is not None else 0.0
                objectives = set(passage.metadata.get("objective_ids", []))
                acquisition_level = passage.metadata.get("acquisition_level")
                completeness = 1 if acquisition_level in (
                    "provider_extracted_content", "provider_extracted_content_partial"
                ) else 0
                if passage.source.source_type == SourceType.LOCAL_DOCUMENT:
                    source_key = str(passage.source.document_id or passage.metadata.get("canonical_source_id"))
                else:
                    # URLs on the same host are conservatively treated as one source family.
                    source_key = str(passage.source.domain or passage.metadata.get("canonical_source_id"))
                modality = passage.source.source_type.value
                fusion = float(passage.metadata.get("fusion_score") or 0.0)
                scored.append((passage, relevance, authority, strength, objectives, source_key, modality, fusion, completeness))
            best_relevance = max(row[1] for row in scored)
            near_ties = [row for row in scored if row[1] >= best_relevance - 0.05]
            chosen = max(
                near_ties,
                key=lambda row: (
                    len(row[4] - seen_objectives),
                    int(row[5] not in seen_sources),
                    int(row[6] not in seen_modalities),
                    row[8],
                    row[1],
                    row[2],
                    row[3],
                    row[7],
                ),
            )
            passage = chosen[0]
            metadata = dict(passage.metadata)
            metadata["selection_rank"] = len(selected) + 1
            metadata["selection_objectives_new"] = sorted(chosen[4] - seen_objectives)
            metadata["selection_source_new"] = chosen[5] not in seen_sources
            selected.append(passage.model_copy(update={"metadata": metadata}))
            seen_objectives.update(chosen[4])
            seen_sources.add(chosen[5])
            seen_modalities.add(chosen[6])
            remaining.remove(passage)
        return collection.model_copy(update={"passages": selected})

    async def retrieve_for_task_async(
        self,
        task: ResearchTask,
        budget: RetrievalBudget,
        session: Optional[AsyncSession] = None,
        workspace_id: Optional[uuid.UUID] = None,
        project_id: Optional[uuid.UUID] = None,
        queries_left: int = 10,
        allowed_document_ids: Optional[Sequence[uuid.UUID]] = None,
        cancellation_token: Optional[Callable[[], bool]] = None,
        acquisition_state: Optional[Dict[str, Any]] = None,
        intent: Any = None,
        operations_left: Optional[int] = None,
    ) -> Tuple[List[EvidencePassage], List[str], int]:
        """Execute retrieval for an individual ResearchTask respecting target routing.

        Returns:
            Tuple of (passages, warnings, queries_executed).
        """
        passages: List[EvidencePassage] = []
        warnings: List[str] = []
        queries_executed = 0

        task = self._task_for_source_mode(task)
        target = task.retrieval_target
        # Queries to issue: prioritize target questions, supplemented by task objective
        acquisition_state = acquisition_state if acquisition_state is not None else self.create_acquisition_state()
        inquiry_queries = self._task_queries(task, budget, intent=intent)
        task_operations_left = operations_left

        for q in inquiry_queries:
            self._check_cancellation(cancellation_token)
            if queries_executed >= queries_left:
                warnings.append(f"Query limit reached for task '{task.task_id}'.")
                break

            q_clean = q.strip()
            if not q_clean:
                continue

            # Route 1: Local Vector Retrieval (also fallback when offline + WEB_SEARCH if local session exists)
            use_local_route = (
                target in (RetrievalTarget.LOCAL_VECTOR, RetrievalTarget.HYBRID)
                or (self.is_offline and self.source_mode != ResearchSourceMode.INTERNET and target == RetrievalTarget.WEB_SEARCH and session is not None and workspace_id is not None)
            )
            local_res: List[EvidencePassage] = []
            web_res: List[EvidencePassage] = []
            cache = acquisition_state.setdefault("query_cache", {})
            workspace_key = str(workspace_id) if workspace_id else "none"
            project_key = str(project_id) if project_id else "none"
            corpus_key = ",".join(sorted(str(value) for value in (allowed_document_ids or [])))
            query_key = (self._query_identity(q_clean), workspace_key, project_key, corpus_key, self.is_offline)
            local_key = ("local",) + query_key
            web_key = ("web",) + query_key
            web_will_run = (
                target in (RetrievalTarget.WEB_SEARCH, RetrievalTarget.HYBRID)
                and not self.is_offline
                and budget.max_web_results > 0
                and self.web_provider is not None
                and bool(getattr(self.web_provider, "is_configured", False))
                and bool(getattr(self.web_provider, "allow_live_execution", True))
            )
            needed_operations = int(
                use_local_route and session is not None and workspace_id is not None and local_key not in cache
            ) + int(web_will_run and web_key not in cache)
            if task_operations_left is not None and needed_operations > task_operations_left:
                warnings.append(
                    f"Provider-operation budget reached for task '{task.task_id}'; remaining retrieval was skipped."
                )
                break
            if use_local_route:
                if local_key in cache:
                    local_res = self._associate_reused_passages(cache[local_key], task, q_clean)
                    local_err = None
                else:
                    if session is not None and workspace_id is not None:
                        acquisition_state["operations_dispatched"] = int(acquisition_state.get("operations_dispatched", 0)) + 1
                    local_res, local_err = await self._execute_local_retrieval(
                        session=session,
                        workspace_id=workspace_id,
                        project_id=project_id,
                        query=q_clean,
                        top_k=budget.max_local_passages,
                        stance=task.perspective_stance,
                        task_id=task.task_id,
                        allowed_document_ids=allowed_document_ids,
                        objective_ids=task.objective_ids,
                        task_objective=task.objective,
                    )
                    if local_err is None:
                        cache[local_key] = local_res
                if local_err:
                    warnings.append(local_err)
                    if local_err.startswith("Local vector search error"):
                        acquisition_state["failed_operations"] = int(
                            acquisition_state.get("failed_operations", 0)
                        ) + 1

            # Route 2: Web Search Retrieval
            if target in (RetrievalTarget.WEB_SEARCH, RetrievalTarget.HYBRID):
                web_key = ("web",) + query_key
                if web_key in cache:
                    web_res = self._associate_reused_passages(cache[web_key], task, q_clean)
                    web_err = None
                else:
                    web_res, web_err = await self._execute_web_retrieval(
                        query=q_clean,
                        max_results=budget.max_web_results,
                        stance=task.perspective_stance,
                        task_id=task.task_id,
                        objective_ids=task.objective_ids,
                        task_objective=task.objective,
                        acquisition_state=acquisition_state,
                    )
                    if web_err is None:
                        cache[web_key] = web_res
                if web_err:
                    warnings.append(web_err)

            passages.extend(self._fuse_modalities(local_res, web_res))
            queries_executed += 1
            if task_operations_left is not None:
                # Count actual modality calls, not just the shared textual query.
                # Cache hits consume no provider budget.
                task_operations_left = max(0, task_operations_left - needed_operations)

        return passages, warnings, queries_executed

    @staticmethod
    def _associate_reused_passages(
        passages: Sequence[EvidencePassage], task: ResearchTask, query: str
    ) -> List[EvidencePassage]:
        """Copy cached execution-local evidence while adding this task's provenance links."""
        associated: List[EvidencePassage] = []
        for passage in passages:
            metadata = dict(passage.metadata)
            for key, values in (
                ("task_ids", [task.task_id]),
                ("objective_ids", list(task.objective_ids)),
                ("task_objectives", [task.objective]),
                ("queries", [query]),
            ):
                merged = list(metadata.get(key, []))
                for value in values:
                    if value and value not in merged:
                        merged.append(value)
                metadata[key] = merged
            associated.append(passage.model_copy(update={"metadata": metadata, "query": query}))
        return associated

    # -----------------------------------------------------------------------
    # Local Vector Execution
    # -----------------------------------------------------------------------

    @staticmethod
    def _supports_exclude_chunk_ids(fn: Any) -> bool:
        """Check cleanly whether target search callable accepts exclude_chunk_ids."""
        try:
            sig = inspect.signature(fn)
            return (
                "exclude_chunk_ids" in sig.parameters
                or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            )
        except (TypeError, ValueError):
            return False

    async def _execute_local_retrieval(
        self,
        session: Optional[AsyncSession],
        workspace_id: Optional[uuid.UUID],
        project_id: Optional[uuid.UUID],
        query: str,
        top_k: int,
        stance: EpistemicStance,
        task_id: str,
        exclude_chunk_ids: Optional[Sequence[Union[uuid.UUID, str]]] = None,
        allowed_document_ids: Optional[Sequence[uuid.UUID]] = None,
        objective_ids: Optional[Sequence[str]] = None,
        task_objective: Optional[str] = None,
    ) -> Tuple[List[EvidencePassage], Optional[str]]:
        """Safely execute local vector retrieval with tenant boundary enforcement."""
        if session is None or workspace_id is None:
            return [], f"Task '{task_id}': local_vector skipped because database session or workspace_id is not provided."

        try:
            self._local_retrieval_attempted = True
            use_lexical = self._should_use_lexical_mode()
            top_k_bounded = min(top_k, 20)
            fallback_warning: Optional[str] = None

            if use_lexical:
                reason = self._lexical_mode_reason()
                if reason == "semantic_provider_unavailable" or (
                    reason == "mock_embedding_provider" and self.is_mock_mode is False
                ):
                    self._lexical_fallback_reason = reason
                self._local_retrieval_mode = (
                    "lexical_bm25" if reason in ("engine_mock_mode", "mock_embedding_provider")
                    else "lexical_fallback"
                )
                lex_kwargs: Dict[str, Any] = {
                    "session": session,
                    "workspace_id": workspace_id,
                    "query": query,
                    "project_id": project_id,
                    "top_k": top_k_bounded,
                    "min_score": self.min_lexical_score,
                    "enforce_workspace_context": True,
                    "allowed_document_ids": allowed_document_ids,
                }
                if exclude_chunk_ids and self._supports_exclude_chunk_ids(self.lexical_service.search_async):
                    lex_kwargs["exclude_chunk_ids"] = exclude_chunk_ids
                lex_result = await self.lexical_service.search_async(**lex_kwargs)
                matched_passages = lex_result.passages
                self._rejected_low_relevance_count += lex_result.rejected_below_threshold
                retrieval_method = "lexical_bm25"
            else:
                self._local_retrieval_mode = "vector_cosine"
                vec_kwargs: Dict[str, Any] = {
                    "session": session,
                    "workspace_id": workspace_id,
                    "query": query,
                    "project_id": project_id,
                    "top_k": top_k_bounded,
                    "enforce_workspace_context": True,
                    "allowed_document_ids": allowed_document_ids,
                }
                if exclude_chunk_ids and self._supports_exclude_chunk_ids(self.vector_service.search_async):
                    vec_kwargs["exclude_chunk_ids"] = exclude_chunk_ids
                try:
                    vec_result = await self.vector_service.search_async(**vec_kwargs)
                except EmbeddingCompatibilityError:
                    # Never compare incompatible vector spaces; lexical search remains workspace/corpus scoped.
                    self._local_retrieval_mode = "lexical_fallback"
                    self._lexical_fallback_reason = "embedding_compatibility_rejected"
                    lex_result = await self.lexical_service.search_async(
                        session=session,
                        workspace_id=workspace_id,
                        query=query,
                        project_id=project_id,
                        top_k=top_k_bounded,
                        min_score=self.min_lexical_score,
                        enforce_workspace_context=True,
                        allowed_document_ids=allowed_document_ids,
                    )
                    matched_passages = lex_result.passages
                    self._rejected_low_relevance_count += lex_result.rejected_below_threshold
                    retrieval_method = "lexical_bm25"
                    fallback_warning = (
                        f"Task '{task_id}': incompatible embedding metadata rejected; used scoped lexical retrieval."
                    )
                else:
                    matched_passages = []
                    for p in vec_result.passages:
                        if p.similarity_score < self.min_semantic_similarity:
                            self._rejected_low_relevance_count += 1
                            continue
                        matched_passages.append(p)
                    retrieval_method = "vector_cosine"

            passages: List[EvidencePassage] = []
            for p in matched_passages:
                page_number = extract_page_number(p.chunk_metadata)
                prov_payload: Dict[str, Any] = {
                    "filename": p.document_filename,
                    "original_filename": p.document_filename,
                    "resolved_title": p.document_title,
                    "origin_project_id": str(p.project_id),
                    "chunk_index": p.chunk_index,
                    "token_count": p.token_count,
                    "retrieval_method": retrieval_method,
                    "metadata": p.chunk_metadata,
                    "canonical_source_id": f"local:{p.workspace_id}:{p.document_id}",
                    "passage_identity": f"local:{p.workspace_id}:{p.document_id}:{p.chunk_id}",
                }
                if page_number is not None:
                    prov_payload["page_number"] = page_number

                source = EvidenceSource(
                    source_type=SourceType.LOCAL_DOCUMENT,
                    document_id=p.document_id,
                    chunk_id=p.chunk_id,
                    workspace_id=p.workspace_id,
                    project_id=project_id or p.project_id,
                    title=p.document_title or p.document_filename or "Workspace Document",
                    domain="local_vault",
                    provenance_metadata=_sanitize_metadata(prov_payload),
                )
                passages.append(
                    EvidencePassage(
                        evidence_id=f"ev_local_{p.chunk_id.hex[:10]}",
                        text=p.text,
                        source=source,
                        retrieval_score=p.similarity_score,
                        retrieval_method=retrieval_method,
                        perspective_stance=stance,
                        query=query,
                        metadata={
                            "distance": p.distance,
                            "task_id": task_id,
                            "task_ids": [task_id],
                            "queries": [query],
                            "retrieval_method": retrieval_method,
                            "objective_ids": list(objective_ids or []),
                            "task_objectives": [task_objective] if task_objective else [],
                            "canonical_source_id": f"local:{p.workspace_id}:{p.document_id}",
                            "passage_identity": f"local:{p.workspace_id}:{p.document_id}:{p.chunk_id}",
                            "content_hash": hashlib.sha256(" ".join(p.text.split()).encode("utf-8")).hexdigest(),
                            "query_purpose": "planned_investigation",
                        },
                    )
                )
            return passages, fallback_warning
        except Exception as exc:
            logger.warning("Local vector retrieval failed for task '%s' (query: %s): %s", task_id, query[:50], exc)
            return [], f"Local vector search error on task '{task_id}': {exc}"

    # -----------------------------------------------------------------------
    # Web Search Execution
    # -----------------------------------------------------------------------

    async def _execute_web_retrieval(
        self,
        query: str,
        max_results: int,
        stance: EpistemicStance,
        task_id: str,
        objective_ids: Optional[Sequence[str]] = None,
        task_objective: Optional[str] = None,
        acquisition_state: Optional[Dict[str, Any]] = None,
    ) -> Tuple[List[EvidencePassage], Optional[str]]:
        """Safely execute web search with offline guarding and error resilience."""
        if self.source_mode == ResearchSourceMode.KNOWLEDGE_BASE:
            return [], "Web retrieval excluded by the Knowledge Base-only source mode."
        if self.is_offline:
            return [], "Web retrieval unavailable because Mock Mode is offline."

        if max_results <= 0:
            return [], f"Task '{task_id}': Web search skipped because the result budget is zero."

        if self.web_provider is None or not getattr(self.web_provider, "is_configured", False):
            return [], "Web retrieval unavailable because the Tavily provider is not configured."

        if not bool(getattr(self.web_provider, "allow_live_execution", True)):
            return [], "Web retrieval unavailable because real-provider execution is not authorized."

        try:
            acquisition_state = acquisition_state if acquisition_state is not None else self.create_acquisition_state()
            acquisition_state["operations_dispatched"] = int(acquisition_state.get("operations_dispatched", 0)) + 1
            outbound_query = " ".join(str(query).split())[:160]
            if len(outbound_query) < 3:
                return [], "Web retrieval skipped because no bounded query could be formed."
            results = await self.web_provider.search_async(
                query=outbound_query,
                max_results=min(max_results, 15),
                include_raw_content=True,
            )
            # Capture successful provider retrieval time before content processing.
            retrieved_at = datetime.now(timezone.utc)

            passages: List[EvidencePassage] = []
            metadata_only_count = 0
            resource_limited_count = 0
            for item in results:
                raw_url = item.get("url", "")
                parsed_netloc = urlparse(raw_url).netloc.lower() if raw_url else "unknown_web"
                canonical_url = self._canonical_web_url(raw_url) if raw_url else ""

                provider_raw = item.get("raw_content")
                provider_raw = provider_raw if isinstance(provider_raw, str) else ""
                raw_available = bool(provider_raw.strip())
                raw_truncated = bool(item.get("raw_content_truncated"))
                excerpt_truncated = bool(item.get("description_truncated"))
                retained_limit = min(
                    MAX_WEB_CONTENT_CHARS_PER_SOURCE,
                    max(0, MAX_WEB_CONTENT_CHARS_PER_EXECUTION - int(acquisition_state.get("retained_content_chars", 0))),
                )
                retained_raw = provider_raw[:retained_limit]
                truncated = raw_truncated or len(provider_raw) > len(retained_raw)
                source_cache = acquisition_state.setdefault("source_cache", {})
                source_version = hashlib.sha256(retained_raw.encode("utf-8")).hexdigest() if retained_raw else ""
                source_cache_key = (canonical_url, source_version) if source_version else None
                cached_source = source_cache.get(source_cache_key) if source_cache_key else None
                if retained_raw:
                    if cached_source:
                        fragments = self._rank_relevant_fragments(
                            cached_source["segments"], query, task_objective or ""
                        )
                        retained_raw = cached_source["content"]
                        acquisition_level = cached_source["acquisition_level"]
                        acquisition_method = cached_source["acquisition_method"]
                        content_status = cached_source["content_status"]
                    else:
                        acquisition_state["retained_content_chars"] = int(acquisition_state.get("retained_content_chars", 0)) + len(retained_raw)
                        segments = self._source_text_segments(retained_raw)
                        fragments = self._rank_relevant_fragments(segments, query, task_objective or "")
                        source_cache[source_cache_key] = {
                            "content": retained_raw,
                            "segments": segments,
                            "acquisition_level": "provider_extracted_content_partial" if truncated else "provider_extracted_content",
                            "acquisition_method": "tavily_raw_content",
                            "content_status": "partial_content" if truncated else "content_available",
                        }
                    acquisition_level = "provider_extracted_content_partial" if truncated else "provider_extracted_content"
                    acquisition_method = "tavily_raw_content"
                    content_status = "partial_content" if truncated else "content_available"
                    if not fragments:
                        excerpt = item.get("description", "")
                        if not excerpt and item.get("snippets"):
                            excerpt = " ".join(str(value) for value in item["snippets"] if isinstance(value, str))
                        excerpt = " ".join(str(excerpt).split())[:2_000] if excerpt else ""
                        if len(excerpt) >= 40:
                            fragments = [excerpt]
                            acquisition_level = "search_result_excerpt"
                            acquisition_method = "tavily_search_result"
                            content_status = "snippet_fallback"
                            acquisition_state["retained_content_chars"] = min(
                                MAX_WEB_CONTENT_CHARS_PER_EXECUTION,
                                int(acquisition_state.get("retained_content_chars", 0)) + len(excerpt),
                            )
                else:
                    excerpt = item.get("description", "")
                    if not excerpt and item.get("snippets"):
                        excerpt = " ".join(str(value) for value in item["snippets"] if isinstance(value, str))
                    excerpt = " ".join(str(excerpt).split())[:2_000] if excerpt else ""
                    fragments = [excerpt] if len(excerpt) >= 40 else []
                    if fragments:
                        acquisition_state["retained_content_chars"] = min(
                            MAX_WEB_CONTENT_CHARS_PER_EXECUTION,
                            int(acquisition_state.get("retained_content_chars", 0)) + len(excerpt),
                        )
                    acquisition_level = "search_result_excerpt" if fragments else "metadata_only"
                    acquisition_method = "tavily_search_result"
                    content_status = "snippet_fallback" if fragments else "content_unavailable"
                remaining_passages = max(
                    0, MAX_WEB_PASSAGES_PER_EXECUTION - int(acquisition_state.get("retained_passages", 0))
                )
                fragments = fragments[:remaining_passages]
                if not fragments:
                    if remaining_passages == 0:
                        resource_limited_count += 1
                    else:
                        metadata_only_count += 1
                    continue

                raw_score = item.get("score")
                try:
                    provider_score = float(raw_score)
                    score_available = math.isfinite(provider_score)
                except (TypeError, ValueError):
                    provider_score = 0.0
                    score_available = False
                if not score_available:
                    provider_score = 0.0

                content_hash = hashlib.sha256((retained_raw or " ".join(fragments)).encode("utf-8")).hexdigest()
                source_id = hashlib.sha256(canonical_url.encode("utf-8")).hexdigest()[:24]
                source = EvidenceSource(
                    source_type=SourceType.WEB,
                    url=raw_url,
                    title=item.get("title", "Untitled Web Result"),
                    domain=parsed_netloc,
                    retrieved_at=retrieved_at,
                    publication_date=item.get("published_date"),
                    provenance_metadata=_sanitize_metadata(
                        {
                            "raw_score": provider_score if score_available else None,
                            "provider_score_available": score_available,
                            "query": query,
                            "canonical_source_id": source_id,
                            "acquisition_method": acquisition_method,
                            "acquisition_level": acquisition_level,
                            "content_status": content_status,
                            "content_hash": content_hash,
                            "raw_content_available": raw_available,
                            "content_truncated": truncated,
                            "excerpt_truncated": excerpt_truncated,
                            "provider_excerpt": item.get("description"),
                            "extraction_limitations": (
                                "Provider-returned content was truncated; completeness is not established."
                                if truncated else
                                "Provider-returned extracted content; completeness of the destination page is not established."
                            ) if acquisition_method == "tavily_raw_content" else (
                                "Raw content was unavailable or unusable; the provider search excerpt is a fallback."
                            ),
                            "source_version": content_hash,
                        }
                    ),
                )

                for passage_index, body_text in enumerate(fragments):
                    if int(acquisition_state.get("retained_passages", 0)) >= MAX_WEB_PASSAGES_PER_EXECUTION:
                        break
                    remaining_chars = MAX_WEB_CONTENT_CHARS_PER_EXECUTION - int(
                        acquisition_state.get("retained_passage_chars", 0)
                    )
                    if remaining_chars <= 0:
                        resource_limited_count += 1
                        break
                    body_text = body_text[:min(4_000, remaining_chars)]
                    if len(body_text) < 40:
                        resource_limited_count += 1
                        break
                    passage_hash = hashlib.sha256(" ".join(body_text.split()).encode("utf-8")).hexdigest()
                    passage_truncated = len(body_text) < len(fragments[passage_index])
                    ev_id = f"ev_web_{hashlib.sha256((canonical_url + content_hash + passage_hash).encode('utf-8')).hexdigest()[:20]}"
                    passages.append(EvidencePassage(
                        evidence_id=ev_id,
                        text=body_text,
                        source=source,
                        retrieval_score=max(0.0, min(1.0, provider_score)),
                        retrieval_method="tavily_web",
                        perspective_stance=stance,
                        query=query,
                        metadata={
                            "task_id": task_id,
                            "task_ids": [task_id],
                            "queries": [query],
                            "objective_ids": list(objective_ids or []),
                            "task_objectives": [task_objective] if task_objective else [],
                            "url": raw_url,
                            "canonical_source_id": source_id,
                            "content_hash": content_hash,
                            "passage_content_hash": passage_hash,
                            "passage_identity": ev_id,
                            "acquisition_level": acquisition_level,
                            "acquisition_method": acquisition_method,
                            "source_content_hash": content_hash,
                            "source_version": content_hash,
                            "content_truncated": truncated,
                            "passage_truncated": passage_truncated,
                            "passage_index": passage_index,
                            "source_independence_key": parsed_netloc,
                        },
                    ))
                    acquisition_state["retained_passages"] = int(acquisition_state.get("retained_passages", 0)) + 1
                    acquisition_state["retained_passage_chars"] = int(
                        acquisition_state.get("retained_passage_chars", 0)
                    ) + len(body_text)
            warning_parts = []
            if metadata_only_count:
                warning_parts.append(f"{metadata_only_count} result(s) had metadata but no usable content")
            if resource_limited_count:
                warning_parts.append(f"resource limits prevented retaining {resource_limited_count} result(s)")
            if not results:
                warning_parts.append("Tavily returned no relevant results")
            warning = f"Task '{task_id}': " + "; ".join(warning_parts) + "." if warning_parts else None
            return passages, warning
        except Exception as exc:
            if acquisition_state is not None:
                acquisition_state["failed_operations"] = int(acquisition_state.get("failed_operations", 0)) + 1
            reason = {
                "ProviderTimeoutError": "provider_timeout",
                "ProviderRateLimitError": "provider_rate_limited",
                "ProviderAuthenticationError": "provider_authentication_failed",
                "ProviderConfigurationError": "provider_configuration_or_authorization",
                "ProviderConnectionError": "provider_connection_failed",
            }.get(type(exc).__name__, "provider_request_failed")
            logger.warning("Web search retrieval failed for task '%s': %s", task_id, reason)
            return [], f"Web retrieval unavailable: {reason}."

    # -----------------------------------------------------------------------
    # Helpers
    # -----------------------------------------------------------------------

    @staticmethod
    def _check_cancellation(token: Optional[Callable[[], bool]]) -> None:
        if token and token():
            raise RetrievalExecutionError("Retrieval execution was cancelled via cancellation token.")

    @staticmethod
    def _parse_uuid(val: Any) -> uuid.UUID:
        if isinstance(val, uuid.UUID):
            return val
        if isinstance(val, str):
            try:
                return uuid.UUID(val.strip())
            except ValueError:
                pass
        raise EvidenceValidationError(f"Invalid UUID value: {val!r}")
