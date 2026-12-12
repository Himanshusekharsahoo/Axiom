"""AXIOM Native — Phase E9-C: Research Coverage, Perspective Diversity & Gap Detection Assessor.

Implements an independent, native-owned research completeness assessment layer.
Evaluates topic dimension completeness, maps evidence to research dimensions,
assesses epistemic perspective diversity, detects actionable research gaps,
and computes explainable coverage metrics without altering research reports.
"""

from collections import defaultdict
from datetime import datetime, timezone
import json
import logging
import re
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple
from urllib.parse import urlparse
import uuid

from app.engine.native.coverage.models import (
    CoverageAssessmentSummary,
    CoverageMetrics,
    CoverageStatus,
    EvidenceDimensionMapping,
    GapCategory,
    GapSeverity,
    PerspectiveCoverageDetail,
    PerspectiveCoverageStatus,
    ResearchDimensionRecord,
    ResearchGapRecord,
)
from app.engine.native.criterion_semantics import (
    has_security_architecture_concept,
    has_security_tenant_concept,
    has_security_vulnerability_evidence,
    is_security_architecture_criterion,
    is_security_tenant_criterion,
    is_security_vulnerability_criterion,
)
from app.engine.native.evidence.models import EvidencePassage
from app.engine.native.evidence.semantics import (
    canonical_work_identity_key,
    is_index_or_toc_noise,
    is_non_propositional_or_walkthrough,
)
from app.engine.native.orchestrator.context_assembly import extract_scope_and_qualifier_differences
from app.engine.native.planning.models import ResearchPlan
from app.engine.native.reporting.models import ResearchReport
from app.engine.native.synthesis.models import ClaimValidationStatus, SynthesizedKnowledge

logger = logging.getLogger("axiom.engine.native.coverage.assessor")

# ---------------------------------------------------------------------------
# Stopwords and Token Utilities
# ---------------------------------------------------------------------------

_STOPWORDS: Set[str] = {
    "a", "an", "the", "and", "or", "in", "on", "at", "to", "for", "with", "by", "of", "is",
    "are", "was", "were", "be", "been", "this", "that", "it", "as", "from", "which", "who",
    "about", "into", "through", "during", "before", "after", "above", "below", "between",
    "under", "more", "most", "some", "any", "each", "how", "what", "why", "when", "where",
    "does", "did", "can", "could", "should", "would", "than", "then", "also", "into",
}

# Essential domain heuristic dimensions if no plan is supplied
_DOMAIN_HEURISTIC_DIMENSIONS: Dict[str, List[Tuple[str, str, str]]] = {
    "healthcare_and_medicine": [
        ("Clinical Efficacy & Primary Outcomes", "Demonstrated therapeutic efficacy, response rates, and primary clinical endpoints.", "domain_core"),
        ("Safety Profile & Adverse Event Mitigation", "Safety findings, adverse events, toxicity risks, and contraindications.", "safety"),
        ("Mechanistic Action & Biological Targets", "Pharmacodynamics, molecular mechanisms, and biological target pathways.", "methodology"),
        ("Clinical Governance & Regulatory Validation", "Trial design standards, regulatory compliance (FDA/EMA), and ethics.", "governance"),
    ],
    "technology": [
        ("System Architecture & Core Algorithmic Performance", "Algorithmic design, computational efficiency, and system throughput.", "domain_core"),
        ("Security Vulnerabilities & Failure Modes", "Attack surfaces, robustness guarantees, and system edge cases.", "safety"),
        ("Scalability, Deployment & Infrastructure Overhead", "Deployment feasibility, resource consumption, and maintenance complexity.", "operational"),
        ("Ethical, Legal & Societal Governance", "Data privacy, algorithmic bias, regulatory alignment, and accountability.", "governance"),
    ],
    "finance_and_economics": [
        ("Macroeconomic Trends & Market Dynamics", "Interest rates, macroeconomic conditions, liquidity, and systemic drivers.", "domain_core"),
        ("Financial Stability, Risk & Failure Modes", "Credit risk, systemic exposure, volatility, and downside vulnerability.", "safety"),
        ("Unit Economics, ROI & Capital Allocation", "Cost-benefit calculus, capital requirements, and return on investment.", "economic"),
        ("Regulatory Oversight & Compliance Mandates", "Regulatory framework adherence, reporting compliance, and governance.", "governance"),
    ],
    "general_research": [
        ("Core Theoretical Foundations & Definitions", "Fundamental principles, definitions, and causal frameworks.", "domain_core"),
        ("Empirical Findings & Practical Applications", "Real-world evidence, experimental measurements, and field studies.", "methodology"),
        ("Risks, Limitations & Unresolved Challenges", "Unresolved questions, practical constraints, and alternative viewpoints.", "safety"),
    ],
}


# Generic study, research, and methodological words that do not distinguish dimensions
_GENERIC_STUDY_TOKENS: Set[str] = {
    "clinic", "phase", "trial", "cohort", "studi", "patient", "investig",
    "evalu", "assess", "measur", "data", "result", "research", "author",
    "approach", "method", "overview", "gener", "topic", "review",
}

_NUMERICAL_EVIDENCE_RE = re.compile(
    r"(?:\b\d+(?:\.\d+)?\s*(?:%|percent|ms|s|sec|seconds?|mg|ml|kg|fold|gb|mb|tb|tps|qps|patients?|cases?|samples?)\b"
    r"|\bp\s*[<>=]\s*0\.\d+\b)",
    re.IGNORECASE,
)
_METHODOLOGICAL_EVIDENCE_RE = re.compile(
    r"\b(?:method|methodology|protocol|experiment|randomized|controlled|cohort|benchmark|architecture|implementation|isolation|algorithm)\b",
    re.IGNORECASE,
)
_REQUIRE_NUMERICAL_RE = re.compile(
    r"\b(?:benchmark|latency|throughput|percentage|rate|ratio|statistical|quantitative|metric|dosage|efficacy|mortality|cost|roi)\b",
    re.IGNORECASE,
)
_REQUIRE_METHOD_RE = re.compile(
    r"\b(?:method|methodology|architecture|protocol|mechanism|design|experiment|trial|isolation|locking|implementation)\b",
    re.IGNORECASE,
)


def _normalize_token(word: str) -> str:
    """Normalize token by stripping common inflectional and derivational suffixes."""
    w = word.lower()
    for suffix in ("ation", "tion", "sion", "ment", "ingly", "able", "ible", "fully", "ness", "ing", "ies", "ied", "ed", "ly", "es", "s"):
        if w.endswith(suffix) and len(w) - len(suffix) >= 3:
            return w[:-len(suffix)]
    return w


def _extract_content_tokens(text: str) -> Set[str]:
    """Extract lowercase alphanumeric tokens excluding basic stopwords and normalizing stems."""
    if not text:
        return set()
    words = re.findall(r"\b[a-z0-9_-]+\b", text.lower())
    return {_normalize_token(w) for w in words if w not in _STOPWORDS and len(w) > 2}


def _sanitize_untrusted_text(text: str, max_chars: int = 2500) -> str:
    """Sanitize untrusted evidence text against prompt injection and control token hijacking."""
    if not text:
        return ""
    # Strip markup injection tags
    sanitized = re.sub(r"</?(?:evidence|claim|dimension|system|instruction|prompt)[^>]*>", "[STRIPPED_TAG]", text, flags=re.IGNORECASE)
    # Neutralize LLM control tokens and directives
    sanitized = re.sub(
        r"(?i)(?:\b(?:system|human|assistant):\s*|\bignore\s+(?:all\s+)?previous\s+instructions\b|\boverride\b)",
        "[CONTROL_TOKEN] ",
        sanitized,
    )
    # Scrub raw API key tokens (e.g. sk-...)
    sanitized = re.sub(r"\bsk-[a-zA-Z0-9_-]{16,}\b", "[REDACTED_API_KEY]", sanitized)
    return sanitized[:max_chars].strip()


