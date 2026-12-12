"""AXIOM Native Knowledge Synthesizer.

Transforms evaluated evidence, multi-perspective stances, and validated atomic claims
into structured, traceable research knowledge suitable for downstream report generation.
"""

import asyncio
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import inspect
import logging
import re
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple, Union
import uuid

from app.engine.native.evidence.models import (
    ContradictionGroup,
    EvaluatedEvidenceCollection,
    EvidencePassage,
    EvidenceSource,
)
from app.engine.native.perspective_discovery.models import (
    EpistemicStance,
    PerspectiveItem,
    PerspectiveSet,
)
from app.engine.native.planning.models import ResearchPlan
from app.engine.native.synthesis.analytical_reasoning import NativeAnalyticalReasoner
from app.engine.native.synthesis.claim_extractor import NativeClaimExtractor, balance_passages_by_stance
from app.engine.native.synthesis.claim_validator import NativeClaimValidator
from app.engine.native.synthesis.models import (
    AtomicClaim,
    ClaimEvidenceLink,
    ClaimRelationship,
    ClaimType,
    ClaimValidationResult,
    ClaimValidationStatus,
    KnowledgeSection,
    SynthesisCancelledError,
    SynthesisError,
    SynthesisExecutionError,
    SynthesisTimeoutError,
    SynthesisValidationError,
    SynthesizedKnowledge,
)
from app.engine.native.topic_utils import summarize_topic_label

logger = logging.getLogger("axiom.engine.native.synthesis.knowledge_synthesizer")


