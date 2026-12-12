"""AXIOM Native Evidence Evaluator.

Implements multi-dimensional evaluation of retrieved evidence passages:
1. Retrieval relevance assessment (preserving raw search proximity).
2. Transparent, explainable source authority heuristics.
3. Substantive empirical evidence strength scoring.
4. Lexical and exact deduplication with provenance preservation.
5. Conservative, explainable contradiction detection across conflicting claims.
"""

from collections import defaultdict
import hashlib
import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple, Union

from app.engine.native.evidence.models import (
    ContradictionGroup,
    EvidenceEvaluation,
    EvidencePassage,
    EvidenceSource,
    EvaluatedEvidenceCollection,
    SourceType,
)
from app.engine.native.evidence.semantics import (
    split_propositional_sentences,
    verify_sentence_opposition,
)
from app.engine.native.perspective_discovery.diversity_scorer import _compute_lexical_jaccard

logger = logging.getLogger("axiom.engine.native.evidence.evaluator")

# ---------------------------------------------------------------------------
# Domain Authority Classification Rules
# ---------------------------------------------------------------------------

_GOVERNMENT_DOMAINS = {
    ".gov",
    ".mil",
    "nih.gov",
    "cdc.gov",
    "fda.gov",
    "who.int",
    "europa.eu",
    "nasa.gov",
    "nist.gov",
}

_ACADEMIC_PUBLISHER_DOMAINS = {
    ".edu",
    ".ac.uk",
    "arxiv.org",
    "biorxiv.org",
    "medrxiv.org",
    "nature.com",
    "science.org",
    "sciencedirect.com",
    "ieee.org",
    "springer.com",
    "cell.com",
    "thelancet.com",
    "nejm.org",
    "jamanetwork.com",
    "pnas.org",
    "wiley.com",
    "plos.org",
    "ncbi.nlm.nih.gov",
    "oup.com",
}

_ESTABLISHED_NEWS_DOMAINS = {
    "reuters.com",
    "bloomberg.com",
    "apnews.com",
    "wsj.com",
    "ft.com",
    "bbc.com",
    "bbc.co.uk",
    "nytimes.com",
    "economist.com",
    "technologyreview.com",
    "nature.com",
    "scientificamerican.com",
}

# shortcut: cap near-duplicate comparisons at 5,000, raise after profiling larger collections.
_MAX_NEAR_DUPLICATE_COMPARISONS = 5000

# Polarity opposing token pairs for conservative contradiction detection
_POSITIVE_POLARITY_TERMS = {
    "effective",
    "safe",
    "superior",
    "beneficial",
    "increased",
    "increases",
    "higher",
    "growth",
    "improved",
    "improves",
    "confirmed",
    "proves",
    "success",
    "successful",
    "favorable",
    "feasible",
}

_NEGATIVE_POLARITY_TERMS = {
    "ineffective",
    "unsafe",
    "inferior",
    "harmful",
    "decreased",
    "decreases",
    "lower",
    "decline",
    "worsened",
    "worsens",
    "refuted",
    "disproves",
    "failure",
    "unsuccessful",
    "unfavorable",
    "infeasible",
    "toxic",
    "toxicity",
}


def _extract_text_tokens(text: str) -> Set[Union[str, Tuple[str, str]]]:
    """Extract word unigrams and bigrams for lexical Jaccard comparison."""
    words = re.findall(r"\b[a-z0-9_-]+\b", text.lower())
    unigrams: Set[Union[str, Tuple[str, str]]] = set(words)
    bigrams: Set[Union[str, Tuple[str, str]]] = {
        (words[i], words[i + 1]) for i in range(len(words) - 1)
    }
    return unigrams.union(bigrams)