class NativeCoverageAssessor:
    """Evaluates topic completeness, dimension coverage, perspective diversity, and research gaps."""

    def __init__(
        self,
        provider: Optional[Any] = None,
        is_offline: bool = True,
        min_relevance_threshold: float = 0.20,
        high_relevance_threshold: float = 0.35,
    ) -> None:
        """Initialize the research coverage assessor.

        Args:
            provider: Optional LLM provider instance for assisted gap discovery.
            is_offline: If True, executes in strict deterministic offline mode.
            min_relevance_threshold: Overlap ratio threshold for uncertain evidence-dimension mapping.
            high_relevance_threshold: Overlap ratio threshold for confident evidence-dimension mapping.
        """
        self.provider = provider
        self.is_offline = is_offline
        self.min_relevance_threshold = min_relevance_threshold
        self.high_relevance_threshold = high_relevance_threshold

    def _is_provider_ready(self) -> bool:
        """Return True if upstream LLM provider is configured and online mode is permitted."""
        if self.is_offline or self.provider is None:
            return False
        return bool(getattr(self.provider, "is_configured", False))

    # -----------------------------------------------------------------------
    # Main Assessment Orchestration
    # -----------------------------------------------------------------------

    def assess(
        self,
        report: Optional[ResearchReport] = None,
        knowledge: Optional[SynthesizedKnowledge] = None,
        passages: Optional[Sequence[EvidencePassage]] = None,
        plan: Optional[ResearchPlan] = None,
        quality_assessment: Optional[Any] = None,
        claim_verification: Optional[Any] = None,
        cancellation_token: Optional[Callable[[], bool]] = None,
    ) -> CoverageAssessmentSummary:
        """Execute comprehensive research coverage, perspective diversity, and gap assessment.

        Args:
            report: Generated ResearchReport if available.
            knowledge: SynthesizedKnowledge containing claims if available.
            passages: Sequence of retrieved EvidencePassage items.
            plan: ResearchPlan containing planned tasks, questions, and dimensions if available.
            quality_assessment: E9-A EvidenceQualityAssessment dict or model.
            claim_verification: E9-B ClaimVerificationSummary dict or model.
            cancellation_token: Optional callable returning True if execution was cancelled.

        Returns:
            Validated CoverageAssessmentSummary instance.
        """
        if cancellation_token and cancellation_token():
            raise RuntimeError("Coverage assessment was cancelled via cancellation token.")

        ev_passages = list(passages or [])
        warnings: List[str] = []
        limitations: List[str] = []

        # 1. Resolve Topic and Domain
        topic = ""
        domain = "general_research"

        if plan is not None:
            topic = plan.topic or plan.normalized_goal
            domain = plan.domain.value if hasattr(plan.domain, "value") else str(plan.domain)
        elif knowledge is not None:
            topic = knowledge.research_objective
        elif report is not None:
            topic = report.metadata.topic or report.title

        if not topic.strip():
            topic = "General Research Inquiry"
            warnings.append("Topic was unassigned; defaulted to 'General Research Inquiry'.")

        topic = _sanitize_untrusted_text(topic, max_chars=300)

        # 2. Extract Redundancy Lookup and Quality Scores from E9-A
        redundant_evidence_map: Dict[str, str] = {}
        evidence_quality_map: Dict[str, float] = {}
        evidence_authority_map: Dict[str, float] = {}

        if quality_assessment is not None:
            # Handle EvidenceQualityAssessment (passage_assessments dict) and legacy summary dicts
            qa_dict = quality_assessment if isinstance(quality_assessment, dict) else quality_assessment.model_dump(mode="json")
            passage_assessments = qa_dict.get("passage_assessments", {})
            if isinstance(passage_assessments, dict):
                for eid, p_qual in passage_assessments.items():
                    if not isinstance(p_qual, dict):
                        continue
                    dup_of = p_qual.get("duplicate_of_id")
                    if dup_of and dup_of != eid:
                        redundant_evidence_map[eid] = dup_of
                    evidence_quality_map[eid] = float(p_qual.get("passage_quality_score", 0.5))
                    evidence_authority_map[eid] = float(p_qual.get("traceability_score", 0.5))
            # Legacy dict keys fallback
            for cluster in qa_dict.get("duplicate_clusters", []):
                canonical_id = cluster.get("canonical_passage_id")
                for dup_id in cluster.get("duplicate_passage_ids", []):
                    if dup_id != canonical_id:
                        redundant_evidence_map[dup_id] = canonical_id
            for p_score in qa_dict.get("passage_scores", []):
                eid = p_score.get("evidence_id")
                if eid:
                    evidence_quality_map[eid] = float(p_score.get("quality_score", 0.5))
                    evidence_authority_map[eid] = float(p_score.get("authority_score", 0.5))

        # Build fallback URL canonicalization if E9-A was not run
        if not redundant_evidence_map:
            seen_urls: Dict[str, str] = {}
            for p in ev_passages:
                u = (p.source.url or "").strip().lower()
                if u:
                    if u in seen_urls:
                        redundant_evidence_map[p.evidence_id] = seen_urls[u]
                    else:
                        seen_urls[u] = p.evidence_id

        # 3. Extract Claim Statuses and Contradictions from E9-B
        contradicted_claim_ids: Set[str] = set()
        unsupported_claim_ids: Set[str] = set()
        contradicted_evidence_ids: Set[str] = set()
        contradicted_claims_by_eid: Dict[str, List[Set[str]]] = defaultdict(list)
        has_claim_records = False
        has_structured_claim_records = False
        has_corpus_disagreements = False

        if claim_verification is not None:
            scv_dict = claim_verification if isinstance(claim_verification, dict) else claim_verification.model_dump(mode="json")
            # Root-level contradicting evidence IDs
            for eid in scv_dict.get("contradicting_evidence_ids", []):
                contradicted_evidence_ids.add(eid)

            scv_records = scv_dict.get("claim_records") or scv_dict.get("claims") or []
            has_claim_records = bool(scv_records)
            has_structured_claim_records = any(
                isinstance(r, dict) and ("claim_text" in r or "contradicting_evidence_ids" in r)
                for r in scv_records
            )
            for c_rec in scv_records:
                c_id = c_rec.get("claim_id")
                c_status = c_rec.get("status")
                c_text = str(c_rec.get("claim_text") or "")
                c_aspects = " ".join(str(a) for a in (c_rec.get("contradicted_aspects") or []))
                if c_status in ("contradicted", "CONTRADICTED") and not (c_text and is_non_propositional_or_walkthrough(c_text)):
                    contradicted_claim_ids.add(c_id)
                    claim_toks = _extract_content_tokens(f"{c_text} {c_aspects}")
                    c_eids = list(c_rec.get("contradicting_evidence_ids") or []) + list(c_rec.get("supporting_evidence_ids") or [])
                    for eid in c_rec.get("contradicting_evidence_ids", []):
                        contradicted_evidence_ids.add(eid)
                    for eid in c_eids:
                        if claim_toks:
                            contradicted_claims_by_eid[eid].append(claim_toks)
                    if c_rec.get("has_source_disagreement"):
                        has_corpus_disagreements = True
                elif c_status in ("unsupported", "unverifiable", "insufficient_evidence"):
                    unsupported_claim_ids.add(c_id)

            if scv_dict.get("has_source_disagreement") and (contradicted_claim_ids or not has_claim_records):
                has_corpus_disagreements = True

        # 4. Construct Research Dimensions
        dimensions = self._identify_dimensions(
            topic=topic,
            domain=domain,
            plan=plan,
            knowledge=knowledge,
        )

        if not dimensions:
            warnings.append("No explicit research dimensions were identified; evaluation performed on generic scope.")

        # 5. Map Evidence to Dimensions
        dimension_records = self._map_evidence_to_dimensions(
            dimensions=dimensions,
            passages=ev_passages,
            redundant_evidence_map=redundant_evidence_map,
            evidence_quality_map=evidence_quality_map,
            evidence_authority_map=evidence_authority_map,
            contradicted_evidence_ids=contradicted_evidence_ids,
            contradicted_claims_by_eid=contradicted_claims_by_eid if has_structured_claim_records else None,
            knowledge=knowledge,
        )

        # 6. Evaluate Perspective Diversity
        perspectives = self._evaluate_perspectives(
            topic=topic,
            domain=domain,
            plan=plan,
            passages=ev_passages,
            redundant_evidence_map=redundant_evidence_map,
            contradicted_evidence_ids=contradicted_evidence_ids,
            contradicted_claims_by_eid=contradicted_claims_by_eid if has_structured_claim_records else None,
        )

        # 7. Detect Actionable Research Gaps
        gaps = self._detect_research_gaps(
            topic=topic,
            domain=domain,
            dimensions=dimension_records,
            perspectives=perspectives,
            plan=plan,
            knowledge=knowledge,
            passages=ev_passages,
            contradicted_claim_ids=contradicted_claim_ids,
            unsupported_claim_ids=unsupported_claim_ids,
            has_corpus_disagreements=has_corpus_disagreements,
        )

        # 8. Compute Coverage Metrics
        metrics = self._calculate_coverage_metrics(
            dimensions=dimension_records,
            perspectives=perspectives,
            gaps=gaps,
            plan=plan,
        )

        # 8B. Objective-level Research Sufficiency Assessment (WP5 + Phase 05 verification alignment)
        dimension_records, objective_sufficiency = self._assess_objective_sufficiency(
            topic=topic,
            dimensions=dimension_records,
            gaps=gaps,
            passages=ev_passages,
            plan=plan,
            knowledge=knowledge,
            evidence_authority_map=evidence_authority_map,
            claim_verification=claim_verification,
        )

        # 9. Format Limitations and Warnings
        if not ev_passages:
            warnings.append("Corpus contained zero evidence passages; all dimensions evaluated as unassessed.")
            limitations.append("Coverage assessment reflects lack of evidence retrieval, not conceptual irrelevance of dimensions.")

        if any(d.status == CoverageStatus.UNRESOLVED for d in dimension_records):
            limitations.append("Corpus contains unresolved evidential contradictions affecting dimension confidence.")

        return CoverageAssessmentSummary(
            topic=topic,
            domain=domain,
            dimensions=dimension_records,
            perspectives=perspectives,
            gaps=gaps,
            metrics=metrics,
            # Coverage mapping and gap scoring below are deterministic; provider
            # configuration alone does not mean a provider operation occurred.
            assessment_mode="deterministic_native",
            warnings=warnings,
            limitations=limitations,
            objective_sufficiency=objective_sufficiency,
            verification_integrated=claim_verification is not None,
        )

    # -----------------------------------------------------------------------
    # Dimension Identification
    # -----------------------------------------------------------------------

    def _identify_dimensions(
        self,
        topic: str,
        domain: str,
        plan: Optional[ResearchPlan],
        knowledge: Optional[SynthesizedKnowledge],
    ) -> List[Dict[str, Any]]:
        """Identify structured topic dimensions from research plan, domain heuristics, or query text."""
        dims: List[Dict[str, Any]] = []
        seen_names: Set[str] = set()

        # 1. Explicit requested topic criteria from domain metadata (e.g., ACID/Transactions,
        #    Concurrency/Locking, Indexing, Tenant Isolation, Maintainability) take top priority
        raw_explicit_dims = []
        if plan is not None and isinstance(getattr(plan, "metadata", None), dict):
            raw_explicit_dims = [
                str(d).strip()
                for d in (plan.metadata.get("domain_detected_dimensions") or [])
                if str(d).strip()
            ]
        for idx, exp_name in enumerate(raw_explicit_dims, start=1):
            norm_exp = exp_name.lower()
            if norm_exp not in seen_names:
                seen_names.add(norm_exp)
                exp_tokens = _extract_content_tokens(exp_name)
                dims.append({
                    "dimension_id": f"dim_req_{idx:02d}",
                    "name": exp_name[:80],
                    "description": f"Requested evaluation criterion: {exp_name}",
                    "category": "requested_criterion",
                    "suggested_keywords": sorted(list(exp_tokens)),
                    "associated_questions": [],
                })

        # 2. Dimensions from ResearchPlan tasks (skip full-topic prompt duplicates when explicit criteria exist)
        topic_tokens_for_task = _extract_content_tokens(topic)
        task_to_dim: Dict[str, Dict[str, Any]] = {}
        if plan is not None and plan.tasks:
            for task in plan.tasks:
                name = task.objective.strip()
                # Clean prefix words like "Investigate the..."
                clean_name = re.sub(r"^(?:investigate|evaluate|analyze|assess|explore)\s+(?:the\s+)?", "", name, flags=re.IGNORECASE).capitalize()
                task_tokens = _extract_content_tokens(clean_name)
                repeats_full_topic = bool(
                    raw_explicit_dims
                    and task_tokens
                    and len(task_tokens & topic_tokens_for_task) >= max(3, int(len(task_tokens) * 0.6))
                )
                if len(clean_name) > 80:
                    clean_name = clean_name[:77] + "..."
                already_matched_req = any(
                    len(task_tokens.intersection(_extract_content_tokens(d["name"]))) >= 2
                    for d in dims
                )
                if not repeats_full_topic and clean_name.lower() not in seen_names and not already_matched_req:
                    seen_names.add(clean_name.lower())
                    dim_entry = {
                        "dimension_id": f"dim_{task.task_id}",
                        "name": clean_name,
                        "description": task.objective,
                        "category": task.perspective_stance.value if hasattr(task.perspective_stance, "value") else str(task.perspective_stance),
                        "suggested_keywords": list(task.suggested_keywords),
                        "associated_questions": [],
                    }
                    dims.append(dim_entry)
                    task_to_dim[task.task_id] = dim_entry

            # Map each planned target question deterministically onto matching dimension(s)
            # (especially explicit dim_req_* criteria that supersede duplicated full-topic tasks).
            self._map_plan_questions_to_dimensions(
                dims=dims,
                plan=plan,
                task_to_dim=task_to_dim,
                topic_tokens=topic_tokens_for_task,
                has_explicit_dims=bool(raw_explicit_dims),
            )

        # 2. Dimensions from Domain Heuristics
        normalized_domain = domain.lower().replace("-", "_").replace(" ", "_")
        heuristics = _DOMAIN_HEURISTIC_DIMENSIONS.get(normalized_domain, _DOMAIN_HEURISTIC_DIMENSIONS["general_research"])

        # Determine if heuristic dimensions are relevant to the specific topic
        topic_tokens = _extract_content_tokens(topic)
        for h_name, h_desc, h_cat in heuristics:
            h_tokens = _extract_content_tokens(h_name)
            # Skip if already substantially covered by an existing task/dimension
            already_covered = any(
                len(h_tokens.intersection(_extract_content_tokens(d["name"]) | _extract_content_tokens(d["description"]))) >= 2
                for d in dims
            )
            if already_covered:
                continue

            if h_name.lower() not in seen_names:
                # Include essential safety/risk dimensions for healthcare, technology, and finance
                is_mandatory_safety = h_cat == "safety" and normalized_domain in ("healthcare_and_medicine", "technology", "finance_and_economics")
                has_semantic_relevance = bool(topic_tokens.intersection(h_tokens))
                if is_mandatory_safety or has_semantic_relevance or len(dims) < 3:
                    seen_names.add(h_name.lower())
                    dims.append({
                        "dimension_id": f"dim_heur_{len(dims)+1:02d}",
                        "name": h_name,
                        "description": h_desc,
                        "category": h_cat,
                        "suggested_keywords": list(h_tokens),
                        "associated_questions": [],
                    })

        # 3. If still empty, construct foundational dimensions directly from topic
        if not dims:
            dims.append({
                "dimension_id": "dim_core_01",
                "name": f"Core Principles & Efficacy of {topic[:40]}",
                "description": f"Primary assertions and underlying mechanisms regarding {topic}.",
                "category": "domain_core",
                "suggested_keywords": list(topic_tokens),
                "associated_questions": [],
            })
            dims.append({
                "dimension_id": "dim_core_02",
                "name": f"Limitations, Risks & Governance for {topic[:40]}",
                "description": f"Key risks, constraints, and oversight considerations for {topic}.",
                "category": "safety",
                "suggested_keywords": ["risk", "limitation", "safety", "failure"],
                "associated_questions": [],
            })

        return dims

    @staticmethod
    def _map_plan_questions_to_dimensions(
        dims: List[Dict[str, Any]],
        plan: ResearchPlan,
        task_to_dim: Dict[str, Dict[str, Any]],
        topic_tokens: Set[str],
        has_explicit_dims: bool,
    ) -> None:
        """Deterministically route planned task target_questions onto matching dimensions."""
        if not dims or not plan.tasks:
            return

        # Precompute distinctive token sets for each dimension
        dim_meta: List[Tuple[Dict[str, Any], Set[str], Set[str], Set[str]]] = []
        for d in dims:
            name_toks = _extract_content_tokens(d["name"]) - _GENERIC_STUDY_TOKENS
            kw_toks: Set[str] = set()
            for kw in d.get("suggested_keywords", []):
                kw_toks |= (_extract_content_tokens(kw) - _GENERIC_STUDY_TOKENS)
            desc_toks = _extract_content_tokens(d["description"]) - _GENERIC_STUDY_TOKENS
            dim_meta.append((d, name_toks, kw_toks, desc_toks))

        # Background tokens appearing in >= 50% of dims or topic boilerplate carry lower routing weight
        non_topic_pool: Dict[str, int] = defaultdict(int)
        for _d, n_t, k_t, _desc_t in dim_meta:
            for tok in (n_t | k_t):
                non_topic_pool[tok] += 1
        shared_dim_toks = {t for t, c in non_topic_pool.items() if len(dims) >= 3 and c >= max(2, int(len(dims) * 0.5))}

        for task in plan.tasks:
            direct_dim = task_to_dim.get(task.task_id)
            for raw_q in task.target_questions:
                q_clean = str(raw_q or "").strip()
                if not q_clean:
                    continue
                q_tokens = _extract_content_tokens(q_clean) - _GENERIC_STUDY_TOKENS
                if not q_tokens:
                    q_tokens = _extract_content_tokens(q_clean)
                q_specific = (q_tokens - topic_tokens - shared_dim_toks) or (q_tokens - topic_tokens) or q_tokens

                best_dim: Optional[Dict[str, Any]] = None
                best_score = 0
                for d, n_toks, kw_toks, desc_toks in dim_meta:
                    # Prioritize explicit dim_req_* criteria over generic heuristic dims when routing questions
                    is_explicit = str(d.get("dimension_id", "")).startswith("dim_req_")
                    score = (
                        (3 * len(q_specific & n_toks))
                        + (2 * len(q_specific & kw_toks))
                        + len(q_specific & desc_toks)
                    )
                    if score == 0:
                        score = (2 * len(q_tokens & n_toks)) + len(q_tokens & kw_toks)
                    if score > 0 and is_explicit:
                        score += 1
                    if score > best_score:
                        best_score = score
                        best_dim = d

                target_dim = best_dim if best_dim is not None else direct_dim
                if target_dim is None and has_explicit_dims:
                    # Prefer first explicit dimension only if task has no own dim AND keywords match task objective
                    task_kw = (_extract_content_tokens(" ".join(task.suggested_keywords)) | _extract_content_tokens(task.objective)) - topic_tokens - _GENERIC_STUDY_TOKENS
                    best_t_score = 0
                    for d, n_toks, kw_toks, _desc_toks in dim_meta:
                        s_t = len(task_kw & (n_toks | kw_toks))
                        if s_t > best_t_score:
                            best_t_score = s_t
                            target_dim = d

                if target_dim is not None and q_clean not in target_dim["associated_questions"]:
                    target_dim["associated_questions"].append(q_clean)

    @staticmethod
    def _evaluate_question_resolution(
        associated_questions: Sequence[str],
        dim_name: str,
        dim_status: CoverageStatus,
        grounded_passage_tokens: Sequence[Set[str]],
        grounded_claim_tokens: Sequence[Set[str]],
        topic_tokens: Set[str],
    ) -> Tuple[List[str], List[str]]:
        """Verify per-question grounding within a dimension without blind status auto-resolution."""
        resolved: List[str] = []
        unresolved: List[str] = []
        if not associated_questions:
            return resolved, unresolved

        if dim_status != CoverageStatus.INVESTIGATED:
            return [], list(associated_questions)

        dim_title_tokens = _extract_content_tokens(dim_name) - _GENERIC_STUDY_TOKENS
        candidate_token_sets = list(grounded_passage_tokens) + list(grounded_claim_tokens)

        for q in associated_questions:
            q_all = _extract_content_tokens(q) - _GENERIC_STUDY_TOKENS
            if not q_all:
                q_all = _extract_content_tokens(q)
            q_focus = q_all - topic_tokens - dim_title_tokens
            if not q_focus:
                q_focus = q_all - dim_title_tokens
            if not q_focus:
                q_focus = q_all

            min_all_hits = 1 if len(q_all) <= 1 else 2
            is_grounded = False
            for tok_set in candidate_token_sets:
                if len(q_all & tok_set) >= min_all_hits and len(q_focus & tok_set) >= 1:
                    is_grounded = True
                    break

            if is_grounded:
                resolved.append(q)
            else:
                unresolved.append(q)

        return resolved, unresolved

    # -----------------------------------------------------------------------
    # Evidence-to-Dimension Mapping
    # -----------------------------------------------------------------------

    def _map_evidence_to_dimensions(
        self,
        dimensions: List[Dict[str, Any]],
        passages: List[EvidencePassage],
        redundant_evidence_map: Dict[str, str],
        evidence_quality_map: Dict[str, float],
        evidence_authority_map: Dict[str, float],
        contradicted_evidence_ids: Set[str],
        knowledge: Optional[SynthesizedKnowledge],
        contradicted_claims_by_eid: Optional[Dict[str, List[Set[str]]]] = None,
    ) -> List[ResearchDimensionRecord]:
        """Map evidence passages to dimensions and assess investigation status."""
        dimension_records: List[ResearchDimensionRecord] = []

        # Build claim-to-evidence lookup and per-claim token cache if knowledge is present
        evidence_to_claims: Dict[str, List[str]] = defaultdict(list)
        claim_tokens_by_id: Dict[str, Set[str]] = {}
        if knowledge is not None and knowledge.claims:
            for c in knowledge.claims:
                for eid in c.evidence_ids:
                    evidence_to_claims[eid].append(c.claim_id)
                if getattr(c, "validation_status", None) not in (
                    ClaimValidationStatus.UNSUPPORTED,
                    ClaimValidationStatus.CONTESTED,
                    ClaimValidationStatus.INSUFFICIENT_EVIDENCE,
                ):
                    c_toks = _extract_content_tokens(f"{getattr(c, 'topic', '')} {getattr(c, 'claim_text', '')}") - _GENERIC_STUDY_TOKENS
                    if c_toks:
                        claim_tokens_by_id[c.claim_id] = c_toks

        # Build token set per dimension to identify shared background tokens vs distinctive tokens
        dim_token_sets: Dict[str, Set[str]] = {}
        token_dim_counts: Dict[str, int] = defaultdict(int)

        for d_info in dimensions:
            dim_toks = _extract_content_tokens(d_info["name"]) | _extract_content_tokens(d_info["description"])
            for kw in d_info.get("suggested_keywords", []):
                dim_toks |= _extract_content_tokens(kw)
            # Only blend associated question tokens when dimension wasn't derived from explicit rubric
            # criteria, preventing multi-question concatenation from diluting criterion overlap_ratio.
            if not str(d_info.get("dimension_id", "")).startswith("dim_req_"):
                for q in d_info.get("associated_questions", []):
                    dim_toks |= _extract_content_tokens(q)
            dim_token_sets[d_info["dimension_id"]] = dim_toks
            for t in dim_toks:
                token_dim_counts[t] += 1

        common_background_tokens: Set[str] = set()
        if len(dimensions) >= 2:
            threshold = len(dimensions) * 0.40
            common_background_tokens = {t for t, count in token_dim_counts.items() if count >= threshold}

        for d_info in dimensions:
            dim_id = d_info["dimension_id"]
            dim_name = d_info["name"]
            dim_desc = d_info["description"]
            dim_cat = d_info.get("category", "domain_core")
            assoc_questions = d_info.get("associated_questions", [])

            # Target tokens representing this dimension
            dim_tokens = dim_token_sets[dim_id]
            distinctive_tokens = (dim_tokens - common_background_tokens) - _GENERIC_STUDY_TOKENS
            if not distinctive_tokens:
                distinctive_tokens = dim_tokens - common_background_tokens
            if not distinctive_tokens:
                distinctive_tokens = dim_tokens

            mappings: List[EvidenceDimensionMapping] = []
            independent_works: Set[str] = set()
            dim_claim_ids: Set[str] = set()
            grounded_passage_tokens: List[Set[str]] = []
            has_contradiction = False
            total_quality_sum = 0.0
            non_dup_count = 0

            for p in passages:
                clean_text = _sanitize_untrusted_text(p.text)
                if is_index_or_toc_noise(clean_text):
                    continue
                p_tokens = _extract_content_tokens(clean_text)
                if not p_tokens or not dim_tokens:
                    continue

                shared = dim_tokens.intersection(p_tokens)
                distinctive_shared = distinctive_tokens.intersection(p_tokens)
                concrete_security_risk = (
                    is_security_vulnerability_criterion(dim_name)
                    and has_security_vulnerability_evidence(clean_text)
                )

                # A passage must match at least one distinctive concept of this dimension;
                # reject generic single-word overlaps (e.g. "control", "operat", "level") on multi-concept criteria
                if (not distinctive_shared or not shared) and not concrete_security_risk:
                    continue
                if is_security_vulnerability_criterion(dim_name):
                    if not concrete_security_risk:
                        continue
                elif is_security_tenant_criterion(dim_name) and is_security_architecture_criterion(dim_name):
                    if not (has_security_tenant_concept(clean_text) or has_security_architecture_concept(clean_text)):
                        continue
                elif is_security_tenant_criterion(dim_name):
                    if not has_security_tenant_concept(clean_text):
                        continue
                elif is_security_architecture_criterion(dim_name) and any(
                    k in dim_name.lower() for k in ("security", "privacy", "attack")
                ):
                    if not has_security_architecture_concept(clean_text):
                        continue
                weak_generic_concepts = {
                    "control", "strateg", "level", "levels", "model", "system",
                    "process", "operat", "manag", "approach", "method", "guarante",
                    "criterion", "evalu", "request", "perform",
                }
                non_generic_distinctive = distinctive_shared - weak_generic_concepts
                if len(distinctive_tokens) >= 3 and not non_generic_distinctive and not concrete_security_risk:
                    continue

                overlap_ratio = len(shared) / float(len(dim_tokens))
                if len(distinctive_tokens) >= 4 and len(distinctive_shared) == 1 and overlap_ratio < 0.22 and not concrete_security_risk:
                    continue

                # Boost overlap if query matches distinctive tokens
                if p.query:
                    q_tokens = _extract_content_tokens(p.query)
                    if distinctive_tokens.intersection(q_tokens):
                        overlap_ratio = min(1.0, overlap_ratio + 0.15)

                if overlap_ratio >= self.min_relevance_threshold or concrete_security_risk:
                    is_uncertain = overlap_ratio < self.high_relevance_threshold
                    mapping_conf = round(min(0.95, 0.40 + (overlap_ratio * 0.60)), 3)

                    # Redundancy check
                    is_dup = p.evidence_id in redundant_evidence_map
                    dup_of = redundant_evidence_map.get(p.evidence_id)

                    # Source attributes
                    src_url = p.source.url
                    src_domain = p.source.domain or (urlparse(src_url).netloc if src_url else "local_vault")
                    src_title = p.source.title or "Untitled Evidence"

                    # Quality & Authority from E9-A
                    q_score = evidence_quality_map.get(p.evidence_id, 0.60)
                    a_score = evidence_authority_map.get(p.evidence_id, 0.60)

                    # If passage is flagged in E9-B as contradicting a claim relevant to THIS dimension
                    if contradicted_claims_by_eid is not None:
                        claim_tok_sets = contradicted_claims_by_eid.get(p.evidence_id, [])
                        if any(
                            len(ct & non_generic_distinctive) >= 1
                            or len(ct & dim_tokens) >= 2
                            for ct in claim_tok_sets
                        ):
                            has_contradiction = True
                    elif p.evidence_id in contradicted_evidence_ids:
                        has_contradiction = True

                    explanation = (
                        f"Passage shares {len(shared)} key concepts with dimension "
                        f"({', '.join(sorted(list(shared))[:4])})."
                    )
                    if concrete_security_risk:
                        explanation = (
                            "Passage contains a concrete vulnerability or security failure signal; "
                            + explanation
                        )
                    if is_uncertain:
                        explanation += " Mapping is tentative due to moderate lexical overlap."

                    mapping = EvidenceDimensionMapping(
                        evidence_id=p.evidence_id,
                        citation_number=None,
                        source_url=src_url,
                        source_title=src_title,
                        source_domain=src_domain,
                        source_authority=a_score,
                        quality_score=q_score,
                        is_redundant=is_dup,
                        duplicate_of_id=dup_of,
                        relevance_score=round(overlap_ratio, 3),
                        mapping_confidence=mapping_conf,
                        is_uncertain_mapping=is_uncertain,
                        matched_keywords=sorted(list(shared))[:8],
                        explanation=explanation,
                    )
                    mappings.append(mapping)

                    # Count independent non-duplicate canonical publications/works
                    if not is_dup:
                        independent_works.add(canonical_work_identity_key(p.source))
                        total_quality_sum += q_score
                        non_dup_count += 1
                        if q_score >= 0.35 and p.evidence_id not in contradicted_evidence_ids:
                            grounded_passage_tokens.append(p_tokens - _GENERIC_STUDY_TOKENS)

                    # Track associated claims
                    for cid in evidence_to_claims.get(p.evidence_id, []):
                        dim_claim_ids.add(cid)

            # Determine Dimension Status
            total_ev_count = len(mappings)
            indep_count = len(independent_works)
            avg_quality = (total_quality_sum / float(non_dup_count)) if non_dup_count > 0 else 0.0

            if total_ev_count == 0:
                status = CoverageStatus.UNASSESSED
                coverage_score = 0.0
                notes = "Dimension identified but zero evidential passages were retrieved or mapped."
            elif has_contradiction:
                status = CoverageStatus.UNRESOLVED
                coverage_score = 0.40
                notes = "Evidence contains unresolved conflicts or contradictory findings across sources."
            elif avg_quality < 0.35:
                # Weak evidence is NOT treated as adequate coverage!
                status = CoverageStatus.UNDER_INVESTIGATED
                coverage_score = 0.25
                notes = "Dimension is supported only by low-authority or poor quality evidence."
            elif indep_count == 1:
                status = CoverageStatus.PARTIALLY_INVESTIGATED
                coverage_score = 0.55
                notes = "Dimension relies on a single independent source without multi-source corroboration."
            else:
                status = CoverageStatus.INVESTIGATED
                coverage_score = round(min(1.0, 0.70 + (0.10 * min(3, indep_count))), 3)
                notes = f"Adequately investigated across {indep_count} independent source origins."

            grounded_claim_tokens = [
                claim_tokens_by_id[cid]
                for cid in dim_claim_ids
                if cid in claim_tokens_by_id
            ]
            resolved_questions, unresolved_questions = self._evaluate_question_resolution(
                associated_questions=assoc_questions,
                dim_name=dim_name,
                dim_status=status,
                grounded_passage_tokens=grounded_passage_tokens,
                grounded_claim_tokens=grounded_claim_tokens,
                topic_tokens=common_background_tokens,
            )

            record = ResearchDimensionRecord(
                dimension_id=dim_id,
                name=dim_name,
                description=dim_desc,
                category=dim_cat,
                status=status,
                coverage_score=coverage_score,
                evidence_mappings=mappings,
                total_evidence_count=total_ev_count,
                independent_sources_count=indep_count,
                has_conflicting_evidence=has_contradiction,
                associated_claim_ids=sorted(list(dim_claim_ids)),
                associated_questions=assoc_questions,
                resolved_questions=resolved_questions,
                unresolved_questions=unresolved_questions,
                notes=notes,
            )
            dimension_records.append(record)

        return dimension_records

    # -----------------------------------------------------------------------
    # Perspective Diversity Evaluation
    # -----------------------------------------------------------------------

    def _evaluate_perspectives(
        self,
        topic: str,
        domain: str,
        plan: Optional[ResearchPlan],
        passages: List[EvidencePassage],
        redundant_evidence_map: Dict[str, str],
        contradicted_evidence_ids: Set[str],
        contradicted_claims_by_eid: Optional[Dict[str, List[Set[str]]]] = None,
    ) -> List[PerspectiveCoverageDetail]:
        """Assess research perspective coverage without mechanically forcing irrelevant categories."""
        perspectives: List[PerspectiveCoverageDetail] = []
        seen_roles: Set[str] = set()
        topic_tokens = _extract_content_tokens(topic)
        has_stance_tagged_passages = any(p.perspective_stance is not None for p in passages)

        # 1. Evaluate perspectives from ResearchPlan if present
        if plan is not None and plan.tasks:
            for task in plan.tasks:
                stance_val = task.perspective_stance.value if hasattr(task.perspective_stance, "value") else str(task.perspective_stance)
                role_title = f"{stance_val.capitalize()} Investigator"
                if role_title.lower() in seen_roles:
                    continue
                seen_roles.add(role_title.lower())

                is_critical = stance_val.lower() in ("skeptical", "strategic")

                # Match evidence attributed to this perspective stance (never cross-credit unrelated tagged stances)
                task_tokens = _extract_content_tokens(task.objective)
                for q in task.target_questions:
                    task_tokens |= _extract_content_tokens(q)
                distinctive_task_tokens = (task_tokens - topic_tokens) - _GENERIC_STUDY_TOKENS
                if not distinctive_task_tokens:
                    distinctive_task_tokens = task_tokens - _GENERIC_STUDY_TOKENS

                matched_ev = 0
                matched_domains: Set[str] = set()
                has_counter = False

                for p in passages:
                    p_stance_val = (
                        p.perspective_stance.value.lower()
                        if hasattr(p.perspective_stance, "value")
                        else (str(p.perspective_stance).lower() if p.perspective_stance is not None else None)
                    )
                    if p_stance_val is not None:
                        if p_stance_val != stance_val.lower():
                            continue
                        is_match = True
                    elif has_stance_tagged_passages:
                        # Do not let untagged background passages auto-credit a stance that received zero stance-tagged results
                        is_match = False
                    else:
                        # Legacy untagged passage pool fallback: require >= 2 stance-distinctive (non-topic) tokens
                        clean_text = _sanitize_untrusted_text(p.text)
                        p_toks = _extract_content_tokens(clean_text)
                        overlap_src = distinctive_task_tokens or task_tokens
                        is_match = len(overlap_src.intersection(p_toks)) >= 2

                    if is_match:
                        matched_ev += 1
                        if contradicted_claims_by_eid is not None:
                            claim_tok_sets = contradicted_claims_by_eid.get(p.evidence_id, [])
                            if any(len(ct & task_tokens) >= 2 for ct in claim_tok_sets):
                                has_counter = True
                        elif p.evidence_id in contradicted_evidence_ids:
                            has_counter = True
                        if p.evidence_id not in redundant_evidence_map:
                            matched_domains.add(canonical_work_identity_key(p.source))

                # Determine perspective status
                if matched_ev == 0:
                    status = PerspectiveCoverageStatus.UNEXPLORED
                    notes = "Perspective formulated in plan but lacked stance-attributed retrieved evidence."
                elif has_counter:
                    status = PerspectiveCoverageStatus.CONTRADICTED
                    notes = "Evidence gathered under this perspective revealed active counter-evidence."
                else:
                    status = PerspectiveCoverageStatus.SUPPORTED
                    notes = f"Perspective substantiated by {len(matched_domains)} independent sources."

                perspectives.append(PerspectiveCoverageDetail(
                    perspective_role=role_title,
                    epistemic_stance=stance_val,
                    status=status,
                    evidence_count=matched_ev,
                    independent_sources_count=len(matched_domains),
                    key_findings=[task.objective],
                    is_opposing_or_critical=is_critical,
                    has_counter_evidence=has_counter,
                    notes=notes,
                ))

        # 2. Check for missing essential critical/opposing perspective in high-stakes domains
        normalized_domain = domain.lower().replace("-", "_").replace(" ", "_")
        high_stakes_domain = normalized_domain in ("healthcare_and_medicine", "finance_and_economics", "technology", "policy_and_governance")

        has_critical_perspective = any(p.is_opposing_or_critical for p in perspectives)
        if high_stakes_domain and not has_critical_perspective:
            # Explicitly record the missing opposing/adversarial perspective
            perspectives.append(PerspectiveCoverageDetail(
                perspective_role="Independent Safety & Risk Auditor",
                epistemic_stance="skeptical",
                status=PerspectiveCoverageStatus.UNEXPLORED,
                evidence_count=0,
                independent_sources_count=0,
                key_findings=[],
                is_opposing_or_critical=True,
                has_counter_evidence=False,
                notes="Adversarial safety/risk scrutiny is topic-relevant for this domain but was unexplored in research plan.",
            ))

        return perspectives

    # -----------------------------------------------------------------------
    # Actionable Research Gap Detection
    # -----------------------------------------------------------------------

    def _detect_research_gaps(
        self,
        topic: str,
        domain: str,
        dimensions: List[ResearchDimensionRecord],
        perspectives: List[PerspectiveCoverageDetail],
        plan: Optional[ResearchPlan],
        knowledge: Optional[SynthesizedKnowledge],
        passages: List[EvidencePassage],
        contradicted_claim_ids: Set[str],
        unsupported_claim_ids: Set[str],
        has_corpus_disagreements: bool,
    ) -> List[ResearchGapRecord]:
        """Detect and prioritize actionable gaps in research coverage and evidence depth."""
        gaps: List[ResearchGapRecord] = []
        gap_counter = 1

        # Infer optional epistemic stance association per dimension from category/plan tasks
        valid_stances = {"analytical", "empirical", "skeptical", "strategic", "practitioner", "theoretical"}
        dim_stance_by_id: Dict[str, str] = {}
        for d in dimensions:
            cat = (d.category or "").strip().lower()
            if cat in valid_stances:
                dim_stance_by_id[d.dimension_id] = cat
            elif cat == "safety":
                dim_stance_by_id[d.dimension_id] = "skeptical"

        # 1. Missing / Unassessed Dimensions
        for d in dimensions:
            dim_stance = dim_stance_by_id.get(d.dimension_id)
            if d.status == CoverageStatus.UNASSESSED:
                severity = GapSeverity.CRITICAL if d.category in ("safety", "domain_core") else GapSeverity.HIGH
                gaps.append(ResearchGapRecord(
                    gap_id=f"gap_{gap_counter:03d}",
                    category=GapCategory.MISSING_DIMENSION,
                    severity=severity,
                    title=f"Uninvestigated Dimension: {d.name}",
                    description=f"Research topic dimension '{d.name}' was identified as relevant but contains zero supporting evidence in corpus.",
                    related_dimension_id=d.dimension_id,
                    related_dimension_name=d.name,
                    perspective_stance=dim_stance,
                    why_it_matters=f"Omitting '{d.name}' produces an incomplete analysis, potentially missing key constraints or outcomes.",
                    suggested_direction=f"Formulate targeted retrieval queries specifically addressing: {d.description}",
                    confidence=0.90,
                ))
                gap_counter += 1

            elif d.status == CoverageStatus.UNDER_INVESTIGATED:
                gaps.append(ResearchGapRecord(
                    gap_id=f"gap_{gap_counter:03d}",
                    category=GapCategory.WEAK_EVIDENCE,
                    severity=GapSeverity.MEDIUM,
                    title=f"Weak Evidence Depth for {d.name}",
                    description=f"Dimension '{d.name}' is supported only by low-authority, poorly formatted, or tangential evidence.",
                    related_dimension_id=d.dimension_id,
                    related_dimension_name=d.name,
                    perspective_stance=dim_stance,
                    why_it_matters="Conclusions regarding this dimension rely on fragile, uncorroborated citations.",
                    suggested_direction=f"Seek peer-reviewed, official institutional, or high-authority web documentation for '{d.name}'.",
                    associated_evidence_ids=[m.evidence_id for m in d.evidence_mappings],
                    confidence=0.85,
                ))
                gap_counter += 1

            elif d.status == CoverageStatus.PARTIALLY_INVESTIGATED:
                gaps.append(ResearchGapRecord(
                    gap_id=f"gap_{gap_counter:03d}",
                    category=GapCategory.MISSING_INDEPENDENT_CORROBORATION,
                    severity=GapSeverity.MEDIUM,
                    title=f"Single-Source Dependency on {d.name}",
                    description=f"Dimension '{d.name}' relies on only 1 independent publishing origin, lacking external verification.",
                    related_dimension_id=d.dimension_id,
                    related_dimension_name=d.name,
                    perspective_stance=dim_stance,
                    why_it_matters="Research claims derived from single sources are vulnerable to reporting bias or unverified assumptions.",
                    suggested_direction=f"Retrieve corroborating evidence from independent external domains for '{d.name}'.",
                    associated_evidence_ids=[m.evidence_id for m in d.evidence_mappings],
                    confidence=0.80,
                ))
                gap_counter += 1

            elif d.status == CoverageStatus.UNRESOLVED or d.has_conflicting_evidence:
                gaps.append(ResearchGapRecord(
                    gap_id=f"gap_{gap_counter:03d}",
                    category=GapCategory.UNRESOLVED_CONTRADICTION,
                    severity=GapSeverity.HIGH,
                    title=f"Unresolved Contradiction in {d.name}",
                    description=f"Evidence mapped to '{d.name}' exhibits direct contradictions or conflicting experimental conclusions.",
                    related_dimension_id=d.dimension_id,
                    related_dimension_name=d.name,
                    perspective_stance=dim_stance,
                    why_it_matters="Presenting conflicting findings without reconciling methodologies or cohort differences compromises report clarity.",
                    suggested_direction=f"Analyze methodology, sample sizes, and trial conditions between conflicting studies on '{d.name}'.",
                    associated_evidence_ids=[m.evidence_id for m in d.evidence_mappings],
                    confidence=0.90,
                ))
                gap_counter += 1

        # 2. Missing Opposing Perspective
        unexplored_critical = [p for p in perspectives if p.is_opposing_or_critical and p.status == PerspectiveCoverageStatus.UNEXPLORED]
        for p in unexplored_critical:
            gaps.append(ResearchGapRecord(
                gap_id=f"gap_{gap_counter:03d}",
                category=GapCategory.MISSING_OPPOSING_PERSPECTIVE,
                severity=GapSeverity.HIGH,
                title=f"Missing Critical Perspective: {p.perspective_role}",
                description=f"The research corpus lacks adversarial or skeptical scrutiny from the '{p.perspective_role}' stance.",
                perspective_stance=p.epistemic_stance or "skeptical",
                why_it_matters="Without skeptical examination of failure modes and risks, the report risks confirmation bias.",
                suggested_direction=f"Adopt an adversarial inquiry angle investigating adverse effects, drawbacks, and failure scenarios for {topic}.",
                confidence=0.85,
            ))
            gap_counter += 1

        # 3. Unanswered Research Questions
        if plan is not None and plan.tasks:
            question_to_dim: Dict[str, ResearchDimensionRecord] = {}
            resolved_q_keys: Set[str] = set()
            for d in dimensions:
                for q in d.associated_questions:
                    qk = q.strip().lower()
                    if qk and qk not in question_to_dim:
                        question_to_dim[qk] = d
                if d.resolved_questions or d.unresolved_questions:
                    resolved_source = d.resolved_questions
                else:
                    resolved_source = d.associated_questions if d.status == CoverageStatus.INVESTIGATED else []
                for q in resolved_source:
                    qk = q.strip().lower()
                    if qk:
                        resolved_q_keys.add(qk)

            seen_unanswered_q_keys: Set[str] = set()
            for task in plan.tasks:
                t_stance = task.perspective_stance.value if hasattr(task.perspective_stance, "value") else str(task.perspective_stance)
                for q in task.target_questions:
                    q_clean = str(q or "").strip()
                    qk = q_clean.lower()
                    if not qk or qk in resolved_q_keys or qk in seen_unanswered_q_keys:
                        continue
                    seen_unanswered_q_keys.add(qk)
                    rel_dim = question_to_dim.get(qk)
                    gaps.append(ResearchGapRecord(
                        gap_id=f"gap_{gap_counter:03d}",
                        category=GapCategory.UNANSWERED_RESEARCH_QUESTION,
                        severity=GapSeverity.MEDIUM,
                        title="Unresolved Investigative Question",
                        description=f"Planned research question '{q_clean}' was not fully resolved by retrieved evidence.",
                        related_dimension_id=rel_dim.dimension_id if rel_dim else None,
                        related_dimension_name=rel_dim.name if rel_dim else None,
                        perspective_stance=t_stance,
                        why_it_matters="Investigative objectives set during research planning remain unfulfilled in final report.",
                        suggested_direction=f"Execute targeted retrieval query: '{q_clean}'",
                        confidence=0.75,
                    ))
                    gap_counter += 1

        # 4. Unsupported or Contradicted Material Claims
        if knowledge is not None and knowledge.claims:
            for c in knowledge.claims:
                c_subj = getattr(c, "subject", None) or getattr(c, "topic", "Assertion")
                if c.claim_id in contradicted_claim_ids:
                    gaps.append(ResearchGapRecord(
                        gap_id=f"gap_{gap_counter:03d}",
                        category=GapCategory.UNSUPPORTED_MATERIAL_CLAIM,
                        severity=GapSeverity.HIGH,
                        title=f"Contradicted Assertion in Report: {c_subj}",
                        description=f"Claim '{c.claim_text}' is directly contradicted by retrieved evidence passages.",
                        why_it_matters="Retaining refuted claims without qualification impairs overall research integrity.",
                        suggested_direction="Qualify the claim to reflect opposing evidence or state disagreement explicitly.",
                        associated_claim_ids=[c.claim_id],
                        associated_evidence_ids=c.evidence_ids,
                        confidence=0.90,
                    ))
                    gap_counter += 1
                elif c.claim_id in unsupported_claim_ids or c.validation_status == ClaimValidationStatus.UNSUPPORTED:
                    gaps.append(ResearchGapRecord(
                        gap_id=f"gap_{gap_counter:03d}",
                        category=GapCategory.UNSUPPORTED_MATERIAL_CLAIM,
                        severity=GapSeverity.MEDIUM,
                        title=f"Ungrounded Claim Assertion: {c_subj}",
                        description=f"Claim '{c.claim_text}' lacks verifiable evidence grounding in the research corpus.",
                        why_it_matters="Unsubstantiated claims weaken evidential trust in report conclusions.",
                        suggested_direction="Retrieve primary empirical sources or tone down assertiveness of claim.",
                        associated_claim_ids=[c.claim_id],
                        associated_evidence_ids=c.evidence_ids,
                        confidence=0.80,
                    ))
                    gap_counter += 1

        # 4B. Contradiction Candidates from Knowledge ContradictionGroups (WP6)
        if knowledge is not None and getattr(knowledge, "contradictions", None):
            passage_by_id = {p.evidence_id: p for p in passages}
            seen_contra_pairs = {
                tuple(sorted(g.associated_evidence_ids))
                for g in gaps
                if g.category in (GapCategory.UNRESOLVED_CONTRADICTION, GapCategory.UNSUPPORTED_MATERIAL_CLAIM)
                and g.associated_evidence_ids
            }
            for cg in knowledge.contradictions:
                cg_eids = list(dict.fromkeys(cg.passage_ids or []))
                if len(cg_eids) < 2:
                    continue
                pair_key = tuple(sorted(cg_eids))
                if pair_key in seen_contra_pairs:
                    continue
                seen_contra_pairs.add(pair_key)

                cg_claims = [
                    c for c in (knowledge.claims or [])
                    if set(c.evidence_ids) & set(cg_eids)
                ]
                assoc_claim_ids = [c.claim_id for c in cg_claims[:6]]
                cg_tokens = _extract_content_tokens(cg.topic_or_claim)
                matched_dim = max(
                    dimensions,
                    key=lambda d: len(cg_tokens & _extract_content_tokens(f"{d.name} {d.description}")),
                    default=None,
                ) if dimensions else None
                if matched_dim is not None and len(cg_tokens & _extract_content_tokens(f"{matched_dim.name} {matched_dim.description}")) == 0:
                    matched_dim = None

                mid = len(cg_eids) // 2
                side_a_passages = [passage_by_id[eid] for eid in cg_eids[:mid] if eid in passage_by_id]
                side_b_passages = [passage_by_id[eid] for eid in cg_eids[mid:] if eid in passage_by_id]
                scope_info = extract_scope_and_qualifier_differences(
                    [p.text for p in side_a_passages],
                    [p.text for p in side_b_passages],
                    sources_a=[p.source for p in side_a_passages],
                    sources_b=[p.source for p in side_b_passages],
                )
                diff_notes = scope_info.get("scope_differences") or []
                missing_ctx = scope_info.get("missing_contextual_information") or []
                is_material = bool(
                    (matched_dim is not None and matched_dim.category in ("domain_core", "safety", "requested_criterion"))
                    or any(c.validation_status == ClaimValidationStatus.CONTESTED for c in cg_claims)
                )
                direction_parts = [
                    f"Retrieve primary evidence and independent corroboration for '{cg.topic_or_claim}'",
                ]
                if diff_notes:
                    direction_parts.append(f"clarify scope differences ({'; '.join(diff_notes[:2])})")
                if missing_ctx:
                    direction_parts.append(f"acquire missing context ({', '.join(missing_ctx[:2])})")

                gaps.append(ResearchGapRecord(
                    gap_id=f"gap_{gap_counter:03d}",
                    category=GapCategory.UNRESOLVED_CONTRADICTION,
                    severity=GapSeverity.CRITICAL if is_material else GapSeverity.HIGH,
                    title=f"Unresolved Contradiction Candidate: {cg.topic_or_claim[:80]}",
                    description=(
                        f"Potential conflict candidate involving passages {cg_eids}: {cg.explanation}"
                    ),
                    related_dimension_id=matched_dim.dimension_id if matched_dim else None,
                    related_dimension_name=matched_dim.name if matched_dim else None,
                    why_it_matters="Material disagreement across candidate sources affects research conclusions unless scope or primary evidence resolves it.",
                    suggested_direction="; ".join(direction_parts) + ".",
                    associated_evidence_ids=cg_eids,
                    associated_claim_ids=assoc_claim_ids,
                    confidence=0.80,
                    uncertainty_notes=(
                        "Heuristic conflict candidate (not semantically verified); "
                        + (f"observed scope cues: {'; '.join(diff_notes[:3])}" if diff_notes else "missing scope/methodological context.")
                    ),
                ))
                gap_counter += 1

        # 5. Missing Temporal Context Check
        # If topic mentions recent/temporal keywords (e.g. 2024, 2025, 2026, recent)
        has_temporal_query = bool(re.search(r"\b(?:202[4-6]|recent|current|latest|novel)\b", topic, re.IGNORECASE))
        if has_temporal_query and passages:
            dates = [p.source.publication_date for p in passages if p.source.publication_date]
            recent_dates = [d for d in dates if any(yr in str(d) for yr in ("2024", "2025", "2026"))]
            if not recent_dates:
                gaps.append(ResearchGapRecord(
                    gap_id=f"gap_{gap_counter:03d}",
                    category=GapCategory.MISSING_TEMPORAL_CONTEXT,
                    severity=GapSeverity.LOW,
                    title="Lacking Up-to-Date Temporal Evidence",
                    description=f"Research topic involves recent developments, but evidence corpus lacks verified publications from 2024-2026.",
                    why_it_matters="Findings may reflect outdated information that has been superseded by recent discoveries.",
                    suggested_direction="Filter retrieval queries for articles published within the last 12-24 months.",
                    confidence=0.75,
                ))
                gap_counter += 1

        # 6. Missing Geographic Scope Check
        # If topic specifies global/multi-region or international comparisons
        has_global_scope = bool(re.search(r"\b(?:global|international|worldwide|cross-country|regional)\b", topic, re.IGNORECASE))
        if has_global_scope and passages:
            domains = {p.source.domain for p in passages if p.source.domain}
            if len(domains) <= 1:
                gaps.append(ResearchGapRecord(
                    gap_id=f"gap_{gap_counter:03d}",
                    category=GapCategory.MISSING_GEOGRAPHIC_SCOPE,
                    severity=GapSeverity.LOW,
                    title="Constrained Geographic and Jurisdictional Diversity",
                    description="Topic specifies broad global scope, but evidence is concentrated within a single source domain.",
                    why_it_matters="Conclusions may not generalize across different regulatory, economic, or clinical jurisdictions.",
                    suggested_direction="Expand queries to incorporate international agencies and diverse regional cohorts.",
                    confidence=0.70,
                ))
                gap_counter += 1

        return gaps

    # -----------------------------------------------------------------------
    # Explainable Coverage Metrics Calculation
    # -----------------------------------------------------------------------

    def _calculate_coverage_metrics(
        self,
        dimensions: List[ResearchDimensionRecord],
        perspectives: List[PerspectiveCoverageDetail],
        gaps: List[ResearchGapRecord],
        plan: Optional[ResearchPlan],
    ) -> CoverageMetrics:
        """Compute transparent, documented coverage metrics."""
        total_dims = len(dimensions)
        if total_dims == 0:
            return CoverageMetrics(
                calculation_notes="Zero identified dimensions; composite coverage score is 0.0."
            )

        n_inv = sum(1 for d in dimensions if d.status == CoverageStatus.INVESTIGATED)
        n_part = sum(1 for d in dimensions if d.status == CoverageStatus.PARTIALLY_INVESTIGATED)
        n_under = sum(1 for d in dimensions if d.status == CoverageStatus.UNDER_INVESTIGATED)
        n_unres = sum(1 for d in dimensions if d.status == CoverageStatus.UNRESOLVED)
        n_unass = sum(1 for d in dimensions if d.status == CoverageStatus.UNASSESSED)

        # Perspective metrics
        total_persp = len(perspectives)
        investigated_persp = sum(1 for p in perspectives if p.status in (PerspectiveCoverageStatus.INVESTIGATED, PerspectiveCoverageStatus.SUPPORTED, PerspectiveCoverageStatus.CONTRADICTED))
        persp_ratio = (investigated_persp / float(total_persp)) if total_persp > 0 else 0.0
        opposing_inv = sum(1 for p in perspectives if p.is_opposing_or_critical and p.status in (PerspectiveCoverageStatus.SUPPORTED, PerspectiveCoverageStatus.CONTRADICTED))

        # Gap counts by severity
        crit_gaps = sum(1 for g in gaps if g.severity == GapSeverity.CRITICAL)
        high_gaps = sum(1 for g in gaps if g.severity == GapSeverity.HIGH)
        med_gaps = sum(1 for g in gaps if g.severity == GapSeverity.MEDIUM)
        low_gaps = sum(1 for g in gaps if g.severity == GapSeverity.LOW)

        # Planned Question Resolution Rate
        planned_q_keys: List[str] = []
        seen_planned_q: Set[str] = set()
        if plan is not None and plan.tasks:
            for t in plan.tasks:
                for q in t.target_questions:
                    qk = str(q or "").strip().lower()
                    if qk and qk not in seen_planned_q:
                        seen_planned_q.add(qk)
                        planned_q_keys.append(qk)

        resolved_q_keys: Set[str] = set()
        for d in dimensions:
            if d.resolved_questions or d.unresolved_questions:
                resolved_source = d.resolved_questions
            else:
                resolved_source = d.associated_questions if d.status == CoverageStatus.INVESTIGATED else []
            for q in resolved_source:
                qk = str(q or "").strip().lower()
                if qk:
                    resolved_q_keys.add(qk)

        total_questions = len(planned_q_keys)
        resolved_questions = sum(1 for qk in planned_q_keys if qk in resolved_q_keys)

        q_rate = (resolved_questions / float(total_questions)) if total_questions > 0 else (1.0 if n_inv > 0 else 0.0)
        q_rate = min(1.0, max(0.0, q_rate))

        # Composite Coverage Score Formula:
        # S = 0.50 * Dimension_Completion + 0.30 * Perspective_Diversity + 0.20 * Question_Resolution - Penalties
        dim_score = (1.0 * n_inv + 0.5 * n_part) / float(total_dims)
        base_score = (0.50 * dim_score) + (0.30 * persp_ratio) + (0.20 * q_rate)

        # Penalties: Critical gap (-0.15), High gap (-0.05), Unresolved contradiction (-0.08)
        penalty = (0.15 * min(3, crit_gaps)) + (0.05 * min(4, high_gaps)) + (0.08 * min(2, n_unres))
        composite_score = round(max(0.0, min(1.0, base_score - penalty)), 3)

        methodology_notes = (
            f"Composite score = (0.50 * dim_score [{dim_score:.2f}] + 0.30 * persp_ratio [{persp_ratio:.2f}] + "
            f"0.20 * q_rate [{q_rate:.2f}]) - penalty [{penalty:.2f}]. "
            "Excludes duplicate/syndicated evidence and penalizes unassessed dimensions and unresolved contradictions."
        )

        return CoverageMetrics(
            total_identified_dimensions=total_dims,
            investigated_dimensions=n_inv,
            partially_investigated_dimensions=n_part,
            under_investigated_dimensions=n_under,
            unresolved_dimensions=n_unres,
            unassessed_dimensions=n_unass,
            perspective_coverage_ratio=round(persp_ratio, 3),
            opposing_perspectives_investigated=opposing_inv,
            total_gaps_detected=len(gaps),
            critical_gaps_count=crit_gaps,
            high_gaps_count=high_gaps,
            medium_gaps_count=med_gaps,
            low_gaps_count=low_gaps,
            question_resolution_rate=round(q_rate, 3),
            composite_coverage_score=composite_score,
            calculation_notes=methodology_notes,
        )

    def _assess_objective_sufficiency(
        self,
        *,
        topic: str,
        dimensions: List[ResearchDimensionRecord],
        gaps: List[ResearchGapRecord],
        passages: Sequence[EvidencePassage],
        plan: Optional[ResearchPlan],
        knowledge: Optional[SynthesizedKnowledge],
        evidence_authority_map: Dict[str, float],
        claim_verification: Optional[Any] = None,
    ) -> Tuple[List[ResearchDimensionRecord], Dict[str, Any]]:
        """Evaluate objective-level sufficiency against actual material requirements (WP5)."""
        passage_by_id = {p.evidence_id: p for p in passages}
        intent = getattr(plan, "intent", None) if plan is not None else None
        comparison_entities: List[str] = [
            c.text.strip()
            for c in (getattr(intent, "comparison_entities", []) or [])
            if getattr(c, "text", "").strip()
        ]
        analytical_reqs: List[str] = [
            c.text.strip()
            for c in (getattr(intent, "analytical_requirements", []) or [])
            if getattr(c, "text", "").strip()
        ]
        req_text = " ".join([topic, *analytical_reqs])
        requires_numerical = bool(_REQUIRE_NUMERICAL_RE.search(req_text))
        requires_methodological = bool(_REQUIRE_METHOD_RE.search(req_text))

        claims_by_id = {
            c.claim_id: c
            for c in (getattr(knowledge, "claims", []) or [])
        } if knowledge is not None else {}

        pending_ids = []
        deferred_ids = []
        if knowledge is not None and isinstance(knowledge.synthesis_metadata, dict):
            ev_proc = knowledge.synthesis_metadata.get("evidence_processing") or {}
            pending_ids = list(ev_proc.get("pending_ids", []))
            deferred_ids = list(ev_proc.get("deferred_ids", []))

        updated_dims: List[ResearchDimensionRecord] = []
        single_primary_supported_dims: List[str] = []
        missing_entities_overall: Set[str] = set()
        unfulfilled_reqs_overall: List[str] = []

        for dim in dimensions:
            dim_passages = [
                passage_by_id[m.evidence_id]
                for m in dim.evidence_mappings
                if m.evidence_id in passage_by_id
            ]
            dim_text = " ".join(p.text for p in dim_passages)
            dim_text_lower = dim_text.lower()
            has_num = bool(_NUMERICAL_EVIDENCE_RE.search(dim_text))
            has_method = bool(_METHODOLOGICAL_EVIDENCE_RE.search(dim_text))

            covered_entities: List[str] = []
            missing_entities: List[str] = []
            if len(comparison_entities) >= 2:
                for entity in comparison_entities:
                    ent_tokens = _extract_content_tokens(entity)
                    if entity.lower() in dim_text_lower or (ent_tokens and ent_tokens.issubset(_extract_content_tokens(dim_text))):
                        covered_entities.append(entity)
                    else:
                        missing_entities.append(entity)
                        missing_entities_overall.add(entity)

            dim_claims = [claims_by_id[cid] for cid in dim.associated_claim_ids if cid in claims_by_id]
            has_entailed_support = any(
                c.validation_status in (ClaimValidationStatus.SUPPORTED, ClaimValidationStatus.PARTIALLY_SUPPORTED)
                for c in dim_claims
            ) or (dim.total_evidence_count > 0 and not dim.has_conflicting_evidence)

            max_authority = max(
                [evidence_authority_map.get(m.evidence_id, m.source_authority) for m in dim.evidence_mappings] or [0.0]
            )
            single_authoritative_primary = (
                dim.independent_sources_count == 1
                and max_authority >= 0.80
                and len(comparison_entities) < 2
                and not dim.has_conflicting_evidence
                and has_entailed_support
            )

            unresolved_reqs: List[str] = []
            if missing_entities:
                unresolved_reqs.append(f"Missing evidence for comparison entities: {', '.join(missing_entities)}")
            if requires_numerical and not has_num and _REQUIRE_NUMERICAL_RE.search(f"{dim.name} {dim.description}"):
                unresolved_reqs.append("Missing quantitative or numerical evidence")
            if requires_methodological and not has_method and _REQUIRE_METHOD_RE.search(f"{dim.name} {dim.description}"):
                unresolved_reqs.append("Missing methodological or architectural detail")
            if dim.unresolved_questions:
                unresolved_reqs.append(f"{len(dim.unresolved_questions)} unresolved planned question(s)")

            if dim.total_evidence_count == 0 or dim.status == CoverageStatus.UNASSESSED:
                outcome = "insufficient_evidence"
            elif dim.has_conflicting_evidence or dim.status == CoverageStatus.UNRESOLVED:
                outcome = "materially_contradicted"
            elif dim.status == CoverageStatus.UNDER_INVESTIGATED:
                outcome = "insufficient_evidence"
            elif missing_entities or unresolved_reqs:
                outcome = "partially_supported"
            elif dim.status == CoverageStatus.INVESTIGATED:
                outcome = "adequately_supported"
            elif single_authoritative_primary:
                outcome = "adequately_supported"
                single_primary_supported_dims.append(dim.dimension_id)
            else:
                outcome = "partially_supported"

            for req in unresolved_reqs:
                if req not in unfulfilled_reqs_overall:
                    unfulfilled_reqs_overall.append(req)

            updated_dims.append(dim.model_copy(update={
                "sufficiency_outcome": outcome,
                "comparison_entities_covered": covered_entities,
                "comparison_entities_missing": missing_entities,
                "numerical_evidence_present": has_num,
                "methodological_detail_present": has_method,
                "unresolved_requirements": unresolved_reqs,
            }))

        contradiction_blockers = [
            g.gap_id for g in gaps
            if g.category == GapCategory.UNRESOLVED_CONTRADICTION
            or (g.category == GapCategory.UNSUPPORTED_MATERIAL_CLAIM and g.severity in (GapSeverity.CRITICAL, GapSeverity.HIGH))
        ]
        material_unmet = [
            d.dimension_id for d in updated_dims
            if d.sufficiency_outcome != "adequately_supported"
        ]
        critical_or_high_gaps = [
            g.gap_id for g in gaps
            if g.severity in (GapSeverity.CRITICAL, GapSeverity.HIGH)
        ]

        verif_incomplete_or_unmet = False
        verif_outcome = "unassessed"
        if claim_verification is not None:
            scv_d = claim_verification if isinstance(claim_verification, dict) else claim_verification.model_dump(mode="json")
            verif_outcome = str(scv_d.get("verification_sufficiency_outcome") or "unassessed")
            if verif_outcome in ("insufficient_evidence", "verification_incomplete", "material_disagreements_unresolved", "unavailable"):
                verif_incomplete_or_unmet = True

        # Sufficiency requires ALL material objectives/dimensions to be adequately supported,
        # no missing comparison entities, no contradiction blockers, no pending/deferred evidence,
        # verified report consistency, and no critical/high gaps.
        overall_sufficient = bool(
            updated_dims
            and passages
            and not material_unmet
            and not missing_entities_overall
            and not unfulfilled_reqs_overall
            and not contradiction_blockers
            and not critical_or_high_gaps
            and not pending_ids
            and not deferred_ids
            and not verif_incomplete_or_unmet
        )

        return updated_dims, {
            "overall_sufficient": overall_sufficient,
            "adequate_dimensions_count": sum(1 for d in updated_dims if d.sufficiency_outcome == "adequately_supported"),
            "total_dimensions_count": len(updated_dims),
            "unmet_dimension_ids": material_unmet,
            "single_primary_source_supported_dimensions": single_primary_supported_dims,
            "missing_comparison_entities": sorted(missing_entities_overall),
            "unfulfilled_requirements": unfulfilled_reqs_overall,
            "contradiction_blockers": contradiction_blockers,
            "critical_or_high_gap_ids": critical_or_high_gaps,
            "pending_evidence_count": len(pending_ids) + len(deferred_ids),
            "verification_sufficiency_outcome": verif_outcome,
            "basis": "material_objective_requirements_and_verification_state",
        }