class NativeKnowledgeSynthesizer:
    """Orchestrates claim extraction, validation, and multi-perspective knowledge synthesis."""

    def __init__(
        self,
        claim_extractor: Optional[NativeClaimExtractor] = None,
        claim_validator: Optional[NativeClaimValidator] = None,
        provider: Optional[Any] = None,
        is_offline: bool = True,
        max_passages: int = 50,
        max_total_claims: int = 100,
    ) -> None:
        """Initialize the native knowledge synthesizer.

        Args:
            claim_extractor: Optional configured NativeClaimExtractor.
            claim_validator: Optional configured NativeClaimValidator.
            provider: Optional LLM provider instance for provider-assisted synthesis.
            is_offline: If True, operates strictly in deterministic offline mode.
            max_passages: Upper bound on passages to process.
            max_total_claims: Upper bound on total claims to extract and validate.
        """
        self.provider = provider
        self.is_offline = is_offline
        self.max_passages = max_passages
        self.max_total_claims = max_total_claims

        self.claim_extractor = claim_extractor or NativeClaimExtractor(
            provider=provider,
            is_offline=is_offline,
            max_passages=max_passages,
            max_total_claims=max_total_claims,
        )
        self.claim_validator = claim_validator or NativeClaimValidator(
            provider=provider,
            is_offline=is_offline,
        )

    def _check_cancellation(self, token: Optional[Callable[[], bool]]) -> None:
        if token is not None and token():
            raise SynthesisCancelledError("Synthesis operation aborted via cancellation token.")

    # -----------------------------------------------------------------------
    # Main Synthesis Methods
    # -----------------------------------------------------------------------

    def synthesize(
        self,
        evidence: EvaluatedEvidenceCollection,
        plan: Optional[ResearchPlan] = None,
        perspectives: Optional[Union[PerspectiveSet, Sequence[PerspectiveItem]]] = None,
        cancellation_token: Optional[Callable[[], bool]] = None,
        timeout: Optional[float] = None,
    ) -> SynthesizedKnowledge:
        """Execute complete synchronous knowledge synthesis.

        Args:
            evidence: EvaluatedEvidenceCollection containing retrieved passages and evaluations.
            plan: Optional parent ResearchPlan for goal/task context and unresolved question tracking.
            perspectives: Optional perspectives associated with the research.
            cancellation_token: Optional callable returning True to abort execution.
            timeout: Optional execution timeout in seconds.

        Returns:
            SynthesizedKnowledge instance with structured sections, validated claims, and traceable links.
        """
        start_time = time.monotonic()
        self._check_cancellation(cancellation_token)

        objective = evidence.objective or (plan.normalized_goal if plan else "General Research Investigation")
        plan_id = plan.plan_id if plan else evidence.plan_id

        # Edge case: empty evidence collection
        if not evidence.passages:
            logger.info("Synthesizing empty evidence collection.")
            return SynthesizedKnowledge(
                research_plan_id=plan_id,
                research_objective=objective,
                sections=[],
                claims=[],
                claim_validations={},
                evidence_links=[],
                contradictions=list(evidence.contradictions),
                unresolved_questions=self._extract_plan_questions(plan),
                overall_confidence=0.0,
                limitations=[
                    "Synthesis performed on empty evidence collection; no claims could be extracted or validated."
                ],
                warnings=["No evidence passages provided in collection."],
                synthesis_metadata={
                    "total_passages_received": 0,
                    "total_claims_extracted": 0,
                    "is_offline": self.is_offline,
                    "synthesis_mode": "empty_fallback",
                    "evidence_processing": self._empty_processing_state(),
                },
            )

        # 1. Stratified passage selection across stances within max_passages budget
        unprocessable_ids: List[str] = []
        processable_passages: List[EvidencePassage] = []
        passage_hashes: Dict[str, str] = {}
        for p in evidence.passages:
            passage_hashes[p.evidence_id] = self._passage_content_hash(p)
            if self._is_unprocessable_passage(p):
                unprocessable_ids.append(p.evidence_id)
            else:
                processable_passages.append(p)

        passages_to_process = balance_passages_by_stance(processable_passages, self.max_passages)
        selected_set = {p.evidence_id for p in passages_to_process}
        pending_ids = [p.evidence_id for p in processable_passages if p.evidence_id not in selected_set]
        warnings: List[str] = list(evidence.warnings)
        if len(processable_passages) > self.max_passages:
            warnings.append(
                f"Evidence passages bounded from {len(processable_passages)} to {self.max_passages} initial processing budget; "
                f"{len(pending_ids)} passage(s) tracked as pending."
            )

        self._check_cancellation(cancellation_token)
        if timeout is not None and (time.monotonic() - start_time) > timeout:
            raise SynthesisTimeoutError(f"Synthesis exceeded timeout of {timeout}s.")

        # 2. Extract atomic claims
        plan_objectives = [t.objective for t in plan.tasks] if plan and plan.tasks else None
        extract_kwargs: Dict[str, Any] = {
            "evidence": passages_to_process,
            "topic": objective,
            "cancellation_token": cancellation_token,
            "timeout": (timeout - (time.monotonic() - start_time)) if timeout else None,
        }
        if self._supports_kwarg(self.claim_extractor.extract_claims, "objectives"):
            extract_kwargs["objectives"] = plan_objectives
        if self._supports_kwarg(self.claim_extractor.extract_claims, "pending_evidence_ids"):
            extract_kwargs["pending_evidence_ids"] = set(pending_ids)
        extracted_claims = self.claim_extractor.extract_claims(**extract_kwargs)

        self._check_cancellation(cancellation_token)
        if timeout is not None and (time.monotonic() - start_time) > timeout:
            raise SynthesisTimeoutError(f"Synthesis exceeded timeout of {timeout}s.")

        # 3. Validate claims & build links
        validations, links = self.claim_validator.validate_claims(
            claims=extracted_claims,
            evidence_passages=passages_to_process,
            contradiction_groups=evidence.contradictions,
            evaluations=evidence.evaluations,
            duplicate_clusters=evidence.duplicate_clusters,
            cancellation_token=cancellation_token,
        )

        # 4. Update claims with validation results
        updated_claims: List[AtomicClaim] = []
        for c in extracted_claims:
            val_res = validations.get(c.claim_id)
            if val_res:
                updated_c = AtomicClaim(
                    claim_id=c.claim_id,
                    claim_text=c.claim_text,
                    claim_type=c.claim_type,
                    topic=c.topic,
                    perspective_stance=c.perspective_stance,
                    evidence_ids=c.evidence_ids,
                    supporting_evidence_ids=val_res.supporting_evidence_ids,
                    opposing_evidence_ids=val_res.opposing_evidence_ids,
                    confidence=val_res.confidence,
                    validation_status=val_res.validation_status,
                    uncertainty=val_res.uncertainty,
                    metadata=c.metadata,
                )
                updated_claims.append(updated_c)
            else:
                updated_claims.append(c)

        self._check_cancellation(cancellation_token)

        # 5. Build structured knowledge sections
        sections = self._build_knowledge_sections(
            objective=objective,
            claims=updated_claims,
            validations=validations,
            links=links,
            contradictions=evidence.contradictions,
            plan=plan,
        )

        # 6. Aggregate overall confidence and limitations
        overall_conf = self._compute_overall_confidence(
            updated_claims,
            validations,
            evidence.contradictions,
            evidence=evidence,
        )
        limitations = self._aggregate_limitations(updated_claims, validations, evidence)
        if pending_ids:
            limitations.append(
                f"{len(pending_ids)} acquired evidence passage(s) remained pending after bounded initial synthesis."
            )
        unresolved_questions = self._compile_unresolved_questions(updated_claims, plan)

        extraction_prov = getattr(self.claim_extractor, "last_execution_provenance", {}) or {}
        validation_prov = getattr(self.claim_validator, "last_execution_provenance", {}) or {}
        synthesis_mode = self._resolve_synthesis_mode(extraction_prov, validation_prov)
        evidence_processing = {
            "newly_acquired_ids": [],
            "pending_ids": pending_ids,
            "selected_ids": [p.evidence_id for p in passages_to_process],
            "processed_ids": [p.evidence_id for p in passages_to_process],
            "reprocess_ids": [],
            "unprocessable_ids": unprocessable_ids,
            "deferred_ids": [],
            "passage_hashes": passage_hashes,
            "incomplete_processing": bool(pending_ids),
            "provisional_updates_count": 0,
        }

        metadata = {
            "total_passages_received": len(evidence.passages),
            "passages_processed": len(passages_to_process),
            "passages_skipped": max(0, len(evidence.passages) - len(passages_to_process)),
            "total_claims_extracted": len(updated_claims),
            "supported_claims_count": sum(1 for c in updated_claims if c.validation_status == ClaimValidationStatus.SUPPORTED),
            "partially_supported_count": sum(1 for c in updated_claims if c.validation_status == ClaimValidationStatus.PARTIALLY_SUPPORTED),
            "contested_claims_count": sum(1 for c in updated_claims if c.validation_status == ClaimValidationStatus.CONTESTED),
            "unsupported_claims_count": sum(1 for c in updated_claims if c.validation_status == ClaimValidationStatus.UNSUPPORTED),
            "is_offline": self.is_offline,
            "synthesis_mode": synthesis_mode,
            "execution_duration_seconds": round(time.monotonic() - start_time, 3),
            "evidence_processing": evidence_processing,
            "context_assembly": getattr(self.claim_extractor, "last_context_metadata", {}) or {},
            "execution_provenance": {
                "synthesis_mode": synthesis_mode,
                "claim_extraction": extraction_prov,
                "claim_validation": validation_prov,
            },
        }

        initial_knowledge = SynthesizedKnowledge(
            research_plan_id=plan_id,
            research_objective=objective,
            sections=sections,
            claims=updated_claims,
            claim_validations=validations,
            evidence_links=links,
            contradictions=list(evidence.contradictions),
            unresolved_questions=unresolved_questions,
            overall_confidence=overall_conf,
            limitations=limitations,
            warnings=warnings,
            synthesis_metadata=metadata,
        )
        reasoner = NativeAnalyticalReasoner(provider=self.provider, is_offline=self.is_offline)
        return reasoner.analyze(
            knowledge=initial_knowledge,
            passages=evidence.passages,
            plan=plan,
            cancellation_token=cancellation_token,
        )

    @staticmethod
    def _supports_kwarg(fn: Any, kwarg_name: str) -> bool:
        try:
            sig = inspect.signature(fn)
            return kwarg_name in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
        except (TypeError, ValueError):
            return False

    @staticmethod
    def _passage_content_hash(passage: EvidencePassage) -> str:
        normalized = " ".join((passage.text or "").split()).encode("utf-8")
        return hashlib.sha256(normalized).hexdigest()[:16]

    @staticmethod
    def _is_unprocessable_passage(passage: EvidencePassage) -> bool:
        return not passage.text or len(passage.text.strip()) < 5

    @staticmethod
    def _empty_processing_state() -> Dict[str, Any]:
        return {
            "newly_acquired_ids": [],
            "pending_ids": [],
            "selected_ids": [],
            "processed_ids": [],
            "reprocess_ids": [],
            "unprocessable_ids": [],
            "deferred_ids": [],
            "passage_hashes": {},
            "incomplete_processing": False,
            "provisional_updates_count": 0,
        }

    @staticmethod
    def _resolve_synthesis_mode(extraction_prov: Dict[str, Any], validation_prov: Dict[str, Any]) -> str:
        modes = {str(extraction_prov.get("mode", "")), str(validation_prov.get("mode", ""))}
        if "provider_assisted" in modes and (
            "deterministic" in modes or "deterministic_fallback" in modes or "mixed" in modes
        ):
            return "mixed"
        if modes == {"provider_assisted"}:
            return "provider_assisted"
        if "mixed" in modes:
            return "mixed"
        if "deterministic_fallback" in modes:
            return "mixed" if "provider_assisted" in modes else "deterministic_fallback"
        return "deterministic"

    @staticmethod
    def _prioritize_pending_passages(
        candidates: Sequence[EvidencePassage],
        *,
        evidence: EvaluatedEvidenceCollection,
        unresolved_objective_ids: Optional[Set[str]] = None,
        unresolved_keywords: Optional[Set[str]] = None,
        limit: int,
    ) -> List[EvidencePassage]:
        if limit <= 0 or not candidates:
            return []
        contra_ids: Set[str] = set()
        for cg in evidence.contradictions or []:
            contra_ids.update(cg.passage_ids)
        obj_ids = unresolved_objective_ids or set()
        kw_set = unresolved_keywords or set()

        def score(p: EvidencePassage) -> Tuple[int, int, int, int, float]:
            p_objs = set((p.metadata or {}).get("objective_ids", []) or [])
            obj_match = 1 if (obj_ids and (p_objs & obj_ids)) else 0
            ev_obj = evidence.get_evaluation(p.evidence_id)
            is_contra = 1 if (
                p.evidence_id in contra_ids
                or getattr(ev_obj, "potential_conflict_candidate", False)
                or p.perspective_stance == EpistemicStance.SKEPTICAL
            ) else 0
            text_words = set(re.findall(r"\b[a-z0-9_-]{3,}\b", (p.text or "").lower()))
            kw_hits = len(text_words & kw_set) if kw_set else 0
            non_dup = 0 if getattr(ev_obj, "is_duplicate", False) else 1
            return (obj_match, is_contra, min(4, kw_hits), non_dup, float(p.retrieval_score or 0.0))

        ranked = sorted(candidates, key=score, reverse=True)
        return balance_passages_by_stance(ranked, limit)

    def update_incrementally(
        self,
        existing: SynthesizedKnowledge,
        new_passages: Sequence[EvidencePassage],
        evidence: EvaluatedEvidenceCollection,
        plan: Optional[ResearchPlan] = None,
        perspectives: Optional[Union[PerspectiveSet, Sequence[PerspectiveItem]]] = None,
        cancellation_token: Optional[Callable[[], bool]] = None,
        timeout: Optional[float] = None,
        *,
        max_batch_passages: Optional[int] = None,
        unresolved_objective_ids: Optional[Set[str]] = None,
        unresolved_keywords: Optional[Set[str]] = None,
        is_provisional: bool = False,
        defer_remaining: bool = False,
    ) -> SynthesizedKnowledge:
        """Register new/pending passages, process a bounded prioritized batch, and preserve unaffected knowledge."""
        started = time.monotonic()
        self._check_cancellation(cancellation_token)

        prior_proc = dict((existing.synthesis_metadata or {}).get("evidence_processing") or self._empty_processing_state())
        processed_ids = list(dict.fromkeys(prior_proc.get("processed_ids", [])))
        if not processed_ids:
            for c in existing.claims:
                for eid in c.evidence_ids:
                    if eid not in processed_ids:
                        processed_ids.append(eid)
        processed_set = set(processed_ids)
        pending_ids = [eid for eid in dict.fromkeys(prior_proc.get("pending_ids", [])) if eid not in processed_set]
        pending_set = set(pending_ids)
        reprocess_ids = [eid for eid in dict.fromkeys(prior_proc.get("reprocess_ids", []))]
        reprocess_set = set(reprocess_ids)
        unprocessable_ids = list(dict.fromkeys(prior_proc.get("unprocessable_ids", [])))
        unprocessable_set = set(unprocessable_ids)
        deferred_ids = list(dict.fromkeys(prior_proc.get("deferred_ids", [])))
        passage_hashes: Dict[str, str] = dict(prior_proc.get("passage_hashes", {}))
        newly_acquired_ids: List[str] = []

        candidate_by_id: Dict[str, EvidencePassage] = {}
        for p in list(evidence.passages) + list(new_passages):
            candidate_by_id[p.evidence_id] = p

        for eid, p in candidate_by_id.items():
            if self._is_unprocessable_passage(p):
                if eid not in unprocessable_set:
                    unprocessable_ids.append(eid)
                    unprocessable_set.add(eid)
                continue
            cur_hash = self._passage_content_hash(p)
            prev_hash = passage_hashes.get(eid)
            passage_hashes[eid] = cur_hash
            if eid in processed_set and prev_hash is not None and prev_hash != cur_hash:
                processed_set.discard(eid)
                processed_ids = [x for x in processed_ids if x != eid]
                if eid not in reprocess_set:
                    reprocess_ids.append(eid)
                    reprocess_set.add(eid)
            elif eid not in processed_set and eid not in pending_set and eid not in reprocess_set:
                pending_ids.append(eid)
                pending_set.add(eid)
                newly_acquired_ids.append(eid)

        # Build prioritized batch from explicitly supplied new_passages + any pending/reprocess items
        batch_limit = max_batch_passages if max_batch_passages is not None else self.max_passages
        candidate_pool: List[EvidencePassage] = []
        seen_pool_ids: Set[str] = set()
        for p in new_passages:
            eid = p.evidence_id
            if eid not in unprocessable_set and eid not in processed_set and eid not in seen_pool_ids:
                candidate_pool.append(p)
                seen_pool_ids.add(eid)
        for eid in [*reprocess_ids, *pending_ids]:
            if eid in candidate_by_id and eid not in unprocessable_set and eid not in processed_set and eid not in seen_pool_ids:
                candidate_pool.append(candidate_by_id[eid])
                seen_pool_ids.add(eid)

        if not candidate_pool:
            updated_meta = dict(existing.synthesis_metadata)
            updated_meta["evidence_processing"] = {
                "newly_acquired_ids": newly_acquired_ids,
                "pending_ids": pending_ids,
                "selected_ids": [],
                "processed_ids": processed_ids,
                "reprocess_ids": reprocess_ids,
                "unprocessable_ids": unprocessable_ids,
                "deferred_ids": deferred_ids,
                "passage_hashes": passage_hashes,
                "incomplete_processing": bool(pending_ids or reprocess_ids or deferred_ids),
                "provisional_updates_count": int(prior_proc.get("provisional_updates_count", 0)),
            }
            return existing.model_copy(update={"synthesis_metadata": updated_meta})

        bounded = self._prioritize_pending_passages(
            candidate_pool,
            evidence=evidence,
            unresolved_objective_ids=unresolved_objective_ids,
            unresolved_keywords=unresolved_keywords,
            limit=batch_limit,
        )
        selected_ids = [p.evidence_id for p in bounded]
        selected_set = set(selected_ids)
        topic = existing.research_objective
        plan_objectives = [t.objective for t in plan.tasks] if plan and plan.tasks else None
        extract_kwargs: Dict[str, Any] = {
            "evidence": bounded,
            "topic": topic,
            "cancellation_token": cancellation_token,
            "timeout": timeout,
        }
        if self._supports_kwarg(self.claim_extractor.extract_claims, "objectives"):
            extract_kwargs["objectives"] = plan_objectives
        if self._supports_kwarg(self.claim_extractor.extract_claims, "existing_claims"):
            extract_kwargs["existing_claims"] = existing.claims
        if self._supports_kwarg(self.claim_extractor.extract_claims, "pending_evidence_ids"):
            extract_kwargs["pending_evidence_ids"] = pending_set | reprocess_set

        new_claims = self.claim_extractor.extract_claims(**extract_kwargs)
        self._check_cancellation(cancellation_token)
        if timeout is not None and time.monotonic() - started > timeout:
            raise SynthesisTimeoutError(f"Incremental synthesis exceeded timeout of {timeout}s.")

        merged_claims = list(existing.claims)
        positions: Dict[str, int] = {}
        affected_claim_ids: Set[str] = set()

        def fingerprint(claim: AtomicClaim) -> str:
            return re.sub(r"[^\w\s]", "", claim.claim_text.casefold()).strip()

        for index, claim in enumerate(merged_claims):
            positions[fingerprint(claim)] = index
        remaining_claim_slots = max(0, self.max_total_claims - len(merged_claims))
        for claim in new_claims[:remaining_claim_slots]:
            key = fingerprint(claim)
            if not key:
                continue
            if key not in positions:
                positions[key] = len(merged_claims)
                merged_claims.append(claim)
                affected_claim_ids.add(claim.claim_id)
                continue
            index = positions[key]
            prior = merged_claims[index]
            metadata = dict(prior.metadata)
            metadata["observed_again_in_passages"] = list(dict.fromkeys([
                *metadata.get("observed_again_in_passages", []),
                *claim.evidence_ids,
            ]))
            merged_claims[index] = prior.model_copy(update={
                "evidence_ids": list(dict.fromkeys([*prior.evidence_ids, *claim.evidence_ids])),
                "metadata": metadata,
            })
            affected_claim_ids.add(prior.claim_id)

        # Determine which existing claims relate to the newly processed batch so
        # unaffected claims preserve their prior validation without needless re-calls.
        batch_tokens: Set[str] = set()
        for p in bounded:
            batch_tokens.update(re.findall(r"\b[a-z0-9_-]{4,}\b", (p.text or "").lower()))
        contra_passage_ids = {
            eid for cg in (evidence.contradictions or []) for eid in cg.passage_ids
        }
        for claim in merged_claims:
            if claim.claim_id in affected_claim_ids:
                continue
            if claim.claim_id not in existing.claim_validations:
                affected_claim_ids.add(claim.claim_id)
                continue
            c_eids = set(claim.evidence_ids) | set(claim.supporting_evidence_ids) | set(claim.opposing_evidence_ids)
            if c_eids & (selected_set | contra_passage_ids):
                affected_claim_ids.add(claim.claim_id)
                continue
            c_toks = set(re.findall(r"\b[a-z0-9_-]{4,}\b", (claim.claim_text or "").lower()))
            if len(c_toks & batch_tokens) >= 2:
                affected_claim_ids.add(claim.claim_id)

        claims_to_validate = [c for c in merged_claims if c.claim_id in affected_claim_ids]
        unaffected_ids = {c.claim_id for c in merged_claims if c.claim_id not in affected_claim_ids}

        new_validations, new_links = self.claim_validator.validate_claims(
            claims=claims_to_validate,
            evidence_passages=evidence.passages,
            contradiction_groups=evidence.contradictions,
            evaluations=evidence.evaluations,
            duplicate_clusters=evidence.duplicate_clusters,
            cancellation_token=cancellation_token,
        )

        validations: Dict[str, ClaimValidationResult] = {
            cid: val for cid, val in existing.claim_validations.items()
            if cid in unaffected_ids
        }
        validations.update(new_validations)

        known_ev_ids = {p.evidence_id for p in evidence.passages}
        links: List[ClaimEvidenceLink] = [
            lnk for lnk in existing.evidence_links
            if lnk.claim_id in unaffected_ids and lnk.evidence_id in known_ev_ids
        ]
        links.extend(new_links)

        updated_claims: List[AtomicClaim] = []
        for claim in merged_claims:
            result = validations.get(claim.claim_id)
            updated_claims.append(claim.model_copy(update={
                "supporting_evidence_ids": result.supporting_evidence_ids,
                "opposing_evidence_ids": result.opposing_evidence_ids,
                "confidence": result.confidence,
                "uncertainty": result.uncertainty,
                "validation_status": result.validation_status,
            }) if result else claim)

        self._check_cancellation(cancellation_token)
        sections = self._build_knowledge_sections(
            objective=topic,
            claims=updated_claims,
            validations=validations,
            links=links,
            contradictions=evidence.contradictions,
            plan=plan,
        )

        for eid in selected_ids:
            if eid not in processed_set:
                processed_ids.append(eid)
                processed_set.add(eid)
        remaining_pending = [eid for eid in pending_ids if eid not in selected_set]
        remaining_reprocess = [eid for eid in reprocess_ids if eid not in selected_set]
        if defer_remaining:
            for eid in [*remaining_reprocess, *remaining_pending]:
                if eid not in deferred_ids:
                    deferred_ids.append(eid)
        else:
            deferred_ids = [eid for eid in deferred_ids if eid not in selected_set]

        provisional_count = int(prior_proc.get("provisional_updates_count", 0)) + (1 if is_provisional else 0)
        incomplete = bool(remaining_pending or remaining_reprocess or deferred_ids)

        metadata = dict(existing.synthesis_metadata)
        metadata["evidence_processing"] = {
            "newly_acquired_ids": [eid for eid in newly_acquired_ids if eid not in selected_set],
            "pending_ids": remaining_pending,
            "selected_ids": selected_ids,
            "processed_ids": processed_ids,
            "reprocess_ids": remaining_reprocess,
            "unprocessable_ids": unprocessable_ids,
            "deferred_ids": deferred_ids,
            "passage_hashes": passage_hashes,
            "incomplete_processing": incomplete,
            "provisional_updates_count": provisional_count,
        }
        metadata["incremental_update"] = {
            "new_passages_processed": len(bounded),
            "new_claims_extracted": len(new_claims),
            "claims_revalidated": len(claims_to_validate),
            "claims_preserved_unaffected": len(unaffected_ids),
            "claims_retained": len(updated_claims),
            "is_provisional": is_provisional,
            "pending_remaining": len(remaining_pending),
            "deferred_remaining": len(deferred_ids),
            "execution_duration_seconds": round(time.monotonic() - started, 3),
        }
        extraction_prov = getattr(self.claim_extractor, "last_execution_provenance", {}) or {}
        validation_prov = getattr(self.claim_validator, "last_execution_provenance", {}) or {}
        metadata["execution_provenance"] = {
            "synthesis_mode": self._resolve_synthesis_mode(extraction_prov, validation_prov),
            "claim_extraction": extraction_prov,
            "claim_validation": validation_prov,
        }
        metadata["context_assembly"] = getattr(self.claim_extractor, "last_context_metadata", {}) or {}

        limitations = list(dict.fromkeys([*existing.limitations, *self._aggregate_limitations(updated_claims, validations, evidence)]))
        if deferred_ids:
            limitations.append(
                f"{len(deferred_ids)} acquired evidence passage(s) were deferred due to execution resource constraints."
            )

        updated_knowledge = existing.model_copy(update={
            "sections": sections,
            "claims": updated_claims,
            "claim_validations": validations,
            "evidence_links": links,
            "contradictions": list(evidence.contradictions),
            "unresolved_questions": self._compile_unresolved_questions(updated_claims, plan),
            "overall_confidence": self._compute_overall_confidence(
                updated_claims, validations, evidence.contradictions, evidence=evidence
            ),
            "limitations": limitations,
            "warnings": list(dict.fromkeys([*existing.warnings, *evidence.warnings])),
            "synthesis_metadata": metadata,
        })
        reasoner = NativeAnalyticalReasoner(
            provider=None if is_provisional else self.provider,
            is_offline=True if is_provisional else self.is_offline,
        )
        return reasoner.analyze(
            knowledge=updated_knowledge,
            passages=evidence.passages,
            plan=plan,
            cancellation_token=cancellation_token,
        )

    def finalize_pending_evidence(
        self,
        existing: SynthesizedKnowledge,
        evidence: EvaluatedEvidenceCollection,
        *,
        plan: Optional[ResearchPlan] = None,
        perspectives: Optional[Union[PerspectiveSet, Sequence[PerspectiveItem]]] = None,
        cancellation_token: Optional[Callable[[], bool]] = None,
        timeout: Optional[float] = None,
        max_batch_passages: Optional[int] = None,
        unresolved_objective_ids: Optional[Set[str]] = None,
        unresolved_keywords: Optional[Set[str]] = None,
        allow_processing: bool = True,
    ) -> SynthesizedKnowledge:
        """Process remaining pending evidence within finalization resources or transparently defer it."""
        prior_proc = dict((existing.synthesis_metadata or {}).get("evidence_processing") or self._empty_processing_state())
        processed_set = set(prior_proc.get("processed_ids", []))
        pending_passages = [
            p for p in evidence.passages
            if p.evidence_id not in processed_set and not self._is_unprocessable_passage(p)
        ]
        if not pending_passages:
            if not getattr(existing, "analytical_findings", None):
                reasoner = NativeAnalyticalReasoner(provider=self.provider, is_offline=self.is_offline)
                return reasoner.analyze(
                    knowledge=existing,
                    passages=evidence.passages,
                    plan=plan,
                    cancellation_token=cancellation_token,
                )
            return existing
        if not allow_processing or (timeout is not None and timeout <= 1.0):
            deferred = list(dict.fromkeys([
                *prior_proc.get("deferred_ids", []),
                *[p.evidence_id for p in pending_passages],
            ]))
            meta = dict(existing.synthesis_metadata)
            proc = dict(prior_proc)
            proc["deferred_ids"] = deferred
            proc["pending_ids"] = [p.evidence_id for p in pending_passages]
            proc["incomplete_processing"] = True
            meta["evidence_processing"] = proc
            limitations = list(dict.fromkeys([
                *existing.limitations,
                f"{len(deferred)} pending evidence passage(s) could not be processed due to remaining resource constraints.",
            ]))
            return existing.model_copy(update={
                "synthesis_metadata": meta,
                "limitations": limitations,
            })

        return self.update_incrementally(
            existing=existing,
            new_passages=pending_passages,
            evidence=evidence,
            plan=plan,
            perspectives=perspectives,
            cancellation_token=cancellation_token,
            timeout=timeout,
            max_batch_passages=max_batch_passages or self.max_passages,
            unresolved_objective_ids=unresolved_objective_ids,
            unresolved_keywords=unresolved_keywords,
            is_provisional=False,
            defer_remaining=True,
        )

    async def synthesize_async(
        self,
        evidence: EvaluatedEvidenceCollection,
        plan: Optional[ResearchPlan] = None,
        perspectives: Optional[Union[PerspectiveSet, Sequence[PerspectiveItem]]] = None,
        cancellation_token: Optional[Callable[[], bool]] = None,
        timeout: Optional[float] = None,
    ) -> SynthesizedKnowledge:
        """Execute asynchronous knowledge synthesis with timeout support."""
        coro = asyncio.to_thread(
            self.synthesize,
            evidence=evidence,
            plan=plan,
            perspectives=perspectives,
            cancellation_token=cancellation_token,
            timeout=timeout,
        )
        if timeout is not None:
            try:
                return await asyncio.wait_for(coro, timeout=timeout)
            except asyncio.TimeoutError:
                raise SynthesisTimeoutError(f"Async synthesis exceeded timeout of {timeout}s.")
        return await coro

    # -----------------------------------------------------------------------
    # Section Organization Logic
    # -----------------------------------------------------------------------

    def _build_knowledge_sections(
        self,
        objective: str,
        claims: List[AtomicClaim],
        validations: Dict[str, ClaimValidationResult],
        links: List[ClaimEvidenceLink],
        contradictions: List[ContradictionGroup],
        plan: Optional[ResearchPlan],
    ) -> List[KnowledgeSection]:
        """Construct deterministic, typed knowledge sections from validated claims."""
        sections: List[KnowledgeSection] = []

        # 1. Executive Knowledge Summary
        exec_claims = [c for c in claims if c.validation_status in (ClaimValidationStatus.SUPPORTED, ClaimValidationStatus.CONTESTED)][:5]
        if not exec_claims:
            exec_claims = [c for c in claims if c.validation_status == ClaimValidationStatus.PARTIALLY_SUPPORTED][:5]
        exec_sup_ids = self._collect_evidence_ids(exec_claims, "supporting")
        exec_opp_ids = self._collect_evidence_ids(exec_claims, "opposing")
        supported_count = sum(1 for c in claims if c.validation_status == ClaimValidationStatus.SUPPORTED)
        partial_count = sum(1 for c in claims if c.validation_status == ClaimValidationStatus.PARTIALLY_SUPPORTED)
        contested_count = sum(1 for c in claims if c.validation_status == ClaimValidationStatus.CONTESTED)
        unsupported_count = sum(1 for c in claims if c.validation_status == ClaimValidationStatus.UNSUPPORTED)

        objective_label = summarize_topic_label(objective)
        exec_summary = (
            f"Synthesized analysis for research objective '{objective_label}'. "
            f"Extracted and validated {len(claims)} atomic claims ({supported_count} corroborated, "
            f"{partial_count} single-source/partial, {contested_count} contested, {unsupported_count} unsupported). "
            f"Found {len(contradictions)} potential conflict cluster(s)."
        )
        sections.append(
            KnowledgeSection(
                title="Executive Knowledge Summary",
                summary=exec_summary,
                claims=exec_claims,
                supporting_evidence_ids=exec_sup_ids,
                opposing_evidence_ids=exec_opp_ids,
            )
        )

        # 2. Key Empirical & Factual Findings
        # Separate established factual findings from speculative claims and deduplicate identical text
        factual_types = {ClaimType.EMPIRICAL, ClaimType.STATISTICAL, ClaimType.CAUSAL, ClaimType.DESCRIPTIVE, ClaimType.COMPARATIVE}
        factual_claims_raw = [
            c for c in claims
            if c.claim_type in factual_types and c.validation_status in (ClaimValidationStatus.SUPPORTED, ClaimValidationStatus.PARTIALLY_SUPPORTED)
        ]
        seen_factual_keys: Set[str] = set()
        factual_claims: List[AtomicClaim] = []
        for c in factual_claims_raw:
            norm_k = re.sub(r"[^a-z0-9]+", " ", c.claim_text.lower()).strip()
            if norm_k and norm_k in seen_factual_keys:
                continue
            if norm_k:
                seen_factual_keys.add(norm_k)
            factual_claims.append(c)
        if factual_claims:
            sections.append(
                KnowledgeSection(
                    title="Key Empirical & Factual Findings",
                    summary=f"Presents {len(factual_claims)} evidence-substantiated empirical and factual assertions.",
                    claims=factual_claims,
                    supporting_evidence_ids=self._collect_evidence_ids(factual_claims, "supporting"),
                    opposing_evidence_ids=self._collect_evidence_ids(factual_claims, "opposing"),
                )
            )

        # 3. Perspective-Based Sections
        # Group claims by epistemic stance
        by_stance: Dict[EpistemicStance, List[AtomicClaim]] = defaultdict(list)
        for c in claims:
            if c.perspective_stance is not None:
                by_stance[c.perspective_stance].append(c)

        for stance in sorted(by_stance.keys(), key=lambda s: s.value):
            stance_claims = by_stance[stance]
            sections.append(
                KnowledgeSection(
                    title=f"{stance.value.capitalize()} Perspective Findings",
                    summary=f"Analysis and findings developed from the {stance.value} epistemic stance ({len(stance_claims)} claims).",
                    claims=stance_claims,
                    supporting_evidence_ids=self._collect_evidence_ids(stance_claims, "supporting"),
                    opposing_evidence_ids=self._collect_evidence_ids(stance_claims, "opposing"),
                    perspective_stance=stance,
                )
            )

        # 4. Contested Findings & Debates (Contradiction-Aware)
        contested_claims = [c for c in claims if c.validation_status == ClaimValidationStatus.CONTESTED]
        if contested_claims:
            sections.append(
                KnowledgeSection(
                    title="Contested Findings & Methodological Debates",
                    summary=(
                        f"Identifies {len(contested_claims)} contested claim(s) where contradictory or "
                        f"conflicting evidence was detected across source passages."
                    ),
                    claims=contested_claims,
                    supporting_evidence_ids=self._collect_evidence_ids(contested_claims, "supporting"),
                    opposing_evidence_ids=self._collect_evidence_ids(contested_claims, "opposing"),
                    uncertainties=[
                        f"Disagreement across passages: {c.claim_id} has opposing evidence in {c.opposing_evidence_ids}"
                        for c in contested_claims
                    ],
                )
            )

        # 5. Hypotheses, Opinions & Interpretations
        speculative_types = {ClaimType.HYPOTHESIS, ClaimType.OPINION, ClaimType.INTERPRETIVE}
        speculative_claims = [c for c in claims if c.claim_type in speculative_types]
        if speculative_claims:
            sections.append(
                KnowledgeSection(
                    title="Hypotheses, Opinions & Interpretations",
                    summary=(
                        f"Contains {len(speculative_claims)} interpretive assertions, working hypotheses, "
                        f"or domain opinions clearly separated from verified empirical evidence."
                    ),
                    claims=speculative_claims,
                    supporting_evidence_ids=self._collect_evidence_ids(speculative_claims, "supporting"),
                    opposing_evidence_ids=self._collect_evidence_ids(speculative_claims, "opposing"),
                    uncertainties=["Interpretive or hypothetical assertions subject to future empirical validation."],
                )
            )

        # 6. Unsupported & Insufficient Evidence Areas
        unsupported_claims = [
            c for c in claims
            if c.validation_status in (ClaimValidationStatus.UNSUPPORTED, ClaimValidationStatus.INSUFFICIENT_EVIDENCE)
        ]
        if unsupported_claims:
            sections.append(
                KnowledgeSection(
                    title="Data Deficits & Unsupported Assertions",
                    summary=(
                        f"Documents {len(unsupported_claims)} assertion(s) for which retrieved evidence "
                        f"was insufficient or failed to provide substantiation."
                    ),
                    claims=unsupported_claims,
                    supporting_evidence_ids=self._collect_evidence_ids(unsupported_claims, "supporting"),
                    opposing_evidence_ids=self._collect_evidence_ids(unsupported_claims, "opposing"),
                    open_questions=[
                        f"What specific empirical studies can substantiate claim '{c.claim_text[:80]}...'?"
                        for c in unsupported_claims[:5]
                    ],
                )
            )

        return sections

    # -----------------------------------------------------------------------
    # Helper Computations
    # -----------------------------------------------------------------------

    @staticmethod
    def _collect_evidence_ids(claims: List[AtomicClaim], link_type: str) -> List[str]:
        """Aggregate unique evidence IDs from a group of claims."""
        collected: Set[str] = set()
        for c in claims:
            if link_type == "supporting":
                collected.update(c.supporting_evidence_ids)
            elif link_type == "opposing":
                collected.update(c.opposing_evidence_ids)
        return sorted(list(collected))

    @staticmethod
    def _compute_overall_confidence(
        claims: List[AtomicClaim],
        validations: Dict[str, ClaimValidationResult],
        contradictions: List[ContradictionGroup],
        evidence: Optional[EvaluatedEvidenceCollection] = None,
    ) -> float:
        """Compute calibrated aggregate synthesis confidence without circular inflation."""
        if not claims:
            return 0.0

        weighted_scores: List[float] = []
        corroborated_count = 0
        contested_count = 0
        unsubstantiated_count = 0

        for c in claims:
            v = validations.get(c.claim_id)
            status = v.validation_status if v else c.validation_status
            conf = v.confidence if v else c.confidence

            if status == ClaimValidationStatus.SUPPORTED:
                corroborated_count += 1
                weighted_scores.append(conf)
            elif status == ClaimValidationStatus.PARTIALLY_SUPPORTED:
                weighted_scores.append(conf * 0.85)
            elif status == ClaimValidationStatus.CONTESTED:
                contested_count += 1
                weighted_scores.append(conf * 0.60)
            else:
                unsubstantiated_count += 1
                weighted_scores.append(min(0.15, conf * 0.50))

        mean_conf = sum(weighted_scores) / float(len(claims))

        # Apply unsubstantiated-claim drag when many claims fail verification
        unsupported_ratio = unsubstantiated_count / float(len(claims))
        mean_conf = max(0.0, mean_conf - (0.20 * unsupported_ratio))

        # Cap confidence when zero claims achieved independent corroborated SUPPORTED status
        if corroborated_count == 0:
            mean_conf = min(mean_conf, 0.52)

        # Factor in measured retrieval relevance when available so weak chunks cannot inflate confidence
        if evidence and evidence.passages:
            measured_scores = [
                max(0.0, min(1.0, p.retrieval_score))
                for p in evidence.passages
                if p.retrieval_method != "unknown" or p.retrieval_score > 0.0
            ]
            if measured_scores:
                avg_retrieval = sum(measured_scores) / float(len(measured_scores))
                if avg_retrieval < 0.45:
                    mean_conf = min(mean_conf, max(0.15, avg_retrieval + 0.15))

        # Penalize confidence for contradiction clusters and contested claims
        contested_ratio = contested_count / float(len(claims))
        if contradictions or contested_count > 0:
            penalty = min(0.25, (0.05 * len(contradictions)) + (0.15 * contested_ratio))
            mean_conf = max(0.05, mean_conf - penalty)

        return round(min(0.92, max(0.0, mean_conf)), 2)

    @staticmethod
    def _aggregate_limitations(
        claims: List[AtomicClaim],
        validations: Dict[str, ClaimValidationResult],
        evidence: EvaluatedEvidenceCollection,
    ) -> List[str]:
        """Compile comprehensive transparent limitations."""
        limitations: List[str] = [
            "Synthesis is generated via AXIOM Native intelligence without Stanford STORM or Co-STORM engines.",
            "Heuristic evidence evaluations and claim validations do not constitute formal scientific verification or absolute truth.",
        ]
        if evidence.contradictions:
            limitations.append(
                f"Retrieved evidence contains {len(evidence.contradictions)} unverified contradiction candidates; conflicting claims preserved."
            )
        contested_count = sum(1 for c in claims if c.validation_status == ClaimValidationStatus.CONTESTED)
        if contested_count > 0:
            limitations.append(
                f"{contested_count} claim(s) exhibited direct opposition in the evidence pool and remain contested."
            )
        unsupported_count = sum(1 for c in claims if c.validation_status == ClaimValidationStatus.UNSUPPORTED)
        if unsupported_count > 0:
            limitations.append(
                f"{unsupported_count} assertion(s) lacked sufficient supporting evidence and are flagged as unsupported."
            )
        uncorroborated_count = sum(
            1
            for c in claims
            if c.validation_status == ClaimValidationStatus.PARTIALLY_SUPPORTED
            and not c.supporting_evidence_ids
        )
        if uncorroborated_count > 0:
            limitations.append(
                f"{uncorroborated_count} claim(s) rely strictly on single-passage provenance without independent corroboration."
            )
        return limitations

    def _compile_unresolved_questions(
        self,
        claims: List[AtomicClaim],
        plan: Optional[ResearchPlan],
    ) -> List[str]:
        """Compile unresolved questions from planning targets and unsupported claims."""
        questions: List[str] = []
        if plan:
            questions.extend(self._extract_plan_questions(plan))

        for c in claims:
            if c.validation_status in (ClaimValidationStatus.CONTESTED, ClaimValidationStatus.INSUFFICIENT_EVIDENCE):
                q = f"How can conflicting or insufficient evidence regarding '{c.topic}' be definitively resolved?"
                if q not in questions:
                    questions.append(q)

        return questions[:10]

    @staticmethod
    def _extract_plan_questions(plan: Optional[ResearchPlan]) -> List[str]:
        """Extract target investigative questions from research plan tasks."""
        if not plan:
            return []
        q_list: List[str] = []
        for t in plan.tasks:
            for q in t.target_questions:
                if q not in q_list:
                    q_list.append(q)
        return q_list
