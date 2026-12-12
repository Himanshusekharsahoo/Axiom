"""Diversity Scorer and MMR Selection for AXIOM Native Perspective Discovery.

Implements Stance-Prioritized Maximal Marginal Relevance (MMR) candidate selection with support for:
1. Embedding-based cosine similarity when a verified embedding provider is available.
2. Deterministic lexical Jaccard fallback when embeddings are absent or fail.
3. Explicit redundancy threshold filtering to eliminate duplicates and near-duplicates.
4. Primary epistemic stance diversity tiering (unseen stances prioritized over seen stances).
5. Secondary MMR score ranking within each stance-priority tier.
6. Deterministic tie-breaking (higher confidence -> alphabetical by role_name -> candidate index).
7. Safe candidate shortage and empty candidate handling.

CRITICAL: Semantic similarity values are NEVER fabricated when embeddings are unavailable.
The active method ('embedding_cosine' or 'lexical_jaccard') is explicitly tracked and reported.
"""

import logging
import math
import re
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, Union

from app.engine.native.perspective_discovery.models import (
    EpistemicStance,
    PerspectiveItem,
)

logger = logging.getLogger("axiom.engine.perspective_discovery.diversity_scorer")


def _cosine_similarity(vec_a: List[float], vec_b: List[float]) -> float:
    """Compute cosine similarity between two numeric vectors."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot_product = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    similarity = dot_product / (norm_a * norm_b)
    return max(0.0, min(1.0, float(similarity)))


def _extract_lexical_features(item: PerspectiveItem) -> Set[Union[str, Tuple[str, str]]]:
    """Extract token unigrams and bigrams from perspective text fields."""
    combined = (
        f"{item.role_name} {item.role_description} "
        f"{' '.join(item.core_investigative_questions)} "
        f"{' '.join(item.suggested_search_keywords)}"
    ).lower()

    words = re.findall(r"\b[a-z0-9_-]+\b", combined)
    unigrams: Set[Union[str, Tuple[str, str]]] = set(words)
    bigrams: Set[Union[str, Tuple[str, str]]] = {
        (words[i], words[i + 1]) for i in range(len(words) - 1)
    }
    return unigrams.union(bigrams)


def _compute_lexical_jaccard(
    features_a: Set[Union[str, Tuple[str, str]]],
    features_b: Set[Union[str, Tuple[str, str]]],
) -> float:
    """Compute Jaccard similarity over extracted lexical feature sets."""
    if not features_a or not features_b:
        return 0.0
    intersection = len(features_a.intersection(features_b))
    union = len(features_a.union(features_b))
    if union == 0:
        return 0.0
    return max(0.0, min(1.0, intersection / union))


class DiversityScorer:
    """Evaluates candidate similarity and selects diverse perspective subsets via MMR."""

    def __init__(
        self,
        embedding_provider: Optional[Any] = None,
        redundancy_threshold: float = 0.85,
        lambda_param: float = 0.65,
    ) -> None:
        """Initialize DiversityScorer.

        Args:
            embedding_provider: Optional verified embedding provider or callable.
            redundancy_threshold: Maximum allowed pairwise similarity before a candidate
                                  is discarded as redundant (default 0.85).
            lambda_param: MMR weight balancing relevance/confidence (lambda) vs
                          diversity (1 - lambda) (default 0.65).
        """
        self.embedding_provider = embedding_provider
        self.redundancy_threshold = redundancy_threshold
        self.lambda_param = lambda_param

    def compute_similarity_matrix(
        self,
        candidates: List[PerspectiveItem],
    ) -> Tuple[List[List[float]], str]:
        """Compute an N x N pairwise similarity matrix using embeddings or lexical fallback.

        Returns:
            Tuple of (similarity_matrix, method_name) where method_name is either
            'embedding_cosine' or 'lexical_jaccard'.
        """
        n = len(candidates)
        if n == 0:
            return [], "none"
        if n == 1:
            return [[1.0]], "identity"

        # 1. Attempt embedding-based similarity if provider is present
        if self.embedding_provider is not None:
            try:
                candidate_texts = [
                    f"{c.role_name}: {c.role_description} {' '.join(c.suggested_search_keywords)}"
                    for c in candidates
                ]

                embeddings: Optional[List[List[float]]] = None

                if hasattr(self.embedding_provider, "get_embeddings"):
                    embeddings = self.embedding_provider.get_embeddings(candidate_texts)
                elif hasattr(self.embedding_provider, "get_embedding"):
                    embeddings = [
                        self.embedding_provider.get_embedding(txt) for txt in candidate_texts
                    ]
                elif callable(self.embedding_provider):
                    embeddings = self.embedding_provider(candidate_texts)

                if embeddings and len(embeddings) == n and all(isinstance(v, list) for v in embeddings):
                    matrix = [[0.0] * n for _ in range(n)]
                    for i in range(n):
                        matrix[i][i] = 1.0
                        for j in range(i + 1, n):
                            sim = _cosine_similarity(embeddings[i], embeddings[j])
                            matrix[i][j] = sim
                            matrix[j][i] = sim
                    return matrix, "embedding_cosine"
                else:
                    logger.warning(
                        "Embedding provider output did not match expected structure; falling back to lexical."
                    )
            except Exception as exc:
                logger.warning(
                    "Embedding provider failed (%s); engaging deterministic lexical fallback.", exc
                )

        # 2. Deterministic lexical fallback
        # Do NOT fabricate semantic cosine similarity; compute genuine lexical Jaccard
        feature_sets = [_extract_lexical_features(c) for c in candidates]
        matrix = [[0.0] * n for _ in range(n)]
        for i in range(n):
            matrix[i][i] = 1.0
            for j in range(i + 1, n):
                sim = _compute_lexical_jaccard(feature_sets[i], feature_sets[j])
                matrix[i][j] = sim
                matrix[j][i] = sim

        return matrix, "lexical_jaccard"

    def select_perspectives(
        self,
        candidates: List[PerspectiveItem],
        target_count: int = 3,
    ) -> Tuple[List[PerspectiveItem], Dict[str, Any]]:
        """Select up to target_count diverse perspectives using Stance-Prioritized Maximal Marginal Relevance (MMR).

        Selection Order Hierarchy:
        1. Redundancy Threshold Check:
           - Candidates whose maximum similarity to any already-selected candidate meets or exceeds
             redundancy_threshold are pruned from consideration.
        2. Primary Tier - Epistemic Stance Diversity:
           - Candidates possessing an epistemic stance not yet represented in the selected set
             (stance_bonus = 1) take strict selection priority over candidates whose stance is already
             represented (stance_bonus = 0).
        3. Secondary Tier - MMR Score Evaluation:
           - Within the same stance-priority tier, candidates are ranked by their MMR score:
             MMR = lambda_param * relevance - (1 - lambda_param) * max_similarity_to_selected.
        4. Deterministic Tie-Breaking:
           - If MMR scores are equal (evaluated to 6 decimal places):
             a. Candidate with higher confidence_score.
             b. Candidate with alphabetically lower role_name.
             c. Stable original candidate index.

        Args:
            candidates: Pool of candidate perspectives.
            target_count: Number of perspectives desired.

        Returns:
            Tuple of (selected_perspectives, metadata_dict).
        """
        # Empty candidate behavior
        if not candidates:
            return [], {
                "total_candidates": 0,
                "selected_count": 0,
                "method": "none",
                "diversity_score": 1.0,
                "shortage": False,
                "redundant_eliminated": 0,
            }

        # Single candidate behavior
        if len(candidates) == 1:
            return [candidates[0]], {
                "total_candidates": 1,
                "selected_count": 1,
                "method": "identity",
                "diversity_score": 1.0,
                "shortage": target_count > 1,
                "redundant_eliminated": 0,
            }

        similarity_matrix, method = self.compute_similarity_matrix(candidates)
        n = len(candidates)

        selected_indices: List[int] = []
        remaining_indices: List[int] = list(range(n))
        redundant_eliminated = 0

        # Initial selection: Candidate with highest confidence score
        # Deterministic tie-breaker: alphabetical by role_name, then index
        initial_best = max(
            remaining_indices,
            key=lambda idx: (
                candidates[idx].confidence_score,
                -len(candidates[idx].role_name),
                candidates[idx].role_name,
            ),
        )
        selected_indices.append(initial_best)
        remaining_indices.remove(initial_best)

        # Iterative MMR selection
        while len(selected_indices) < target_count and remaining_indices:
            best_idx: Optional[int] = None
            best_mmr_score = -float("inf")

            candidates_to_eliminate: List[int] = []

            for idx in remaining_indices:
                cand = candidates[idx]
                # Max similarity to any already-selected candidate
                max_sim_to_selected = max(similarity_matrix[idx][s_idx] for s_idx in selected_indices)

                # Check explicit redundancy threshold
                if max_sim_to_selected >= self.redundancy_threshold:
                    candidates_to_eliminate.append(idx)
                    continue

                # MMR formulation: lambda * relevance - (1 - lambda) * max_similarity
                mmr_score = (
                    self.lambda_param * cand.confidence_score
                    - (1.0 - self.lambda_param) * max_sim_to_selected
                )

                # Primary Tier: Epistemic Stance Diversity Priority
                # Candidates with an epistemic stance not yet present in selected_stances
                # take strict priority (stance_bonus = 1) over already represented stances (stance_bonus = 0).
                selected_stances = {candidates[s].epistemic_stance for s in selected_indices}
                stance_bonus = 1 if cand.epistemic_stance not in selected_stances else 0

                # Evaluate selection hierarchy:
                # Tier 1: Primary Stance Diversity (stance_bonus)
                # Tier 2: MMR Score (relevance vs. diversity balance)
                # Tier 3: Deterministic Tie-Breaking (confidence -> alphabetical role_name)
                is_better = False
                if best_idx is None:
                    is_better = True
                else:
                    best_cand = candidates[best_idx]
                    best_stance_bonus = 1 if best_cand.epistemic_stance not in selected_stances else 0

                    if stance_bonus > best_stance_bonus:
                        is_better = True
                    elif stance_bonus == best_stance_bonus:
                        if round(mmr_score, 6) > round(best_mmr_score, 6):
                            is_better = True
                        elif round(mmr_score, 6) == round(best_mmr_score, 6):
                            # Deterministic Tie-Break 1: Higher confidence score
                            if cand.confidence_score > best_cand.confidence_score:
                                is_better = True
                            elif cand.confidence_score == best_cand.confidence_score:
                                # Deterministic Tie-Break 2: Alphabetical by role name
                                if cand.role_name < best_cand.role_name:
                                    is_better = True

                if is_better:
                    best_mmr_score = mmr_score
                    best_idx = idx

            # Remove redundant candidates from future consideration
            for el_idx in candidates_to_eliminate:
                remaining_indices.remove(el_idx)
                redundant_eliminated += 1

            if best_idx is None:
                # No valid non-redundant candidates remain
                break

            selected_indices.append(best_idx)
            remaining_indices.remove(best_idx)

        # Calculate overall diversity score (1.0 - mean pairwise similarity of selected)
        diversity_score = 1.0
        if len(selected_indices) > 1:
            pairs = [
                similarity_matrix[i][j]
                for idx_i, i in enumerate(selected_indices)
                for j in selected_indices[idx_i + 1 :]
            ]
            mean_similarity = sum(pairs) / len(pairs) if pairs else 0.0
            diversity_score = round(max(0.0, min(1.0, 1.0 - mean_similarity)), 4)

        shortage = len(selected_indices) < target_count

        metadata = {
            "total_candidates": n,
            "selected_count": len(selected_indices),
            "method": method,
            "diversity_score": diversity_score,
            "shortage": shortage,
            "redundant_eliminated": redundant_eliminated,
        }

        selected_items = [candidates[i] for i in selected_indices]
        return selected_items, metadata
