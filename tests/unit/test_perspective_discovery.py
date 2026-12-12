"""AXIOM Phase 2C Dedicated Unit Tests for Native Perspective Discovery.

Comprehensive test suite verifying:
1. Valid structured output generation and parsing.
2. Invalid model output and JSON syntax errors.
3. Missing fields and Pydantic validation boundaries.
4. Empty topic validation and edge cases.
5. Domain classification across all 6 research domains.
6. Perspective diversity and epistemic stance coverage.
7. Duplicate elimination via redundancy threshold.
8. Embedding provider failure and graceful fallback.
9. Deterministic lexical fallback without fabricated embeddings.
10. Deterministic MMR candidate selection and tie-breaking.
11. Candidate shortage behavior and metadata reporting.
12. Zero candidate input behavior.
13. Sync and async timeout enforcement.
14. Provider exception mapping and secret sanitization.
15. Cancellation token behavior (sync and async).
16. Legacy output formatting compatibility with Stanford STORM.
17. Complete audit provenance serialization and hypothesis classification.
"""

import asyncio
import json
import time
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import ValidationError

from app.core.exceptions import (
    ProviderAuthenticationError,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderError,
    ProviderQuotaError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from app.engine.native.perspective_discovery import (
    AxiomPersonaGeneratorFacade,
    DiversityScorer,
    DomainAnalyzer,
    DomainProfile,
    EpistemicStance,
    EvidenceType,
    NativePerspectiveDiscoveryEngine,
    PerspectiveDiscoveryCancelledError,
    PerspectiveDiscoveryError,
    PerspectiveDiscoveryProviderError,
    PerspectiveDiscoveryTimeoutError,
    PerspectiveDiscoveryValidationError,
    PerspectiveItem,
    PerspectiveProvenanceItem,
    PerspectiveProviderAdapter,
    PerspectiveSet,
    PerspectiveSynthesizer,
    ResearchDomain,
    generate_persona,
    sanitize_secret,
)


# =============================================================================
# 1. DOMAIN ANALYZER TESTS
# =============================================================================


class TestDomainAnalyzer:
    """Tests for deterministic domain classification and research dimensions."""

    @pytest.fixture
    def analyzer(self) -> DomainAnalyzer:
        return DomainAnalyzer()

    def test_domain_classification_technology(self, analyzer: DomainAnalyzer):
        profile = analyzer.analyze("Distributed Kubernetes microservices architecture and deep learning")
        assert profile.domain == ResearchDomain.TECHNOLOGY
        assert profile.confidence >= 0.60
        assert len(profile.research_dimensions) == 5
        assert "Technical Architecture & System Mechanics" in profile.research_dimensions
        assert any(k in ["kubernetes", "deep learning", "architecture", "microservices"] for k in profile.detected_keywords)

    def test_domain_classification_science_and_medicine(self, analyzer: DomainAnalyzer):
        profile = analyzer.analyze("Clinical trial endpoints for oncology drug discovery and mRNA vaccines")
        assert profile.domain == ResearchDomain.SCIENCE_AND_MEDICINE
        assert profile.confidence >= 0.60
        assert "Clinical Efficacy, Safety Profile & Adverse Reactions" in profile.research_dimensions

    def test_domain_classification_finance_and_economics(self, analyzer: DomainAnalyzer):
        profile = analyzer.analyze("Monetary policy, interest rate shifts, and banking liquidity in capital markets")
        assert profile.domain == ResearchDomain.FINANCE_AND_ECONOMICS
        assert profile.confidence >= 0.60
        assert "Macroeconomic Trends, Monetary Policy & Market Cycles" in profile.research_dimensions

    def test_domain_classification_policy_and_governance(self, analyzer: DomainAnalyzer):
        profile = analyzer.analyze("Antitrust enforcement, regulatory compliance, and statutory authority in administrative law")
        assert profile.domain == ResearchDomain.POLICY_AND_GOVERNANCE
        assert profile.confidence >= 0.60
        assert "Statutory Authority, Legislative Frameworks & Jurisdictional Scope" in profile.research_dimensions

    def test_domain_classification_society_and_humanities(self, analyzer: DomainAnalyzer):
        profile = analyzer.analyze("Cultural heritage, social inequality, and moral philosophy in modern education")
        assert profile.domain == ResearchDomain.SOCIETY_AND_HUMANITIES
        assert profile.confidence >= 0.60
        assert "Cultural Dynamics, Historical Precedents & Societal Evolution" in profile.research_dimensions

    def test_domain_classification_general_research_fallback(self, analyzer: DomainAnalyzer):
        profile = analyzer.analyze("Uncommon abstract observation without domain cues")
        assert profile.domain == ResearchDomain.GENERAL_RESEARCH
        assert profile.confidence == 0.50
        assert len(profile.detected_keywords) == 0

    def test_empty_topic_rejected(self, analyzer: DomainAnalyzer):
        with pytest.raises(PerspectiveDiscoveryValidationError) as exc_info:
            analyzer.analyze("   ")
        assert "Topic cannot be empty" in str(exc_info.value)

    def test_heuristic_classification_notes_disclaimer(self, analyzer: DomainAnalyzer):
        profile = analyzer.analyze("Quantum cryptography algorithms")
        assert "not equivalent to verified domain expertise" in profile.heuristic_notes.lower()


# =============================================================================
# 2. DATA MODELS & VALIDATION TESTS
# =============================================================================


class TestPerspectiveModels:
    """Tests for Pydantic v2 validation, confidence bounds, and provenance records."""

    def test_perspective_item_valid(self):
        prov = PerspectiveProvenanceItem(
            source="llm_generation",
            generator_id="axiom_v1",
            model_id="gpt-4o-mini",
            is_synthetic=False,
            evidence_type=EvidenceType.GENERATED_HYPOTHESIS,
        )
        item = PerspectiveItem(
            role_name="Lead Security Architect",
            role_description="Examines attack surfaces, side-channel vulnerabilities, and cryptographic boundaries.",
            epistemic_stance=EpistemicStance.SKEPTICAL,
            core_investigative_questions=["Where are the primary threat surfaces?"],
            suggested_search_keywords=["security", "vulnerabilities"],
            provenance=prov,
            confidence_score=0.88,
            is_hypothesis=True,
        )
        assert item.role_name == "Lead Security Architect"
        assert item.to_persona_string() == (
            "Lead Security Architect: Examines attack surfaces, side-channel vulnerabilities, "
            "and cryptographic boundaries."
        )

    def test_confidence_bounds_validation(self):
        prov = PerspectiveProvenanceItem(source="test", generator_id="test")
        with pytest.raises(ValidationError):
            PerspectiveItem(
                role_name="Role",
                role_description="Description that is sufficiently long for validation.",
                epistemic_stance=EpistemicStance.ANALYTICAL,
                core_investigative_questions=["Question?"],
                suggested_search_keywords=["kw"],
                provenance=prov,
                confidence_score=1.5,  # Exceeds 1.0 bound
            )

        with pytest.raises(ValidationError):
            PerspectiveItem(
                role_name="Role",
                role_description="Description that is sufficiently long for validation.",
                epistemic_stance=EpistemicStance.ANALYTICAL,
                core_investigative_questions=["Question?"],
                suggested_search_keywords=["kw"],
                provenance=prov,
                confidence_score=-0.1,  # Below 0.0 bound
            )

    def test_missing_fields_validation(self):
        prov = PerspectiveProvenanceItem(source="test", generator_id="test")
        with pytest.raises(ValidationError):
            # Missing role_name and epistemic_stance
            PerspectiveItem(  # type: ignore[call-arg]
                role_description="Description only without role name.",
                core_investigative_questions=["Q?"],
                suggested_search_keywords=["kw"],
                provenance=prov,
            )

    def test_empty_list_fields_rejected(self):
        prov = PerspectiveProvenanceItem(source="test", generator_id="test")
        with pytest.raises(ValidationError):
            PerspectiveItem(
                role_name="Role",
                role_description="Valid length description for testing.",
                epistemic_stance=EpistemicStance.STRATEGIC,
                core_investigative_questions=[],  # Empty list rejected
                suggested_search_keywords=["kw"],
                provenance=prov,
            )

    def test_provenance_serialization_and_evidence_type(self):
        prov = PerspectiveProvenanceItem(
            source="deterministic_domain_heuristic",
            generator_id="axiom_native_synthesizer_fallback",
            is_synthetic=True,
            evidence_type=EvidenceType.SYNTHETIC_FALLBACK,
        )
        dumped = prov.model_dump()
        assert dumped["is_synthetic"] is True
        assert dumped["evidence_type"] == "synthetic_fallback"
        assert dumped["source"] == "deterministic_domain_heuristic"

    def test_perspective_set_empty_topic_rejected(self):
        domain = DomainProfile(
            domain=ResearchDomain.TECHNOLOGY,
            confidence=0.8,
            detected_keywords=["ai"],
            research_dimensions=["dim"],
        )
        with pytest.raises(ValidationError):
            PerspectiveSet(
                topic="   ",  # Whitespace only rejected
                domain_profile=domain,
                perspectives=[],
            )


# =============================================================================
# 3. PROVIDER ADAPTER TESTS
# =============================================================================


class TestPerspectiveProviderAdapter:
    """Tests for structured output parsing, error mapping, timeout, and secret masking."""

    @pytest.fixture
    def domain_profile(self) -> DomainProfile:
        return DomainProfile(
            domain=ResearchDomain.TECHNOLOGY,
            confidence=0.85,
            detected_keywords=["ai"],
            research_dimensions=["Architecture", "Scalability"],
        )

    def test_valid_structured_output_json_plain(self, domain_profile: DomainProfile):
        sample_json = json.dumps([
            {
                "role_name": "Machine Learning Systems Architect",
                "role_description": "Examines parallel training architectures and model pipeline throughput.",
                "epistemic_stance": "analytical",
                "core_investigative_questions": ["How do training pipelines scale across nodes?"],
                "suggested_search_keywords": ["distributed training", "pipeline parallelism"],
            },
            {
                "role_name": "Adversarial Robustness Evaluator",
                "role_description": "Audits gradient poisoning and model evasion attack surfaces.",
                "epistemic_stance": "skeptical",
                "core_investigative_questions": ["What perturbation attacks bypass inference defense?"],
                "suggested_search_keywords": ["adversarial attack", "model robustness"],
            },
        ])

        mock_provider = MagicMock()
        mock_provider.is_configured = True
        mock_provider.model = "gpt-4o-mini"
        mock_provider.generate_text.return_value = sample_json

        adapter = PerspectiveProviderAdapter(provider=mock_provider)
        candidates = adapter.generate_candidates("Distributed AI Training", domain_profile, num_candidates=2)

        assert len(candidates) == 2
        assert candidates[0].role_name == "Machine Learning Systems Architect"
        assert candidates[0].epistemic_stance == EpistemicStance.ANALYTICAL
        assert candidates[0].provenance.source == "llm_generation"
        assert candidates[0].provenance.is_synthetic is False
        assert candidates[1].epistemic_stance == EpistemicStance.SKEPTICAL

    def test_valid_structured_output_markdown_fences(self, domain_profile: DomainProfile):
        sample_raw = "```json\n" + json.dumps([
            {
                "role_name": "Scalability Engineer",
                "role_description": "Focuses on latency and throughput characteristics under load.",
                "epistemic_stance": "practitioner",
                "core_investigative_questions": ["What is the p99 latency profile?"],
                "suggested_search_keywords": ["latency", "benchmarking"],
            }
        ]) + "\n```"

        mock_provider = MagicMock()
        mock_provider.is_configured = True
        mock_provider.generate_text.return_value = sample_raw

        adapter = PerspectiveProviderAdapter(provider=mock_provider)
        candidates = adapter.generate_candidates("Cloud Infrastructure", domain_profile, num_candidates=1)
        assert len(candidates) == 1
        assert candidates[0].role_name == "Scalability Engineer"

    def test_invalid_model_output_json_syntax(self, domain_profile: DomainProfile):
        mock_provider = MagicMock()
        mock_provider.is_configured = True
        mock_provider.generate_text.return_value = "Not valid JSON: [{role_name: missing quotes"

        adapter = PerspectiveProviderAdapter(provider=mock_provider)
        with pytest.raises(PerspectiveDiscoveryProviderError) as exc_info:
            adapter.generate_candidates("Topic", domain_profile)
        assert "Malformed model response" in str(exc_info.value)

    def test_empty_response_handling(self, domain_profile: DomainProfile):
        mock_provider = MagicMock()
        mock_provider.is_configured = True
        mock_provider.generate_text.return_value = "   "

        adapter = PerspectiveProviderAdapter(provider=mock_provider)
        with pytest.raises(PerspectiveDiscoveryProviderError) as exc_info:
            adapter.generate_candidates("Topic", domain_profile)
        assert "empty response" in str(exc_info.value).lower()

    def test_missing_fields_in_candidates(self, domain_profile: DomainProfile):
        # Items missing role_name and description
        bad_json = json.dumps([{"invalid_field": 123}, {"another_bad": "xyz"}])
        mock_provider = MagicMock()
        mock_provider.is_configured = True
        mock_provider.generate_text.return_value = bad_json

        adapter = PerspectiveProviderAdapter(provider=mock_provider)
        with pytest.raises(PerspectiveDiscoveryProviderError) as exc_info:
            adapter.generate_candidates("Topic", domain_profile)
        assert "failed validation" in str(exc_info.value)

    def test_secret_sanitization_in_errors(self, domain_profile: DomainProfile):
        mock_provider = MagicMock()
        mock_provider.is_configured = True
        mock_provider.generate_text.side_effect = ProviderError(
            "Failed with credentials sk-proj-1234567890abcdef12345678"
        )

        adapter = PerspectiveProviderAdapter(provider=mock_provider)
        with pytest.raises(PerspectiveDiscoveryProviderError) as exc_info:
            adapter.generate_candidates("Topic", domain_profile)

        error_msg = str(exc_info.value)
        assert "sk-proj-12345" not in error_msg
        assert "[REDACTED_API_KEY]" in error_msg

    def test_provider_timeout_mapping(self, domain_profile: DomainProfile):
        mock_provider = MagicMock()
        mock_provider.is_configured = True
        mock_provider.generate_text.side_effect = ProviderTimeoutError("Request timed out after 30s")

        adapter = PerspectiveProviderAdapter(provider=mock_provider, default_timeout=30.0)
        with pytest.raises(PerspectiveDiscoveryTimeoutError) as exc_info:
            adapter.generate_candidates("Topic", domain_profile)
        assert "timed out" in str(exc_info.value).lower()

    def test_provider_exception_mappings(self, domain_profile: DomainProfile):
        mock_provider = MagicMock()
        mock_provider.is_configured = True
        adapter = PerspectiveProviderAdapter(provider=mock_provider)

        # Authentication error
        mock_provider.generate_text.side_effect = ProviderAuthenticationError("Invalid API key sk-test-1234567890")
        with pytest.raises(PerspectiveDiscoveryProviderError) as exc_1:
            adapter.generate_candidates("Topic", domain_profile)
        assert "ProviderAuthenticationError" in str(exc_1.value)
        assert "sk-test" not in str(exc_1.value)

        # Quota error
        mock_provider.generate_text.side_effect = ProviderQuotaError("Quota exceeded")
        with pytest.raises(PerspectiveDiscoveryProviderError) as exc_2:
            adapter.generate_candidates("Topic", domain_profile)
        assert "ProviderQuotaError" in str(exc_2.value)

        # Rate limit error
        mock_provider.generate_text.side_effect = ProviderRateLimitError("Rate limit exceeded")
        with pytest.raises(PerspectiveDiscoveryProviderError) as exc_3:
            adapter.generate_candidates("Topic", domain_profile)
        assert "ProviderRateLimitError" in str(exc_3.value)

    def test_unconfigured_provider_raises_cleanly(self, domain_profile: DomainProfile):
        adapter = PerspectiveProviderAdapter(provider=None)
        assert not adapter.is_configured
        with pytest.raises(PerspectiveDiscoveryProviderError) as exc_info:
            adapter.generate_candidates("Topic", domain_profile)
        assert "not configured" in str(exc_info.value).lower()

    @pytest.mark.asyncio
    async def test_async_generation_and_timeout(self, domain_profile: DomainProfile):
        async def mock_async_slow(*args, **kwargs):
            await asyncio.sleep(0.5)
            return "[]"

        mock_provider = MagicMock()
        mock_provider.is_configured = True
        mock_provider.generate_text_async = mock_async_slow

        adapter = PerspectiveProviderAdapter(provider=mock_provider)
        with pytest.raises(PerspectiveDiscoveryTimeoutError):
            await adapter.generate_candidates_async("Topic", domain_profile, timeout=0.05)


# =============================================================================
# 4. PERSPECTIVE SYNTHESIZER TESTS
# =============================================================================


class TestPerspectiveSynthesizer:
    """Tests for perspective candidate synthesis and deterministic fallback."""

    @pytest.fixture
    def domain_profile(self) -> DomainProfile:
        return DomainProfile(
            domain=ResearchDomain.TECHNOLOGY,
            confidence=0.9,
            detected_keywords=["quantum"],
            research_dimensions=["Architecture", "Scalability", "Risk", "Operations"],
        )

    def test_deterministic_fallback_generation(self, domain_profile: DomainProfile):
        synthesizer = PerspectiveSynthesizer(adapter=None)
        candidates = synthesizer.generate_candidates("Quantum Machine Learning", domain_profile, target_count=6)

        assert len(candidates) == 6
        stances = {c.epistemic_stance for c in candidates}
        assert EpistemicStance.ANALYTICAL in stances
        assert EpistemicStance.SKEPTICAL in stances
        assert EpistemicStance.STRATEGIC in stances
        assert EpistemicStance.PRACTITIONER in stances

        # Explicitly verify synthetic fallback provenance
        for c in candidates:
            assert c.provenance.is_synthetic is True
            assert c.provenance.evidence_type == EvidenceType.SYNTHETIC_FALLBACK
            assert "synthetic fallback" in c.provenance.notes.lower()

    def test_adapter_failure_engages_deterministic_fallback(self, domain_profile: DomainProfile):
        mock_adapter = MagicMock()
        mock_adapter.is_configured = True
        mock_adapter.generate_candidates.side_effect = PerspectiveDiscoveryProviderError("API failure")

        synthesizer = PerspectiveSynthesizer(adapter=mock_adapter)
        candidates = synthesizer.generate_candidates("Topic", domain_profile, target_count=4)

        assert len(candidates) >= 4
        assert all(c.provenance.is_synthetic for c in candidates)

    def test_candidate_shortage_supplemented_deterministically(self, domain_profile: DomainProfile):
        # Adapter returns only 1 candidate
        prov = PerspectiveProvenanceItem(source="llm_generation", generator_id="v1", is_synthetic=False)
        single_cand = PerspectiveItem(
            role_name="Single LLM Role",
            role_description="Description of LLM role that is sufficiently detailed.",
            epistemic_stance=EpistemicStance.ANALYTICAL,
            core_investigative_questions=["Q?"],
            suggested_search_keywords=["kw"],
            provenance=prov,
        )
        mock_adapter = MagicMock()
        mock_adapter.is_configured = True
        mock_adapter.generate_candidates.return_value = [single_cand]

        synthesizer = PerspectiveSynthesizer(adapter=mock_adapter)
        candidates = synthesizer.generate_candidates("Topic", domain_profile, target_count=4)

        assert len(candidates) >= 4
        assert candidates[0].provenance.is_synthetic is False  # LLM one
        assert any(c.provenance.is_synthetic for c in candidates[1:])  # Supplemented ones


# =============================================================================
# 5. DIVERSITY SCORER & MMR SELECTION TESTS
# =============================================================================


class TestDiversityScorer:
    """Tests for MMR diversity selection, cosine embedding, lexical fallback, and edge cases."""

    def _make_candidate(
        self,
        name: str,
        desc: str,
        stance: EpistemicStance,
        keywords: List[str],
        conf: float = 0.8,
    ) -> PerspectiveItem:
        return PerspectiveItem(
            role_name=name,
            role_description=desc,
            epistemic_stance=stance,
            core_investigative_questions=["Investigative question?"],
            suggested_search_keywords=keywords,
            provenance=PerspectiveProvenanceItem(source="test", generator_id="test"),
            confidence_score=conf,
        )

    def test_embedding_provider_cosine_similarity(self):
        # Mock embedding provider returning orthogonal vs identical vectors
        mock_embedding_provider = MagicMock()
        mock_embedding_provider.get_embeddings.return_value = [
            [1.0, 0.0, 0.0],
            [0.0, 1.0, 0.0],
            [1.0, 0.0, 0.0],  # Identical to first
        ]

        scorer = DiversityScorer(embedding_provider=mock_embedding_provider, redundancy_threshold=0.85)

        c1 = self._make_candidate("Cand1", "Description one here.", EpistemicStance.ANALYTICAL, ["k1"])
        c2 = self._make_candidate("Cand2", "Description two here.", EpistemicStance.SKEPTICAL, ["k2"])
        c3 = self._make_candidate("Cand3", "Description three duplicate.", EpistemicStance.ANALYTICAL, ["k1"])

        matrix, method = scorer.compute_similarity_matrix([c1, c2, c3])
        assert method == "embedding_cosine"
        assert matrix[0][1] == 0.0  # Orthogonal
        assert matrix[0][2] == 1.0  # Identical

    def test_embedding_provider_failure_graceful_lexical_fallback(self):
        mock_embedding_provider = MagicMock()
        mock_embedding_provider.get_embeddings.side_effect = RuntimeError("Embedding service unavailable")

        scorer = DiversityScorer(embedding_provider=mock_embedding_provider)

        c1 = self._make_candidate("Security Lead", "Focuses on threat models and vulnerabilities.", EpistemicStance.SKEPTICAL, ["security"])
        c2 = self._make_candidate("Architecture Lead", "Focuses on technical performance and scalability.", EpistemicStance.ANALYTICAL, ["scaling"])

        matrix, method = scorer.compute_similarity_matrix([c1, c2])
        # Gracefully fell back to lexical Jaccard
        assert method == "lexical_jaccard"
        assert len(matrix) == 2

    def test_lexical_fallback_when_embedding_provider_none(self):
        scorer = DiversityScorer(embedding_provider=None)

        c1 = self._make_candidate("Role A", "Common terminology and overlapping phrases.", EpistemicStance.ANALYTICAL, ["terms"])
        c2 = self._make_candidate("Role B", "Common terminology and overlapping phrases.", EpistemicStance.SKEPTICAL, ["terms"])

        matrix, method = scorer.compute_similarity_matrix([c1, c2])
        assert method == "lexical_jaccard"
        assert matrix[0][1] > 0.5  # High lexical overlap

    def test_duplicate_elimination_via_redundancy_threshold(self):
        scorer = DiversityScorer(redundancy_threshold=0.80)

        c1 = self._make_candidate("Role Alpha", "Exact duplicate text for testing redundancy elimination.", EpistemicStance.ANALYTICAL, ["test"], conf=0.9)
        c2 = self._make_candidate("Role Alpha Dup", "Exact duplicate text for testing redundancy elimination.", EpistemicStance.ANALYTICAL, ["test"], conf=0.85)
        c3 = self._make_candidate("Role Beta", "Completely different text focusing on economics and markets.", EpistemicStance.STRATEGIC, ["economy"], conf=0.8)

        selected, meta = scorer.select_perspectives([c1, c2, c3], target_count=3)
        assert len(selected) == 2
        selected_names = [s.role_name for s in selected]
        assert "Role Alpha" in selected_names
        assert "Role Beta" in selected_names
        assert "Role Alpha Dup" not in selected_names  # Eliminated as redundant
        assert meta["redundant_eliminated"] >= 1

    def test_deterministic_selection_consistency(self):
        scorer = DiversityScorer()
        cands = [
            self._make_candidate(f"Role {i}", f"Description {i} with distinct keywords.", EpistemicStance.ANALYTICAL, [f"kw{i}"], conf=0.5 + i * 0.05)
            for i in range(5)
        ]

        first_run, _ = scorer.select_perspectives(cands, target_count=3)
        for _ in range(5):
            repeated_run, _ = scorer.select_perspectives(cands, target_count=3)
            assert [c.role_name for c in first_run] == [c.role_name for c in repeated_run]

    def test_deterministic_tie_breaking(self):
        # Two candidates with identical confidence and similarity: stance diversity breaks tie
        scorer = DiversityScorer()
        c1 = self._make_candidate("Role Analytical", "Analytical overview of technical mechanisms.", EpistemicStance.ANALYTICAL, ["tech"], conf=0.9)
        c2 = self._make_candidate("Role Analytical 2", "Another analytical view of technical mechanisms.", EpistemicStance.ANALYTICAL, ["tech"], conf=0.8)
        c3 = self._make_candidate("Role Skeptical", "Skeptical review of failure risks.", EpistemicStance.SKEPTICAL, ["risk"], conf=0.8)

        selected, _ = scorer.select_perspectives([c1, c2, c3], target_count=2)
        assert len(selected) == 2
        assert selected[0].role_name == "Role Analytical"
        # Second selection chooses skeptical over analytical 2 due to stance diversity tiering
        assert selected[1].role_name == "Role Skeptical"

    def test_unseen_stance_preferred_over_higher_mmr_seen_stance(self):
        """Verify that an unseen epistemic stance is strictly prioritized over a seen stance even if MMR is lower."""
        scorer = DiversityScorer(lambda_param=0.65, redundancy_threshold=0.85)

        # Candidate 1: Selected first (analytical)
        c1 = self._make_candidate("Analytical Primary", "Primary technical architecture deconstruction.", EpistemicStance.ANALYTICAL, ["arch"], conf=0.95)
        # Candidate 2: Already seen stance (analytical), high confidence (0.90), low similarity to c1 (high MMR score)
        c2 = self._make_candidate("Analytical Secondary", "Orthogonal performance benchmarking metrics.", EpistemicStance.ANALYTICAL, ["perf"], conf=0.90)
        # Candidate 3: Unseen stance (skeptical), lower confidence (0.45), higher similarity to c1 (lower MMR score)
        c3 = self._make_candidate("Skeptical Critic", "Adversarial failure and risk analysis.", EpistemicStance.SKEPTICAL, ["risk"], conf=0.45)

        selected, _ = scorer.select_perspectives([c1, c2, c3], target_count=2)
        assert len(selected) == 2
        assert selected[0].role_name == "Analytical Primary"
        # c3 (unseen stance) must be selected over c2 despite c2 having a significantly higher MMR score
        assert selected[1].role_name == "Skeptical Critic"
        assert selected[1].epistemic_stance == EpistemicStance.SKEPTICAL

    def test_same_stance_tier_ranked_strictly_by_mmr_score(self):
        """Verify that candidates within the same stance-priority tier are ranked strictly by MMR score."""
        scorer = DiversityScorer(lambda_param=0.65, redundancy_threshold=0.85)

        # Candidate 1 selected first
        c1 = self._make_candidate("Primary Lead", "Core system mechanics overview.", EpistemicStance.ANALYTICAL, ["core"], conf=0.95)
        # Both c2 and c3 have UNSEEN stances (c2 is skeptical, c3 is strategic)
        # Both have stance_bonus = 1. c2 has higher MMR due to higher confidence and lower similarity.
        c2 = self._make_candidate("Skeptical High MMR", "Adversarial vulnerabilities and failure modes.", EpistemicStance.SKEPTICAL, ["threat"], conf=0.90)
        c3 = self._make_candidate("Strategic Low MMR", "Ecosystem adoption roadmap.", EpistemicStance.STRATEGIC, ["market"], conf=0.50)

        selected, _ = scorer.select_perspectives([c1, c2, c3], target_count=2)
        assert len(selected) == 2
        assert selected[0].role_name == "Primary Lead"
        assert selected[1].role_name == "Skeptical High MMR"  # Higher MMR wins within same unseen tier

    def test_tie_breaking_confidence_and_alphabetical_within_same_tier(self):
        """Verify tie-breaking on identical MMR within the same stance tier: confidence then alphabetical."""
        scorer = DiversityScorer(lambda_param=0.5, redundancy_threshold=0.85)

        c1 = self._make_candidate("Role 1", "Foundational context.", EpistemicStance.PRACTITIONER, ["base"], conf=0.95)

        # Both c2 and c3 have unseen stance ANALYTICAL with exact same lexical similarity and confidence
        c2 = self._make_candidate("Beta Analytical", "Identical analytical text structure for testing.", EpistemicStance.ANALYTICAL, ["tech"], conf=0.80)
        c3 = self._make_candidate("Alpha Analytical", "Identical analytical text structure for testing.", EpistemicStance.ANALYTICAL, ["tech"], conf=0.80)

        selected, _ = scorer.select_perspectives([c1, c2, c3], target_count=2)
        assert len(selected) == 2
        assert selected[0].role_name == "Role 1"
        # Alpha Analytical wins tie-break alphabetically over Beta Analytical
        assert selected[1].role_name == "Alpha Analytical"

    def test_candidate_shortage_handling(self):
        scorer = DiversityScorer()
        cands = [self._make_candidate("Role Only", "Sole candidate description.", EpistemicStance.ANALYTICAL, ["one"])]
        selected, meta = scorer.select_perspectives(cands, target_count=4)

        assert len(selected) == 1
        assert meta["shortage"] is True
        assert meta["selected_count"] == 1

    def test_zero_candidates_handling(self):
        scorer = DiversityScorer()
        selected, meta = scorer.select_perspectives([], target_count=3)
        assert selected == []
        assert meta["total_candidates"] == 0
        assert meta["selected_count"] == 0
        assert meta["shortage"] is False


# =============================================================================
# 6. ENGINE ORCHESTRATION TESTS
# =============================================================================


class TestNativePerspectiveDiscoveryEngine:
    """Tests for sync and async engine discovery, cancellation, and timeout."""

    @pytest.fixture
    def engine(self) -> NativePerspectiveDiscoveryEngine:
        return NativePerspectiveDiscoveryEngine()

    def test_discover_sync_end_to_end(self, engine: NativePerspectiveDiscoveryEngine):
        result = engine.discover_sync("Federated Machine Learning in Healthcare", max_perspectives=3)
        assert isinstance(result, PerspectiveSet)
        assert result.topic == "Federated Machine Learning in Healthcare"
        assert len(result.perspectives) == 3
        assert result.domain_profile.domain in [ResearchDomain.TECHNOLOGY, ResearchDomain.SCIENCE_AND_MEDICINE]
        assert result.total_candidates_considered >= 3
        assert result.selection_strategy == "mmr"
        assert result.diversity_score is not None

    @pytest.mark.asyncio
    async def test_discover_async_end_to_end(self, engine: NativePerspectiveDiscoveryEngine):
        result = await engine.discover_async("Cybersecurity Risk Modeling in Financial Networks", max_perspectives=3)
        assert isinstance(result, PerspectiveSet)
        assert len(result.perspectives) == 3
        assert result.domain_profile.domain in [ResearchDomain.TECHNOLOGY, ResearchDomain.FINANCE_AND_ECONOMICS]

    def test_empty_topic_rejected(self, engine: NativePerspectiveDiscoveryEngine):
        with pytest.raises(PerspectiveDiscoveryValidationError):
            engine.discover_sync("   ", max_perspectives=3)

    def test_invalid_max_perspectives_rejected(self, engine: NativePerspectiveDiscoveryEngine):
        with pytest.raises(PerspectiveDiscoveryValidationError):
            engine.discover_sync("Topic", max_perspectives=0)

    def test_cancellation_token_sync(self, engine: NativePerspectiveDiscoveryEngine):
        cancellation_flag = True
        with pytest.raises(PerspectiveDiscoveryCancelledError) as exc_info:
            engine.discover_sync("Topic", max_perspectives=3, cancellation_token=lambda: cancellation_flag)
        assert "cancelled" in str(exc_info.value).lower()

    @pytest.mark.asyncio
    async def test_cancellation_token_async(self, engine: NativePerspectiveDiscoveryEngine):
        with pytest.raises(PerspectiveDiscoveryCancelledError):
            await engine.discover_async("Topic", max_perspectives=3, cancellation_token=lambda: True)

    def test_timeout_sync(self):
        mock_synthesizer = MagicMock()
        def slow_generate(*args, **kwargs):
            time.sleep(0.05)
            return []
        mock_synthesizer.generate_candidates.side_effect = slow_generate

        engine = NativePerspectiveDiscoveryEngine(synthesizer=mock_synthesizer, default_timeout=0.01)
        with pytest.raises(PerspectiveDiscoveryTimeoutError):
            engine.discover_sync("Topic", max_perspectives=3, timeout=0.01)

    @pytest.mark.asyncio
    async def test_timeout_async(self):
        async def slow_async_generate(*args, **kwargs):
            await asyncio.sleep(0.05)
            return []

        mock_synthesizer = MagicMock()
        mock_synthesizer.generate_candidates_async.side_effect = slow_async_generate

        engine = NativePerspectiveDiscoveryEngine(synthesizer=mock_synthesizer, default_timeout=0.01)
        with pytest.raises(PerspectiveDiscoveryTimeoutError):
            await engine.discover_async("Topic", max_perspectives=3, timeout=0.01)


# =============================================================================
# 7. COMPATIBILITY FACADE TESTS
# =============================================================================


class TestAxiomPersonaGeneratorFacade:
    """Tests for Stanford STORM compatibility facade and legacy persona formatting."""

    def test_legacy_output_formatting(self):
        facade = AxiomPersonaGeneratorFacade()
        personas = facade.generate_persona("Quantum Computing Applications", max_num_persona=3)

        assert isinstance(personas, list)
        assert len(personas) == 4  # 1 default + 3 generated

        # Assert Stanford default persona is prepended
        assert personas[0].startswith("Basic fact writer: Basic fact writer focusing")

        # Assert remaining personas match "Role: Description" formatting
        for p in personas[1:]:
            assert ": " in p
            parts = p.split(": ", 1)
            assert len(parts[0]) >= 2
            assert len(parts[1]) >= 10

    def test_internal_structured_provenance_retained(self):
        facade = AxiomPersonaGeneratorFacade()
        facade.generate_persona("Biotechnology Innovations", max_num_persona=2)

        last_set = facade.get_last_perspective_set()
        assert last_set is not None
        assert isinstance(last_set, PerspectiveSet)
        assert last_set.topic == "Biotechnology Innovations"
        assert len(last_set.perspectives) == 2
        assert last_set.perspectives[0].provenance is not None

    def test_module_level_generate_persona(self):
        personas = generate_persona("Renewable Energy Storage", max_num_persona=2)
        assert isinstance(personas, list)
        assert len(personas) == 3
        assert personas[0].startswith("Basic fact writer:")

    def test_max_num_persona_zero_returns_only_basic_fact_writer(self):
        """Stanford compatibility: max_num_persona=0 returns only the Basic Fact Writer."""
        facade = AxiomPersonaGeneratorFacade()
        personas = facade.generate_persona("Quantum Computing Applications", max_num_persona=0)

        assert isinstance(personas, list)
        assert len(personas) == 1
        assert personas[0] == (
            "Basic fact writer: Basic fact writer focusing on broadly covering the basic facts about the topic."
        )

    def test_max_num_persona_zero_does_not_invoke_engine(self):
        """Verify that zero additional perspectives does not execute discovery engine."""
        facade = AxiomPersonaGeneratorFacade()
        facade.engine = MagicMock()

        personas = facade.generate_persona("Distributed Systems", max_num_persona=0)
        assert len(personas) == 1
        facade.engine.discover_sync.assert_not_called()
        assert facade.get_last_perspective_set() is None

    def test_max_num_persona_one_preserves_single_perspective_and_default(self):
        """max_num_persona=1 returns exactly default persona plus 1 generated persona."""
        facade = AxiomPersonaGeneratorFacade()
        personas = facade.generate_persona("Machine Learning Infrastructure", max_num_persona=1)

        assert len(personas) == 2
        assert personas[0].startswith("Basic fact writer:")
        assert ": " in personas[1]
        last_set = facade.get_last_perspective_set()
        assert last_set is not None
        assert len(last_set.perspectives) == 1

    def test_negative_persona_count_raises_validation_error(self):
        """Negative persona counts must fail validation explicitly rather than silently defaulting to zero."""
        facade = AxiomPersonaGeneratorFacade()
        with pytest.raises(PerspectiveDiscoveryValidationError) as exc_info:
            facade.generate_persona("Topic", max_num_persona=-1)
        assert "max_num_persona must be non-negative" in str(exc_info.value)

    def test_empty_or_whitespace_topic_rejected_even_with_zero_personas(self):
        """Empty or whitespace topics must fail validation even when max_num_persona=0."""
        facade = AxiomPersonaGeneratorFacade()
        with pytest.raises(PerspectiveDiscoveryValidationError) as exc_1:
            facade.generate_persona("   ", max_num_persona=0)
        assert "Topic cannot be empty" in str(exc_1.value)

        with pytest.raises(PerspectiveDiscoveryValidationError) as exc_2:
            facade.generate_persona("", max_num_persona=0)
        assert "Topic cannot be empty" in str(exc_2.value)

    def test_last_perspective_set_not_falsely_populated_when_discovery_skipped(self):
        """Verify last_perspective_set is None when max_num_persona=0 skips discovery."""
        facade = AxiomPersonaGeneratorFacade()
        assert facade.get_last_perspective_set() is None

        facade.generate_persona("Cognitive Neuroscience", max_num_persona=0)
        assert facade.get_last_perspective_set() is None

    def test_facade_without_prepended_basic_fact_writer_when_zero_personas(self):
        """When prepend_basic_fact_writer=False and max_num_persona=0, return empty list."""
        facade = AxiomPersonaGeneratorFacade(prepend_basic_fact_writer=False)
        personas = facade.generate_persona("Bioinformatics", max_num_persona=0)
        assert personas == []


# =============================================================================
# 8 & 9. LEGACY ADAPTER INTEGRATION (RETIRED IN PHASE E8-I)
# =============================================================================
# Upstream StormEngineAdapter integration and worker canary tests were retired in
# Phase E8-I. AXIOM Native perspective discovery is executed directly by the
# NativeResearchOrchestrator without legacy adapters.


# =============================================================================
# 10. DOMAIN INTELLIGENCE & QUALITY ENHANCEMENT TESTS (PHASE 2H)
# =============================================================================


class TestDomainIntelligenceAndQualityEnhancement:
    """Tests for Phase 2H domain intelligence, topic relevance, and perspective quality."""

    HEALTHCARE_AI_TOPIC = (
        "How will artificial intelligence transform healthcare over the next decade? "
        "Evaluate clinical applications, patient outcomes, economic implications, "
        "regulatory challenges, ethical concerns, and risks."
    )

    @pytest.fixture
    def analyzer(self) -> DomainAnalyzer:
        return DomainAnalyzer()

    @pytest.fixture
    def engine(self) -> NativePerspectiveDiscoveryEngine:
        return NativePerspectiveDiscoveryEngine()

    def test_healthcare_ai_topic_classified_as_healthcare_not_technology(self, analyzer: DomainAnalyzer):
        """1. Healthcare AI topic is classified as Healthcare & Medicine, not Technology."""
        profile = analyzer.analyze(self.HEALTHCARE_AI_TOPIC)
        assert profile.domain in (ResearchDomain.HEALTHCARE_AND_MEDICINE, ResearchDomain.SCIENCE_AND_MEDICINE)
        assert profile.domain != ResearchDomain.TECHNOLOGY
        assert profile.confidence >= 0.70
        assert "Clinical Efficacy, Safety Profile & Adverse Reactions" in profile.research_dimensions

    def test_healthcare_topic_dimensions_extracted(self, analyzer: DomainAnalyzer):
        """2. Explicit topic dimensions are extracted into domain profile."""
        profile = analyzer.analyze(self.HEALTHCARE_AI_TOPIC)
        assert len(profile.detected_dimensions) >= 5
        dims_str = " ".join(profile.detected_dimensions).lower()
        assert "clinical application" in dims_str
        assert "patient outcome" in dims_str
        assert "economic implication" in dims_str
        assert "regulatory challenge" in dims_str
        assert "ethical concern" in dims_str
        assert "risk" in dims_str

    def test_synthetic_perspectives_for_healthcare_are_medically_grounded(self, engine: NativePerspectiveDiscoveryEngine):
        """3. Fallback perspectives for healthcare AI topic are clinically and medically grounded."""
        with patch("app.services.providers.openai_provider.OpenAIProvider.is_configured", False):
            result = engine.discover_sync(self.HEALTHCARE_AI_TOPIC, max_perspectives=4)

        assert len(result.perspectives) == 4
        # Verify perspectives reflect clinical and medical domains rather than generic IT
        roles = [p.role_name for p in result.perspectives]
        descriptions = " ".join([p.role_description for p in result.perspectives]).lower()
        all_questions = " ".join([" ".join(p.core_investigative_questions) for p in result.perspectives]).lower()

        # Check for medical and clinical domain terminology
        assert any("clinical" in r.lower() or "medical" in r.lower() or "health" in r.lower() for r in roles)
        assert "patient" in descriptions or "clinical" in descriptions or "health" in descriptions
        assert "patient" in all_questions or "clinical" in all_questions or "treatment" in all_questions

        # Verify not generic IT architecture
        assert not all("software" in r.lower() or "microservice" in r.lower() or "devops" in r.lower() for r in roles)

    def test_classification_across_all_nine_domains(self, analyzer: DomainAnalyzer):
        """4. Verify accurate domain classification across all 9 research domains."""
        domain_fixtures = [
            (
                "Clinical trials for oncology immunotherapy and cardiovascular medical treatments",
                ResearchDomain.HEALTHCARE_AND_MEDICINE,
            ),
            (
                "Macroeconomic implications of interest rate fluctuations on capital markets and banking liquidity",
                ResearchDomain.FINANCE_AND_ECONOMICS,
            ),
            (
                "Pedagogical efficacy of adaptive learning systems in K-12 classroom education and curriculum design",
                ResearchDomain.EDUCATION_AND_LEARNING,
            ),
            (
                "High-throughput distributed consensus protocols in cloud microservice architecture and compiler optimization",
                ResearchDomain.TECHNOLOGY,
            ),
            (
                "Experimental particle physics and dark matter detection via cryogenic calorimeters and quantum optics",
                ResearchDomain.SCIENCE_AND_RESEARCH,
            ),
            (
                "Corporate supply chain resilience, inventory turnover, and strategic competitive advantage in manufacturing",
                ResearchDomain.BUSINESS_AND_MANAGEMENT,
            ),
            (
                "Statutory administrative law, antitrust regulation, and constitutional privacy frameworks in federal courts",
                ResearchDomain.POLICY_AND_GOVERNANCE,
            ),
            (
                "Biodiversity loss, ecological restoration, carbon sequestration, and climate change resilience in coastal wetlands",
                ResearchDomain.ENVIRONMENT_AND_SUSTAINABILITY,
            ),
            (
                "Cultural identity, historical sociology, and philosophical ethics in modern urban communities",
                ResearchDomain.SOCIETY_AND_HUMANITIES,
            ),
            (
                "Abstract exploratory observation across diverse phenomena without domain cues",
                ResearchDomain.GENERAL_RESEARCH,
            ),
        ]

        for query, expected_domain in domain_fixtures:
            profile = analyzer.analyze(query)
            assert profile.domain == expected_domain, f"Query '{query}' classified as {profile.domain}, expected {expected_domain}"
            assert profile.confidence >= 0.50

    def test_horizontal_enabler_modulation(self, analyzer: DomainAnalyzer):
        """5. Technology enablers (AI/ML/software) do not override vertical domains."""
        # AI in finance -> Finance
        fin_profile = analyzer.analyze("Artificial intelligence and machine learning in algorithmic financial trading and portfolio risk management")
        assert fin_profile.domain == ResearchDomain.FINANCE_AND_ECONOMICS

        # AI in education -> Education
        edu_profile = analyzer.analyze("Machine learning applications in student learning assessment, personalized tutoring, and classroom pedagogy")
        assert edu_profile.domain == ResearchDomain.EDUCATION_AND_LEARNING

        # AI in law/policy -> Policy
        law_profile = analyzer.analyze("Artificial intelligence regulation, statutory governance, and legal accountability in public policy")
        assert law_profile.domain in (ResearchDomain.POLICY_AND_GOVERNANCE, ResearchDomain.LAW_AND_PUBLIC_POLICY)

        # AI in environment -> Environment
        env_profile = analyzer.analyze("Artificial intelligence models for climate change forecasting, ecological monitoring, and carbon emissions")
        assert env_profile.domain == ResearchDomain.ENVIRONMENT_AND_SUSTAINABILITY

        # AI as core tech -> Technology
        tech_profile = analyzer.analyze("Deep learning neural network architecture, transformer attention mechanisms, and model training runtime optimizations")
        assert tech_profile.domain == ResearchDomain.TECHNOLOGY

    def test_epistemic_stance_diversity_across_domains(self, analyzer: DomainAnalyzer):
        """6. Synthesizer generates candidates covering distinct epistemic stances."""
        synthesizer = PerspectiveSynthesizer(adapter=None)

        for domain in [
            ResearchDomain.HEALTHCARE_AND_MEDICINE,
            ResearchDomain.FINANCE_AND_ECONOMICS,
            ResearchDomain.EDUCATION_AND_LEARNING,
            ResearchDomain.TECHNOLOGY,
            ResearchDomain.SCIENCE_AND_RESEARCH,
            ResearchDomain.BUSINESS_AND_MANAGEMENT,
            ResearchDomain.POLICY_AND_GOVERNANCE,
            ResearchDomain.ENVIRONMENT_AND_SUSTAINABILITY,
            ResearchDomain.SOCIETY_AND_HUMANITIES,
            ResearchDomain.GENERAL_RESEARCH,
        ]:
            profile = DomainProfile(
                domain=domain,
                confidence=0.85,
                research_dimensions=["Dimension 1", "Dimension 2"],
            )
            candidates = synthesizer.generate_deterministic_fallback_candidates(
                topic="Test Subject",
                domain_profile=profile,
                target_count=6,
            )
            assert len(candidates) == 6
            stances = {c.epistemic_stance for c in candidates}
            assert len(stances) == 6
            assert EpistemicStance.ANALYTICAL in stances
            assert EpistemicStance.SKEPTICAL in stances
            assert EpistemicStance.STRATEGIC in stances
            assert EpistemicStance.PRACTITIONER in stances
            assert EpistemicStance.EMPIRICAL in stances
            assert EpistemicStance.THEORETICAL in stances

    def test_detected_dimensions_bound_to_perspectives(self, analyzer: DomainAnalyzer):
        """7. Synthesizer integrates detected topic dimensions into fallback perspectives."""
        synthesizer = PerspectiveSynthesizer(adapter=None)
        profile = analyzer.analyze(self.HEALTHCARE_AI_TOPIC)

        candidates = synthesizer.generate_deterministic_fallback_candidates(
            topic=self.HEALTHCARE_AI_TOPIC,
            domain_profile=profile,
            target_count=6,
        )

        all_text = " ".join(
            [c.role_name + " " + c.role_description + " " + " ".join(c.core_investigative_questions) for c in candidates]
        ).lower()

        # Verify extracted dimensions appear in synthesized candidates
        assert "clinical application" in all_text
        assert "patient outcome" in all_text or "outcome" in all_text
        assert "economic" in all_text
        assert "ethical" in all_text or "safety" in all_text
        assert "risk" in all_text

    def test_provenance_integrity_and_hypothesis_status(self, engine: NativePerspectiveDiscoveryEngine):
        """8. Fallback candidates have explicit synthetic provenance and are marked as hypotheses."""
        with patch("app.services.providers.openai_provider.OpenAIProvider.is_configured", False):
            result = engine.discover_sync(self.HEALTHCARE_AI_TOPIC, max_perspectives=3)

        assert len(result.perspectives) == 3
        for p in result.perspectives:
            assert p.provenance.is_synthetic is True
            assert p.provenance.evidence_type == EvidenceType.SYNTHETIC_FALLBACK
            assert p.provenance.generator_id == "axiom_native_synthesizer_fallback"
            assert p.is_hypothesis is True
            assert 0.0 <= p.confidence_score <= 1.0
            assert "heuristic" in p.provenance.notes.lower()

    def test_backward_compatibility_aliases_and_string_enum(self):
        """9. ResearchDomain enum supports backward-compatible aliases and string conversion."""
        assert ResearchDomain("healthcare_and_medicine") == ResearchDomain.HEALTHCARE_AND_MEDICINE
        assert ResearchDomain("science_and_medicine") == ResearchDomain.HEALTHCARE_AND_MEDICINE
        assert ResearchDomain("finance_and_economics") == ResearchDomain.FINANCE_AND_ECONOMICS
        assert ResearchDomain("education_and_learning") == ResearchDomain.EDUCATION_AND_LEARNING
        assert ResearchDomain("technology") == ResearchDomain.TECHNOLOGY
        assert ResearchDomain("technology_and_software") == ResearchDomain.TECHNOLOGY
        assert ResearchDomain("science_and_research") == ResearchDomain.SCIENCE_AND_RESEARCH
        assert ResearchDomain("business_and_management") == ResearchDomain.BUSINESS_AND_MANAGEMENT
        assert ResearchDomain("policy_and_governance") == ResearchDomain.POLICY_AND_GOVERNANCE
        assert ResearchDomain("law_and_public_policy") == ResearchDomain.POLICY_AND_GOVERNANCE
        assert ResearchDomain("environment_and_sustainability") == ResearchDomain.ENVIRONMENT_AND_SUSTAINABILITY
        assert ResearchDomain("society_and_humanities") == ResearchDomain.SOCIETY_AND_HUMANITIES
        assert ResearchDomain("general_research") == ResearchDomain.GENERAL_RESEARCH
        assert ResearchDomain("general_and_interdisciplinary") == ResearchDomain.GENERAL_RESEARCH

    def test_end_to_end_facade_and_basic_fact_writer_compatibility(self):
        """10. Facade returns Basic fact writer at index 0 and respects max_num_persona=0."""
        with patch("app.services.providers.openai_provider.OpenAIProvider.is_configured", False):
            facade = AxiomPersonaGeneratorFacade()

            # Normal run with max_num_persona=3
            personas = facade.generate_persona(self.HEALTHCARE_AI_TOPIC, max_num_persona=3)
            assert len(personas) == 4
            assert personas[0].startswith("Basic fact writer: Basic fact writer focusing on broadly covering the basic facts")
            # Generated personas are healthcare-focused
            assert any("clinical" in p.lower() or "health" in p.lower() or "medical" in p.lower() for p in personas[1:])

            # Edge case max_num_persona=0
            zero_personas = facade.generate_persona(self.HEALTHCARE_AI_TOPIC, max_num_persona=0)
            assert len(zero_personas) == 1
            assert zero_personas[0].startswith("Basic fact writer:")


class TestClassifierAndVocabularyOptimization:
    """Tests for Phase 2J classifier enhancements, vocabulary expansion, and held-out generalization."""

    @pytest.fixture
    def analyzer(self) -> DomainAnalyzer:
        return DomainAnalyzer()

    @pytest.fixture
    def engine(self) -> NativePerspectiveDiscoveryEngine:
        return NativePerspectiveDiscoveryEngine()

    def test_inflection_normalization(self, analyzer: DomainAnalyzer):
        """1. Singular/plural and verb/noun inflections are correctly recognized across domains."""
        # Plurals: governments -> policy, businesses -> business, communities -> society, laws -> policy
        p_gov = analyzer.analyze("How should governments oversee automated systems?")
        assert p_gov.domain == ResearchDomain.POLICY_AND_GOVERNANCE

        p_biz = analyzer.analyze("How should businesses optimize internal operations?")
        assert p_biz.domain == ResearchDomain.BUSINESS_AND_MANAGEMENT

        p_soc = analyzer.analyze("How do local communities preserve cultural identity?")
        assert p_soc.domain == ResearchDomain.SOCIETY_AND_HUMANITIES

        p_law = analyzer.analyze("How do privacy laws safeguard citizen rights?")
        assert p_law.domain == ResearchDomain.POLICY_AND_GOVERNANCE

        # Verb inflections: regulate -> policy, govern -> policy, diagnose -> healthcare
        p_reg = analyzer.analyze("How should public agencies regulate algorithmic models?")
        assert p_reg.domain == ResearchDomain.POLICY_AND_GOVERNANCE

        p_diag = analyzer.analyze("Can machine learning diagnose rare diseases accurately?")
        assert p_diag.domain == ResearchDomain.HEALTHCARE_AND_MEDICINE

    def test_punctuation_insensitive_phrases(self, analyzer: DomainAnalyzer):
        """2. Hyphenated and punctuated phrases match multi-word vocabulary seamlessly."""
        # supply-chain resilience vs supply chain
        p_sc = analyzer.analyze("How can organizations improve supply-chain resilience?")
        assert p_sc.domain == ResearchDomain.BUSINESS_AND_MANAGEMENT

        # decision-making vs decision making
        p_dm = analyzer.analyze("How does AI influence executive decision-making?")
        assert p_dm.domain == ResearchDomain.BUSINESS_AND_MANAGEMENT

        # high-impact AI systems
        p_hi = analyzer.analyze("How should governments regulate high-impact AI systems?")
        assert p_hi.domain == ResearchDomain.POLICY_AND_GOVERNANCE

    def test_business_and_management_vocabulary(self, analyzer: DomainAnalyzer):
        """3. Business & Management vocabulary accurately captures corporate operations and strategy."""
        topics = [
            "How does AI affect organizational decision-making?",
            "What are the operational challenges of enterprise AI adoption?",
            "How can AI improve supply-chain resilience?",
            "How should businesses measure the return on AI investment?",
            "How does AI change workforce planning and management?",
        ]
        for t in topics:
            profile = analyzer.analyze(t)
            assert profile.domain == ResearchDomain.BUSINESS_AND_MANAGEMENT, f"Failed for topic: {t}"

    def test_policy_and_governance_vocabulary(self, analyzer: DomainAnalyzer):
        """4. Law & Public Policy vocabulary accurately captures regulatory frameworks and governance."""
        topics = [
            "How should governments regulate high-impact AI systems?",
            "What legal challenges arise from AI-generated intellectual property?",
            "How can public institutions use AI responsibly?",
            "What accountability mechanisms should govern automated decisions?",
            "How should privacy laws address AI-based surveillance?",
        ]
        for t in topics:
            profile = analyzer.analyze(t)
            assert profile.domain == ResearchDomain.POLICY_AND_GOVERNANCE, f"Failed for topic: {t}"

    def test_vertical_domain_modulation(self, analyzer: DomainAnalyzer):
        """5. Contextual horizontal enabler modulation prioritizes vertical domains over generic technology."""
        # Climate forecasting via ML -> Environment, not Technology
        p_env = analyzer.analyze("Can machine learning improve climate forecasting?")
        assert p_env.domain == ResearchDomain.ENVIRONMENT_AND_SUSTAINABILITY

        # Renewable energy via AI -> Environment
        p_renew = analyzer.analyze("How can AI improve renewable energy management?")
        assert p_renew.domain == ResearchDomain.ENVIRONMENT_AND_SUSTAINABILITY

        # Pure technology infrastructure -> Technology preserved
        p_tech1 = analyzer.analyze("What architectural patterns prevent memory fragmentation in low-latency Linux kernel network drivers?")
        assert p_tech1.domain == ResearchDomain.TECHNOLOGY

        p_tech2 = analyzer.analyze("What are the scalability challenges of distributed cloud systems?")
        assert p_tech2.domain == ResearchDomain.TECHNOLOGY

    def test_mixed_domain_and_secondary_signal(self, analyzer: DomainAnalyzer):
        """6. Mixed-domain topics select appropriate primary domain and record secondary signals in notes."""
        profile = analyzer.analyze("What are the economic implications of AI adoption in public healthcare?")
        assert profile.domain == ResearchDomain.HEALTHCARE_AND_MEDICINE
        # Check secondary domain noted in heuristic_notes
        assert "Secondary domain signal" in profile.heuristic_notes or "finance_and_economics" in profile.heuristic_notes

    def test_dimension_extraction_hyphenation_and_deduplication(self, analyzer: DomainAnalyzer):
        """7. Topic dimensions are extracted with hyphen insensitivity and label deduplication."""
        # Hyphenated aspect
        dims = analyzer.extract_topic_dimensions("Evaluate patient-outcomes and economic-implications.")
        dims_str = " ".join(dims).lower()
        assert "patient outcomes" in dims_str
        assert "economic implications" in dims_str

        # Deduplication on repeated phrasing
        dims_rep = analyzer.extract_topic_dimensions("Evaluate patient outcomes and clinical safety and patient outcomes.")
        # Ensure no duplicate entries
        assert len(dims_rep) == len(set(dims_rep))

    def test_false_positive_prevention_general_research(self, analyzer: DomainAnalyzer):
        """8. Generic topics without domain terminology default safely to General Research."""
        profile = analyzer.analyze("What are the general principles of structured problem solving?")
        assert profile.domain == ResearchDomain.GENERAL_RESEARCH
        assert profile.confidence == 0.50

    def test_deterministic_reproducibility(self, analyzer: DomainAnalyzer):
        """9. Classifier outputs are 100% deterministic across repeated runs."""
        topic = "How should governments regulate high-impact AI systems?"
        base = analyzer.analyze(topic)
        for _ in range(5):
            repeated = analyzer.analyze(topic)
            assert repeated.domain == base.domain
            assert repeated.confidence == base.confidence
            assert repeated.detected_keywords == base.detected_keywords
            assert repeated.detected_dimensions == base.detected_dimensions
            assert repeated.heuristic_notes == base.heuristic_notes

    def test_held_out_generalization_dataset(self, analyzer: DomainAnalyzer):
        """10. Unseen held-out dataset across all 9 domains achieves >= 80% accuracy (target: 100%)."""
        held_out_topics = [
            # Healthcare
            ("How are robotic-assisted surgical procedures impacting post-operative infection rates and inpatient recovery times?", ResearchDomain.HEALTHCARE_AND_MEDICINE),
            ("What epidemiological surveillance protocols should hospitals deploy to mitigate antimicrobial-resistant pathogens?", ResearchDomain.HEALTHCARE_AND_MEDICINE),
            ("Can predictive pharmacogenomics optimize chemotherapy dosage and minimize adverse toxicities in oncology?", ResearchDomain.HEALTHCARE_AND_MEDICINE),
            # Finance
            ("How do central bank interest-rate hikes influence corporate bond yields and mortgage delinquency risks?", ResearchDomain.FINANCE_AND_ECONOMICS),
            ("What macroprudential measures can international banking regulators enforce to curb sovereign debt contagion?", ResearchDomain.FINANCE_AND_ECONOMICS),
            ("Can decentralized liquidity pools reduce foreign exchange settlement latency in cross-border payments?", ResearchDomain.FINANCE_AND_ECONOMICS),
            # Education
            ("How does formative gamified assessment influence cognitive retention among secondary-school learners?", ResearchDomain.EDUCATION_AND_LEARNING),
            ("What instructional methodologies best support neurodivergent pupils in inclusive elementary classrooms?", ResearchDomain.EDUCATION_AND_LEARNING),
            ("How are university tenure policies adapting to open-access scholarly publishing and digital pedagogy?", ResearchDomain.EDUCATION_AND_LEARNING),
            # Technology
            ("What architectural patterns prevent memory fragmentation in low-latency Linux kernel network drivers?", ResearchDomain.TECHNOLOGY),
            ("How can automated fuzzing identify zero-day buffer-overflow vulnerabilities in embedded C++ firmware?", ResearchDomain.TECHNOLOGY),
            ("What are the performance trade-offs between asynchronous event-loops and multithreaded worker pools?", ResearchDomain.TECHNOLOGY),
            # Science
            ("How do cryogenic electron microscopes resolve high-resolution macromolecular crystallography structures?", ResearchDomain.SCIENCE_AND_RESEARCH),
            ("What observational evidence confirms gravitational-wave signatures from binary neutron-star mergers?", ResearchDomain.SCIENCE_AND_RESEARCH),
            ("How should astrophysical research teams address blind data analysis to prevent confirmation bias?", ResearchDomain.SCIENCE_AND_RESEARCH),
            # Law
            ("How do judicial appellate courts interpret statutory immunity for algorithmic law-enforcement tools?", ResearchDomain.POLICY_AND_GOVERNANCE),
            ("What constitutional safeguards govern municipal zoning laws and eminent domain jurisprudence?", ResearchDomain.POLICY_AND_GOVERNANCE),
            ("How can international environmental treaties establish legally binding arbitration frameworks?", ResearchDomain.POLICY_AND_GOVERNANCE),
            # Environment
            ("How does ocean acidification threaten coral-reef calcification and marine trophic ecosystems?", ResearchDomain.ENVIRONMENT_AND_SUSTAINABILITY),
            ("Can agroforestry practices reverse topsoil erosion and enhance carbon sequestration in arid regions?", ResearchDomain.ENVIRONMENT_AND_SUSTAINABILITY),
            ("What lifecycle emissions emerge from decommissioning utility-scale lithium-ion battery storage facilities?", ResearchDomain.ENVIRONMENT_AND_SUSTAINABILITY),
            # Business
            ("How do multinational conglomerates manage cross-border supply-chain disruption and vendor insolvency?", ResearchDomain.BUSINESS_AND_MANAGEMENT),
            ("What change-management frameworks accelerate enterprise adoption of agile operating models?", ResearchDomain.BUSINESS_AND_MANAGEMENT),
            ("How can early-stage ventures optimize customer acquisition costs while maintaining positive unit economics?", ResearchDomain.BUSINESS_AND_MANAGEMENT),
            # Society
            ("How does digital disintermediation impact historical archival preservation and indigenous storytelling?", ResearchDomain.SOCIETY_AND_HUMANITIES),
            ("What sociological mechanisms explain ideological polarization in algorithmically curated social feeds?", ResearchDomain.SOCIETY_AND_HUMANITIES),
            ("How should philosophical ethics reconcile individual autonomy with collective public-health mandates?", ResearchDomain.SOCIETY_AND_HUMANITIES),
        ]
        correct = 0
        for topic, expected in held_out_topics:
            profile = analyzer.analyze(topic)
            if profile.domain == expected:
                correct += 1

        accuracy = (correct / len(held_out_topics)) * 100.0
        assert accuracy >= 80.0
        assert correct == len(held_out_topics)  # 100% achieved