class NativeEvidenceEvaluator:
    """Evaluates relevance, authority, empirical strength, deduplication, and contradictions."""

    def __init__(
        self,
        deduplication_threshold: float = 0.85,
        relevance_threshold: float = 0.40,
    ) -> None:
        """Initialize the evidence evaluator.

        Args:
            deduplication_threshold: Jaccard threshold for near-duplicate clustering.
            relevance_threshold: Threshold below which a passage is flagged as low relevance.
        """
        self.deduplication_threshold = deduplication_threshold
        self.relevance_threshold = relevance_threshold

    def evaluate_collection(
        self,
        collection: EvaluatedEvidenceCollection,
        deduplicate: bool = True,
        detect_contradictions: bool = True,
    ) -> EvaluatedEvidenceCollection:
        """Evaluate an entire evidence collection, populating metrics, deduplicating, and tagging contradictions.

        Args:
            collection: EvaluatedEvidenceCollection containing retrieved EvidencePassages.
            deduplicate: If True, clusters and marks redundant passages.
            detect_contradictions: If True, identifies conflicting evidence clusters.

        Returns:
            Updated EvaluatedEvidenceCollection with complete evaluation data.
        """
        passages = list(collection.passages)
        evaluations: Dict[str, EvidenceEvaluation] = {}
        duplicate_clusters: Dict[str, List[EvidenceSource]] = defaultdict(list)

        # 1. Deduplication (Exact & Near-Duplicate)
        comparison_limit_reached = False
        if deduplicate and passages:
            canonical_passages, dup_map, dup_ids, comparison_limit_reached = self._deduplicate(passages)
            duplicate_clusters.update(dup_map)
        else:
            canonical_passages = passages
            dup_ids = set()

        # 2. Individual Passage Evaluation (Relevance, Authority, Strength)
        for p in canonical_passages:
            eval_res = self.evaluate_passage(p)
            evaluations[p.evidence_id] = eval_res

        for p in passages:
            if p.evidence_id in dup_ids:
                # Mark as duplicate in evaluations
                base_eval = evaluations.get(p.evidence_id) or self.evaluate_passage(p)
                evaluations[p.evidence_id] = EvidenceEvaluation(
                    relevance_score=base_eval.relevance_score,
                    source_authority_score=base_eval.source_authority_score,
                    evidence_strength_score=base_eval.evidence_strength_score,
                    quality_flags=list(set(base_eval.quality_flags + ["redundant_duplicate"])),
                    evaluation_method=base_eval.evaluation_method,
                    evaluation_notes="Duplicate or near-duplicate source relationship recorded in duplicate_clusters.",
                    uncertainty=base_eval.uncertainty,
                    is_duplicate=True,
                    is_contradictory=base_eval.is_contradictory,
                    potential_conflict_candidate=base_eval.potential_conflict_candidate,
                    conflict_assessment=base_eval.conflict_assessment,
                    contradiction_details=base_eval.contradiction_details,
                )

        # 3. Contradiction Detection
        contradiction_groups: List[ContradictionGroup] = []
        if detect_contradictions and len(canonical_passages) >= 2:
            contradiction_groups = self._detect_contradictions(canonical_passages)

            # Preserve heuristic candidates without claiming semantic verification.
            contradiction_passage_ids: Dict[str, ContradictionGroup] = {}
            for cg in contradiction_groups:
                for pid in cg.passage_ids:
                    contradiction_passage_ids[pid] = cg

            for pid, candidate in contradiction_passage_ids.items():
                if pid in evaluations:
                    old_eval = evaluations[pid]
                    evaluations[pid] = EvidenceEvaluation(
                        relevance_score=old_eval.relevance_score,
                        source_authority_score=old_eval.source_authority_score,
                        evidence_strength_score=old_eval.evidence_strength_score,
                        quality_flags=list(set(old_eval.quality_flags + ["potential_conflict_candidate"])),
                        evaluation_method=old_eval.evaluation_method,
                        evaluation_notes=old_eval.evaluation_notes,
                        uncertainty=max(old_eval.uncertainty, candidate.uncertainty),
                        is_duplicate=old_eval.is_duplicate,
                        is_contradictory=False,
                        potential_conflict_candidate=True,
                        conflict_assessment="potential_conflict_candidate",
                        contradiction_details=candidate.explanation,
                    )

        # 4. Construct Updated EvaluatedEvidenceCollection
        return EvaluatedEvidenceCollection(
            objective=collection.objective,
            plan_id=collection.plan_id,
            passages=canonical_passages,
            evaluations=evaluations,
            duplicate_clusters=dict(duplicate_clusters),
            contradictions=contradiction_groups,
            retrieval_stats=dict(collection.retrieval_stats),
            source_counts=dict(collection.source_counts),
            warnings=list(collection.warnings) + (
                ["Near-duplicate comparison limit reached; remaining passages were retained without comparison."]
                if comparison_limit_reached else []
            ),
            metadata=dict(collection.metadata),
        )

    # -----------------------------------------------------------------------
    # Individual Passage Evaluation
    # -----------------------------------------------------------------------

    def evaluate_passage(self, passage: EvidencePassage) -> EvidenceEvaluation:
        """Evaluate an individual evidence passage across relevance, authority, and empirical strength."""
        # A. Relevance Score
        rel_score = self.evaluate_relevance(passage)

        # B. Source Authority Score & Notes
        auth_score, auth_notes, auth_flag = self.evaluate_source_authority(passage.source)

        # C. Evidence Strength Score & Quality Flags
        strength_score, strength_flags, strength_notes = self.evaluate_evidence_strength(passage)

        flags = strength_flags
        if auth_flag:
            flags.append(auth_flag)
        if rel_score < self.relevance_threshold:
            flags.append("low_query_relevance")

        notes = f"{auth_notes} | {strength_notes}"

        # Uncertainty heuristic: higher when authority or strength is low
        uncertainty = round(max(0.05, 1.0 - ((auth_score + strength_score) / 2.0) * 0.9), 2)

        return EvidenceEvaluation(
            relevance_score=rel_score,
            source_authority_score=auth_score,
            evidence_strength_score=strength_score,
            quality_flags=sorted(list(set(flags))),
            evaluation_method="heuristic_explainable",
            evaluation_notes=notes,
            uncertainty=uncertainty,
            is_duplicate=False,
            is_contradictory=False,
            contradiction_details=None,
        )

    def evaluate_relevance(self, passage: EvidencePassage) -> float:
        """Measure query-to-passage relevance preserving raw retrieval signals."""
        # If passage came from vector retrieval, retrieval_score is cosine similarity [0.0, 1.0]
        if passage.retrieval_method == "vector_cosine":
            return round(max(0.0, min(1.0, float(passage.retrieval_score))), 3)

        # For web search, calculate query lexical overlap combined with provider score
        query_tokens = set(re.findall(r"\b[a-z0-9_-]+\b", passage.query.lower()))
        passage_tokens = set(re.findall(r"\b[a-z0-9_-]+\b", passage.text.lower()))

        if not query_tokens:
            return 0.50

        overlap = len(query_tokens.intersection(passage_tokens)) / len(query_tokens)
        raw_score = float(passage.retrieval_score) if passage.retrieval_score else 0.50
        # Weighted blend: 60% lexical overlap, 40% provider score
        blended = (overlap * 0.60) + (raw_score * 0.40)
        return round(max(0.0, min(1.0, blended)), 3)

    def evaluate_source_authority(self, source: EvidenceSource) -> Tuple[float, str, str]:
        """Classify source credibility using transparent, explainable indicators.

        Returns:
            Tuple of (authority_score, explanation_notes, quality_flag).
        """
        # Local document uploaded to authorized workspace
        if source.source_type == SourceType.LOCAL_DOCUMENT:
            return 0.85, "Authorized Workspace Knowledge Base Document", "internal_workspace_document"

        domain = (source.domain or "").lower()

        # Check Government and Official Institutions
        for gov in _GOVERNMENT_DOMAINS:
            if domain == gov or domain.endswith("." + gov):
                return 0.95, f"Official Institutional / Government Domain ({domain})", "official_government_source"

        # Check Academic & Peer-Reviewed Repositories
        for acad in _ACADEMIC_PUBLISHER_DOMAINS:
            if domain == acad or domain.endswith("." + acad):
                return 0.90, f"Academic / Peer-Reviewed Literature Repository ({domain})", "academic_peer_reviewed_source"

        # Check Established International News & Industry Publications
        for news in _ESTABLISHED_NEWS_DOMAINS:
            if domain == news or domain.endswith("." + news):
                return 0.75, f"Established International News / Industry Publication ({domain})", "established_news_source"

        # Known web source with domain
        if domain and domain != "unknown_web":
            return 0.50, f"General Web Domain ({domain}) - unverified editorial oversight", "general_web_source"

        # Unknown / Unclassified
        return 0.40, "Unclassified Source - insufficient domain reputation signals", "unclassified_source"

    def evaluate_evidence_strength(self, passage: EvidencePassage) -> Tuple[float, List[str], str]:
        """Assess substantive empirical depth and methodology indicators.

        Returns:
            Tuple of (strength_score, quality_flags, explanation_notes).
        """
        text = passage.text
        flags: List[str] = []
        notes_parts: List[str] = []
        score = 0.35  # Base score for non-empty text

        # 1. Quantitative Indicators: percentages, numbers, p-values, sample sizes
        has_percentages = bool(re.search(r"\b\d+(?:\.\d+)?%", text))
        has_p_values = bool(re.search(r"\bp\s*[<=]\s*0?\.\d+", text, re.IGNORECASE))
        has_sample_size = bool(re.search(r"\b(?:n\s*=\s*\d+|sample\s+size\s+of\s+\d+)\b", text, re.IGNORECASE))
        has_statistics = bool(re.search(r"\b(?:mean|median|standard\s+deviation|confidence\s+interval|hazard\s+ratio)\b", text, re.IGNORECASE))

        if has_percentages or has_p_values or has_sample_size or has_statistics:
            score += 0.30
            flags.append("has_quantitative_data")
            notes_parts.append("Contains quantitative metrics or statistical indicators.")

        # 2. Empirical Methodology Indicators
        method_match = bool(
            re.search(
                r"\b(?:randomized|controlled\s+trial|phase\s+[I|V|X]+|cohort|double-blind|placebo|methodology|experimental\s+data|benchmark|observational\s+study)\b",
                text,
                re.IGNORECASE,
            )
        )
        if method_match:
            score += 0.25
            flags.append("has_empirical_methodology")
            notes_parts.append("References empirical methodology or clinical trial structure.")

        # 3. Uncertainty and Limitations Acknowledgment
        has_limitations = bool(
            re.search(
                r"\b(?:limitation|limitations|caveat|caveats|preliminary|further\s+research\s+needed|confidence\s+interval|margin\s+of\s+error)\b",
                text,
                re.IGNORECASE,
            )
        )
        if has_limitations:
            score += 0.10
            flags.append("acknowledges_uncertainty")
            notes_parts.append("Explicitly acknowledges limitations or preliminary scope.")

        # If text is short and contains zero empirical markers
        if len(text) < 120 and not (has_percentages or method_match):
            flags.append("unsubstantiated_assertion")
            score = max(0.20, score - 0.10)
            notes_parts.append("Brief statement without explicit supporting data.")

        final_score = round(min(1.0, max(0.10, score)), 2)
        notes = " ".join(notes_parts) if notes_parts else "Standard informative statement."
        return final_score, flags, notes

    # -----------------------------------------------------------------------
    # Deduplication
    # -----------------------------------------------------------------------

    def _deduplicate(
        self,
        passages: List[EvidencePassage],
    ) -> Tuple[List[EvidencePassage], Dict[str, List[EvidenceSource]], Set[str], bool]:
        """Cluster exact duplicates and retain near-duplicate text with provenance."""
        canonical: List[EvidencePassage] = []
        duplicate_map: Dict[str, List[EvidenceSource]] = defaultdict(list)
        duplicate_ids: Set[str] = set()

        seen_exact_hashes: Dict[str, str] = {}  # hash -> canonical_evidence_id
        canonical_tokens: List[Tuple[str, Set[Union[str, Tuple[str, str]]]]] = []  # (ev_id, token_set)
        comparisons = 0
        comparison_limit_reached = False

        for p in passages:
            # 1. Exact text hash (normalized whitespace and lowercase)
            norm_text = " ".join(p.text.lower().split())
            text_hash = hashlib.sha256(norm_text.encode("utf-8")).hexdigest()

            if text_hash in seen_exact_hashes:
                canon_id = seen_exact_hashes[text_hash]
                duplicate_map[canon_id].append(p.source)
                duplicate_ids.add(p.evidence_id)
                continue

            # 2. Near-duplicate check via lexical Jaccard
            p_tokens = _extract_text_tokens(p.text)
            for canon_id, existing_tokens in canonical_tokens:
                if comparisons >= _MAX_NEAR_DUPLICATE_COMPARISONS:
                    comparison_limit_reached = True
                    break
                comparisons += 1
                sim = _compute_lexical_jaccard(p_tokens, existing_tokens)
                if sim >= self.deduplication_threshold:
                    duplicate_map[canon_id].append(p.source)
                    duplicate_ids.add(p.evidence_id)
                    break

            # A near match can still contain a distinct result, number, or caveat.
            seen_exact_hashes[text_hash] = p.evidence_id
            canonical_tokens.append((p.evidence_id, p_tokens))
            canonical.append(p)

        return canonical, duplicate_map, duplicate_ids, comparison_limit_reached

    # -----------------------------------------------------------------------
    # Contradiction Detection
    # -----------------------------------------------------------------------

    def _detect_contradictions(
        self,
        passages: List[EvidencePassage],
    ) -> List[ContradictionGroup]:
        """Identify potential conflicting assertions across passages within related queries."""
        groups: List[ContradictionGroup] = []
        n = len(passages)

        # Pairwise examination
        for i in range(n):
            for j in range(i + 1, n):
                p1 = passages[i]
                p2 = passages[j]

                conflict_info = self._analyze_pair_contradiction(p1, p2)
                if conflict_info is not None:
                    nature, explanation = conflict_info
                    groups.append(
                        ContradictionGroup(
                            topic_or_claim=f"{p1.query} vs {p2.query}",
                            passage_ids=[p1.evidence_id, p2.evidence_id],
                            nature_of_conflict=nature,
                            explanation=explanation,
                            contradiction_score=0.25,
                            detection_method="shared_topic_opposing_polarity_terms",
                            uncertainty=0.75,
                        )
                    )

        return groups

    def _analyze_pair_contradiction(
        self,
        p1: EvidencePassage,
        p2: EvidencePassage,
    ) -> Optional[Tuple[str, str]]:
        """Flag scope-aligned opposing propositions at sentence level without cross-scope false positives."""
        if p1.evidence_id == p2.evidence_id:
            return None

        sents1 = split_propositional_sentences(p1.text)
        sents2 = split_propositional_sentences(p2.text)

        for s1 in sents1:
            for s2 in sents2:
                is_opp, reason = verify_sentence_opposition(
                    s1,
                    s2,
                    claim_source=p1.source,
                    passage_source=p2.source,
                    min_overlap=0.35,
                )
                if is_opp:
                    explanation = (
                        f"Potential conflict candidate from scope-aware opposing-polarity heuristic between "
                        f"[{p1.evidence_id}] and [{p2.evidence_id}]: {reason}. This is unverified and requires "
                        "E5/E9-B downstream claim validation."
                    )
                    return "potential_conflict_candidate", explanation

        return None
