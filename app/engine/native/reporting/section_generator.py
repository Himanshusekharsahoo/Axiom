"""AXIOM Native Section Generator.

Transforms validated Phase E5 SynthesizedKnowledge into cohesive, evidence-grounded
report sections, preserving evidential status, perspectives, and uncertainty.
"""

from collections import defaultdict
import json
import logging
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from app.engine.native.claim_dedup import (
    claim_similarity_tokens,
    claims_are_near_duplicates,
    deduplicate_claims,
    normalized_claim_key,
)
from app.engine.native.criterion_semantics import (
    SECURITY_ARCHITECTURE_CONCEPT_PHRASES,
    SECURITY_TENANT_CONCEPT_PHRASES,
    TRANSACTION_ISOLATION_CONCEPT_PHRASES,
    has_security_architecture_concept,
    has_security_tenant_concept,
    has_security_vulnerability_evidence,
    has_transaction_isolation_concept,
    is_security_architecture_criterion,
    is_security_tenant_criterion,
    is_security_vulnerability_criterion,
    is_transaction_acid_criterion,
    security_architecture_excluded_direct_tokens,
    security_tenant_excluded_direct_tokens,
)
from app.engine.native.evidence.models import EvidencePassage
from app.engine.native.evidence.semantics import (
    canonical_work_identity_key,
    has_scope_or_qualifier_mismatch,
    is_index_or_toc_noise,
)
from app.engine.native.orchestrator.context_assembly import assemble_section_writing_context
from app.engine.native.perspective_discovery.models import EpistemicStance
from app.engine.native.planning.models import ResearchIntent, ResearchPlan
from app.engine.native.reporting.citation_renderer import NativeCitationRenderer
from app.engine.native.reporting.models import (
    ReportGenerationConfig,
    ReportOutline,
    ReportParagraph,
    ReportSection,
    ReportValidationError,
)
from app.engine.native.synthesis.analytical_reasoning import (
    NativeAnalyticalReasoner,
    extract_comparison_entities_and_criteria,
)
from app.engine.native.synthesis.models import (
    AnalyticalFinding,
    AtomicClaim,
    CalculationRecord,
    ClaimRelationship,
    ClaimType,
    ClaimValidationStatus,
    KnowledgeSection,
    SynthesizedKnowledge,
)
from app.engine.native.topic_utils import summarize_topic_label

logger = logging.getLogger("axiom.engine.native.reporting.section_generator")


class NativeSectionGenerator:
    """Generates structured, evidence-grounded sections from SynthesizedKnowledge."""

    def __init__(
        self,
        citation_renderer: NativeCitationRenderer,
        config: Optional[ReportGenerationConfig] = None,
    ) -> None:
        """Initialize the section generator.

        Args:
            citation_renderer: NativeCitationRenderer for registering and resolving citations.
            config: Optional ReportGenerationConfig.
        """
        self.citation_renderer = citation_renderer
        self.config = config or ReportGenerationConfig()

    def generate_all_sections(
        self,
        knowledge: SynthesizedKnowledge,
        passage_map: Optional[Dict[str, EvidencePassage]] = None,
        plan: Optional[ResearchPlan] = None,
        outline: Optional[ReportOutline] = None,
        coverage_assessment: Optional[Any] = None,
    ) -> Tuple[str, str, str, str, List[ReportSection]]:
        """Generate title, abstract, executive summary, methodology, and all body sections.

        Returns:
            Tuple of (title, abstract, executive_summary, methodology, sections).
        """
        passages = passage_map or {}
        topic_label = summarize_topic_label(knowledge.research_objective)
        title = f"Research Intelligence Report: {topic_label}"

        # Filter index/TOC fragments and deduplicate near-duplicate claims prior to composition
        non_toc_claims = [c for c in knowledge.claims if not is_index_or_toc_noise(c.claim_text or "")]
        cleaned_claims = non_toc_claims if non_toc_claims or not knowledge.claims else list(knowledge.claims)
        deduped_claims = deduplicate_claims(cleaned_claims, passages=passages)
        working_knowledge = knowledge.model_copy(update={"claims": deduped_claims})

        # Ensure analytical/comparative/calculation structures exist when KnowledgeSection or analytical_findings are absent
        # without adding synthetic limitations onto manually constructed unit-test objects.
        if (
            not getattr(working_knowledge, "analytical_findings", None)
            and (working_knowledge.sections or (plan is not None and getattr(plan, "intent", None) is not None))
        ):
            prior_lims = list(working_knowledge.limitations)
            analyzed = NativeAnalyticalReasoner(is_offline=True).analyze(
                knowledge=working_knowledge,
                passages=list(passages.values()),
                plan=plan,
                coverage_assessment=coverage_assessment,
            )
            working_knowledge = analyzed.model_copy(update={"limitations": prior_lims})

        # 1. Executive Summary
        exec_summary = self._generate_executive_summary(working_knowledge, coverage_assessment=coverage_assessment)

        # 2. Abstract
        abstract = self._generate_abstract(working_knowledge)

        # 3. Methodology & Evidential Basis
        methodology = self._generate_methodology(working_knowledge, passages)

        # 4. Body Sections
        sections: List[ReportSection] = []

        # 4A. Main Empirical & Factual Findings
        emitted_claim_ids: set = set()
        emitted_text_keys: set = set()
        emitted_claims: List[AtomicClaim] = []
        findings_sec = self._generate_main_findings_section(
            working_knowledge,
            passages,
            emitted_claim_ids=emitted_claim_ids,
            emitted_text_keys=emitted_text_keys,
            emitted_claims=emitted_claims,
        )
        if findings_sec and findings_sec.paragraphs:
            sections.append(findings_sec)

        # 4A-1b. Higher-order Analytical Synthesis from KnowledgeSections & AnalyticalFindings
        analytical_sec = self._generate_analytical_synthesis_section(
            knowledge=working_knowledge,
            passages=passages,
            outline=outline,
        )
        if analytical_sec and analytical_sec.paragraphs:
            sections.append(analytical_sec)

        # 4A-2. Criterion-Level Comparative Synthesis (2, 3, or N entities)
        comparative_sec = self._generate_comparative_synthesis_section(
            knowledge=working_knowledge,
            passages=passages,
            plan=plan,
        )
        if comparative_sec and comparative_sec.paragraphs:
            sections.append(comparative_sec)
            emitted_claim_ids.update(comparative_sec.claim_ids)
            for c in working_knowledge.claims:
                if c.claim_id in comparative_sec.claim_ids:
                    emitted_text_keys.add(self._claim_norm_key(c.claim_text))
                    if c not in emitted_claims:
                        emitted_claims.append(c)

        # 4A-3. Reproducible Quantitative & Deterministic Calculations
        quant_sec = self._generate_quantitative_analysis_section(
            knowledge=working_knowledge,
            passages=passages,
        )
        if quant_sec and quant_sec.paragraphs:
            sections.append(quant_sec)

        # Pre-generate subsequent primary sections so Multi-Perspective Analysis knows
        # which claims are already rendered verbatim elsewhere and avoids repetition.
        contested_sec: Optional[ReportSection] = None
        if self.config.include_contested_section:
            contested_sec = self._generate_contested_section(working_knowledge, passages)
            if contested_sec and contested_sec.paragraphs:
                emitted_claim_ids.update(contested_sec.claim_ids)
                for c in working_knowledge.claims:
                    if c.claim_id in contested_sec.claim_ids:
                        emitted_text_keys.add(self._claim_norm_key(c.claim_text))
                        if c not in emitted_claims:
                            emitted_claims.append(c)

        hypo_sec: Optional[ReportSection] = None
        if self.config.include_hypotheses_section:
            hypo_sec = self._generate_hypotheses_section(working_knowledge, passages)
            if hypo_sec and hypo_sec.paragraphs:
                emitted_claim_ids.update(hypo_sec.claim_ids)
                for c in working_knowledge.claims:
                    if c.claim_id in hypo_sec.claim_ids:
                        emitted_text_keys.add(self._claim_norm_key(c.claim_text))
                        if c not in emitted_claims:
                            emitted_claims.append(c)

        unsupported_sec: Optional[ReportSection] = None
        if self.config.include_unsupported_section:
            unsupported_sec = self._generate_unsupported_section(working_knowledge, passages)
            if unsupported_sec and unsupported_sec.paragraphs:
                emitted_claim_ids.update(unsupported_sec.claim_ids)
                for c in working_knowledge.claims:
                    if c.claim_id in unsupported_sec.claim_ids:
                        emitted_text_keys.add(self._claim_norm_key(c.claim_text))
                        if c not in emitted_claims:
                            emitted_claims.append(c)

        # 4B. Multi-Perspective Analysis (balanced across all discovered stances without duplicating text)
        if self.config.include_perspective_sections:
            perspective_secs = self._generate_perspective_sections(
                working_knowledge,
                passages,
                plan=plan,
                emitted_claim_ids=emitted_claim_ids,
                emitted_text_keys=emitted_text_keys,
                emitted_claims=emitted_claims,
            )
            sections.extend(perspective_secs)

        # 4C. Contested Findings & Disagreements
        if contested_sec and contested_sec.paragraphs:
            sections.append(contested_sec)

        # 4D. Hypotheses, Opinions & Interpretations
        if hypo_sec and hypo_sec.paragraphs:
            sections.append(hypo_sec)

        # 4E. Unsupported Areas & Data Deficits
        if unsupported_sec and unsupported_sec.paragraphs:
            sections.append(unsupported_sec)

        # 4F. Research Limitations
        if self.config.include_limitations_section:
            limitations_sec = self._generate_limitations_section(working_knowledge)
            if limitations_sec and limitations_sec.paragraphs:
                sections.append(limitations_sec)

        # 4G. Conclusion & Next Steps
        conclusion_sec = self._generate_conclusion_section(
            working_knowledge,
            plan=plan,
            coverage_assessment=coverage_assessment,
        )
        if conclusion_sec and conclusion_sec.paragraphs:
            sections.append(conclusion_sec)

        return title, abstract, exec_summary, methodology, sections

    # -----------------------------------------------------------------------
    # Section Generators
    # -----------------------------------------------------------------------

    @staticmethod
    def _effective_claim_status(claim: AtomicClaim) -> str:
        """Resolve normalized validation/verification status without inflating certainty."""
        meta = getattr(claim, "metadata", None) or {}
        if isinstance(meta, dict) and meta.get("verification_status"):
            ver_s = str(meta["verification_status"]).strip().lower()
            if ver_s in ("contradicted", "insufficient_evidence", "unverifiable"):
                return ver_s
        raw = getattr(claim, "validation_status", None)
        return (raw.value if hasattr(raw, "value") else str(raw or "unassessed")).strip().lower()

    @staticmethod
    def _filter_substantiating_evidence_ids(
        claim: AtomicClaim,
        passages: Dict[str, EvidencePassage],
    ) -> List[str]:
        """Return deduplicated evidence IDs that actually substantiate the claim."""
        status = NativeSectionGenerator._effective_claim_status(claim)
        if status in ("unsupported", "insufficient_evidence", "unverifiable", "unassessed"):
            return []

        sup_set = set(claim.supporting_evidence_ids or [])
        raw_candidates = list(claim.supporting_evidence_ids) if sup_set else list(claim.evidence_ids)
        origin_pid = (claim.metadata or {}).get("originating_passage_id")

        seen: Set[str] = set()
        valid_ids: List[str] = []
        claim_tokens = claim_similarity_tokens(claim.claim_text or "")

        for raw_eid in raw_candidates:
            eid = str(raw_eid or "").strip()
            if not eid or eid in seen:
                continue
            p = passages.get(eid)
            if p is None:
                if sup_set:
                    seen.add(eid)
                    valid_ids.append(eid)
                continue

            p_text = (p.text or "").strip()
            if not p_text:
                continue
            if is_index_or_toc_noise(p_text):
                prose_lines = [
                    ln.strip()
                    for ln in p_text.splitlines()
                    if len(ln.strip()) >= 20 and not is_index_or_toc_noise(ln.strip())
                ]
                if not prose_lines:
                    continue

            if len(claim_tokens) >= 4 and len(p_text) >= 25:
                p_tokens = claim_similarity_tokens(p_text)
                overlap = len(claim_tokens & p_tokens)
                if eid in sup_set or eid == origin_pid:
                    if len(claim_tokens) >= 5 and overlap == 0:
                        continue
                    if overlap <= 1 and has_scope_or_qualifier_mismatch(claim.claim_text, p_text):
                        continue
                else:
                    if overlap < 2 or has_scope_or_qualifier_mismatch(claim.claim_text, p_text):
                        continue

            seen.add(eid)
            valid_ids.append(eid)

        return valid_ids

    def _generate_abstract(self, knowledge: SynthesizedKnowledge) -> str:
        """Construct academic abstract grounded in synthesis findings and epistemic status."""
        total_claims = len(knowledge.claims)
        supported_count = sum(1 for c in knowledge.claims if self._effective_claim_status(c) == "supported")
        partial_count = sum(1 for c in knowledge.claims if self._effective_claim_status(c) == "partially_supported")
        contested_count = sum(1 for c in knowledge.claims if self._effective_claim_status(c) in ("contested", "contradicted"))
        insufficient_count = sum(
            1
            for c in knowledge.claims
            if self._effective_claim_status(c) in ("insufficient_evidence", "unverifiable", "unsupported")
        )
        analytical_count = len(getattr(knowledge, "analytical_findings", ()) or ())
        calc_count = len(getattr(knowledge, "calculations", ()) or ())

        objective_label = summarize_topic_label(knowledge.research_objective)
        partial_clause = f", {partial_count} partially supported finding(s)" if partial_count else ""
        deficit_clause = f", and {insufficient_count} unverified/insufficient area(s)" if insufficient_count else ""
        analytical_clause = (
            f" Higher-order synthesis produced {analytical_count} analytical finding(s)"
            + (f" and {calc_count} reproducible quantitative calculation(s)." if calc_count else ".")
            if analytical_count
            else ""
        )
        return (
            f"This intelligence report investigates '{objective_label}'. "
            f"Based on native evidential synthesis across {total_claims} distinct atomic claim(s), "
            f"evaluation identified {supported_count} corroborated finding(s){partial_clause}, "
            f"and {contested_count} contested debate area(s){deficit_clause}.{analytical_clause} "
            f"Overall synthesis confidence is assessed at {knowledge.overall_confidence:.2f} [0.0 - 1.0]. "
            f"Evidential grounding and epistemic qualification are maintained without fabricating certainty."
        )

    def _generate_executive_summary(
        self,
        knowledge: SynthesizedKnowledge,
        coverage_assessment: Optional[Any] = None,
    ) -> str:
        """Construct concise executive summary reflecting analytical conclusions, support strength, and gaps."""
        supported_claims = [c for c in knowledge.claims if self._effective_claim_status(c) == "supported"]
        partial_claims = [c for c in knowledge.claims if self._effective_claim_status(c) == "partially_supported"]
        contested_claims = [c for c in knowledge.claims if self._effective_claim_status(c) in ("contested", "contradicted")]
        unverified_claims = [
            c
            for c in knowledge.claims
            if self._effective_claim_status(c) in ("insufficient_evidence", "unverifiable", "unsupported")
        ]
        analytical_findings: List[AnalyticalFinding] = [
            f
            for f in (getattr(knowledge, "analytical_findings", ()) or ())
            if f.epistemic_category in ("analytical_interpretation", "comparative_finding", "conditional_conclusion", "calculated_result")
        ]

        key_points: List[str] = []
        for af in analytical_findings[:2]:
            key_points.append(f"- [{af.epistemic_category}] {af.summary}")
        for c in supported_claims[: max(1, 3 - len(key_points))]:
            if len(key_points) >= 3:
                break
            key_points.append(f"- {c.claim_text}")
        if len(key_points) < 3 and partial_claims:
            for c in partial_claims[: 3 - len(key_points)]:
                key_points.append(f"- [Partially supported] {c.claim_text}")

        bullet_str = (
            "\n".join(key_points)
            if key_points
            else "- Retrieved evidence was insufficient to substantiate empirical conclusions."
        )

        notes: List[str] = []
        if not supported_claims and partial_claims:
            notes.append(
                f"{len(partial_claims)} finding(s) carry preliminary/single-source support without independent cross-source corroboration."
            )
        if contested_claims:
            notes.append(f"{len(contested_claims)} contested assertion(s) exhibit contradictory source evidence.")
        if unverified_claims:
            notes.append(f"{len(unverified_claims)} area(s) lack sufficient or verifiable supporting evidence.")
        proc_state = (knowledge.synthesis_metadata or {}).get("evidence_processing") or {}
        if isinstance(proc_state, dict) and (proc_state.get("incomplete_processing") or proc_state.get("deferred_ids") or proc_state.get("pending_ids")):
            notes.append("Some acquired evidence passages remained pending/deferred within resource limits.")
        if coverage_assessment is not None and getattr(coverage_assessment, "objective_sufficiency", None):
            suff = getattr(coverage_assessment, "objective_sufficiency", {})
            if isinstance(suff, dict) and suff:
                insuff_dims = [k for k, v in suff.items() if str(v) in ("insufficient", "unverified")]
                if insuff_dims:
                    notes.append(f"Incomplete objective coverage on: {', '.join(insuff_dims[:4])}.")

        notes_str = ("\nNote: " + " ".join(notes)) if notes else ""
        objective_label = summarize_topic_label(knowledge.research_objective)
        return (
            f"Investigation into '{objective_label}' established an aggregate confidence of "
            f"{knowledge.overall_confidence:.2f}. Key findings include:\n{bullet_str}{notes_str}"
        )

    def _generate_methodology(
        self,
        knowledge: SynthesizedKnowledge,
        passages: Dict[str, EvidencePassage],
    ) -> str:
        """Document transparent research methodology and evidential basis."""
        total_sources = len(passages)
        local_count = sum(1 for p in passages.values() if "local" in str(getattr(p.source, "source_type", "")).lower())
        web_count = sum(1 for p in passages.values() if "web" in str(getattr(p.source, "source_type", "")).lower())

        return (
            f"This report was compiled using AXIOM Native Intelligence. Evidential inputs comprise "
            f"{total_sources} retrieved passages ({local_count} local workspace document chunks, "
            f"{web_count} verified web sources). Atomic claims were extracted across empirical, statistical, "
            f"causal, comparative, and descriptive taxonomies. Claim validation evaluated evidence coverage, "
            f"polarity contrast, and contradiction clusters. Confidence scoring reflects heuristic and empirical "
            f"support rigor, and does not claim absolute scientific verification."
        )

    @staticmethod
    def _claim_norm_key(text: str) -> str:
        """Canonicalize claim text for deterministic cross-section deduplication."""
        return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()

    @staticmethod
    def _claim_relevance_metrics(
        claim: AtomicClaim,
        passages: Dict[str, EvidencePassage],
    ) -> Tuple[bool, float]:
        """Return (is_strong_or_unmeasured, best_relevance_score) for main-finding prioritization."""
        target_ids = claim.supporting_evidence_ids or claim.evidence_ids
        measured: List[float] = []
        for eid in target_ids:
            p = passages.get(eid)
            if p is None:
                continue
            if getattr(p, "retrieval_method", "unknown") != "unknown" or float(getattr(p, "retrieval_score", 0.0) or 0.0) > 0.0:
                measured.append(float(p.retrieval_score))
        if not measured:
            return True, 0.50
        best = max(measured)
        return best >= 0.45, best

    def _generate_main_findings_section(
        self,
        knowledge: SynthesizedKnowledge,
        passages: Dict[str, EvidencePassage],
        emitted_claim_ids: Optional[set] = None,
        emitted_text_keys: Optional[set] = None,
        emitted_claims: Optional[List[AtomicClaim]] = None,
    ) -> ReportSection:
        """Construct the Main Findings section preferring high-relevance substantiated claims."""
        factual_types = {ClaimType.EMPIRICAL, ClaimType.STATISTICAL, ClaimType.CAUSAL, ClaimType.DESCRIPTIVE, ClaimType.COMPARATIVE}
        supported_claims = [
            c for c in knowledge.claims
            if c.claim_type in factual_types
            and self._effective_claim_status(c) in ("supported", "partially_supported")
        ]

        # Rank claims preferring SUPPORTED status and measured relevance >= 0.45
        ranked_entries = []
        for c in supported_claims:
            is_strong, best_rel = self._claim_relevance_metrics(c, passages)
            eff_st = self._effective_claim_status(c)
            is_supported = 1 if eff_st == "supported" else 0
            ranked_entries.append((is_supported, 1 if is_strong else 0, round(best_rel, 4), c))
        ranked_entries.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)

        strong_present = any(item[1] == 1 for item in ranked_entries)
        # Preserve unique topic/criterion disclosure from < 0.45 passages only if strong passages
        # do not already cover that topic, or when strong passages are absent.
        strong_topic_keys: Set[str] = {
            self._claim_norm_key(item[3].topic or "")
            for item in ranked_entries
            if item[1] == 1 and item[3].topic
        }

        selected_claims: List[AtomicClaim] = []
        for _is_sup, is_strong, _rel, c in ranked_entries:
            if not is_strong and strong_present:
                t_key = self._claim_norm_key(c.topic or "")
                # Skip weak-relevance (< 0.45) clutter when strong findings already cover topic/corpus
                if not t_key or t_key in strong_topic_keys or sum(1 for x in ranked_entries if x[1] == 1) >= 6:
                    continue
            selected_claims.append(c)

        # Balance selection cleanly within max_paragraphs_per_section without burying unique topics
        max_findings = max(1, int(getattr(self.config, "max_paragraphs_per_section", 15) or 15))
        if len(selected_claims) > max_findings and max_findings > 1:
            by_topic: Dict[str, List[AtomicClaim]] = defaultdict(list)
            topic_order: List[str] = []
            for c in selected_claims:
                tk = (c.topic or "").strip().lower() or "_general"
                if tk not in by_topic:
                    topic_order.append(tk)
                by_topic[tk].append(c)
            balanced: List[AtomicClaim] = []
            idx_t = 0
            while len(balanced) < max_findings:
                progressed = False
                for tk in topic_order:
                    bucket = by_topic[tk]
                    if idx_t < len(bucket):
                        balanced.append(bucket[idx_t])
                        progressed = True
                        if len(balanced) >= max_findings:
                            break
                if not progressed:
                    break
                idx_t += 1
            selected_claims = balanced

        paragraphs: List[ReportParagraph] = []
        section_claim_ids: List[str] = []
        section_ev_ids: List[str] = []
        local_seen_ids = emitted_claim_ids if emitted_claim_ids is not None else set()
        local_seen_keys = emitted_text_keys if emitted_text_keys is not None else set()
        local_seen_claims = emitted_claims if emitted_claims is not None else []

        for c in selected_claims:
            norm_key = self._claim_norm_key(c.claim_text)
            if c.claim_id in local_seen_ids or (norm_key and norm_key in local_seen_keys):
                continue
            if any(claims_are_near_duplicates(c, prev) for prev in local_seen_claims):
                continue
            local_seen_ids.add(c.claim_id)
            if norm_key:
                local_seen_keys.add(norm_key)
            local_seen_claims.append(c)

            p_text, p_ev_ids, p_cnums = self._format_claim_paragraph(c, passages, qualify_partial=True)
            paragraphs.append(
                ReportParagraph(
                    text=p_text,
                    claim_ids=[c.claim_id],
                    evidence_ids=p_ev_ids,
                    citation_numbers=p_cnums,
                    paragraph_type="finding",
                )
            )
            section_claim_ids.append(c.claim_id)
            section_ev_ids.extend(p_ev_ids)

        return ReportSection(
            title="Key Empirical & Analytical Findings",
            level=2,
            section_type="main_findings",
            paragraphs=paragraphs,
            claim_ids=section_claim_ids,
            evidence_ids=sorted(list(set(section_ev_ids))),
        )

    @staticmethod
    def _extract_comparison_entities(topic: str) -> List[str]:
        """Extract distinct named comparison subjects (e.g. PostgreSQL 19.0 vs MySQL 8.4)."""
        if not topic:
            return []
        cleaned = re.sub(r"^(?:compare|evaluate|analyze|assess|contrast)\s+", "", topic.strip(), flags=re.IGNORECASE)
        for pat in (
            r"^([A-Za-z0-9][A-Za-z0-9\.\-\s]{1,35}?)\s+(?:vs\.?|versus)\s+([A-Za-z0-9][A-Za-z0-9\.\-\s]{1,35}?)(?:\s+(?:for|across|in|on|with|under|regarding|based)\b|[,:;]|(?:\.\s|\.$)|$)",
            r"^(?:between\s+)?([A-Za-z0-9][A-Za-z0-9\.\-\s]{1,35}?)\s+and\s+([A-Za-z0-9][A-Za-z0-9\.\-\s]{1,35}?)(?:\s+(?:for|across|in|on|with|under|regarding|based)\b|[,:;]|(?:\.\s|\.$)|$)",
        ):
            m = re.search(pat, cleaned, flags=re.IGNORECASE)
            if m:
                a = m.group(1).strip(" .,:;")
                b = m.group(2).strip(" .,:;")
                if a and b and a.lower() != b.lower():
                    return [a, b]
        return []

    @staticmethod
    def _criterion_concept_patterns(dim_name: str) -> Tuple[Set[str], Tuple[str, ...]]:
        """Derive criterion-specific direct tokens and domain concepts without generic topic noise."""
        low = (dim_name or "").lower()
        generic_dim_words = {
            "and", "the", "for", "with", "under", "strategies", "compliance",
            "architecture", "guarantees", "control", "overhead", "management",
            "considerations", "performance", "deployment", "system",
        }
        raw_toks = set(re.findall(r"[a-z0-9]{3,}", low))
        is_sec_tenant = is_security_tenant_criterion(low)
        is_sec_arch = is_security_architecture_criterion(low)
        excluded_toks = set(generic_dim_words)
        if is_sec_tenant:
            # Exclude ambiguous single tokens (e.g. "isolation", "access", "security")
            # so transaction isolation or generic "access method" text cannot match via token overlap.
            excluded_toks.update(security_tenant_excluded_direct_tokens())
            excluded_toks.add("security")
        if is_sec_arch:
            excluded_toks.update(security_architecture_excluded_direct_tokens())
        direct_toks = raw_toks - excluded_toks
        if not direct_toks and not (is_sec_tenant or is_sec_arch):
            direct_toks = raw_toks

        concepts: Set[str] = set()
        if is_transaction_acid_criterion(low):
            concepts.update(TRANSACTION_ISOLATION_CONCEPT_PHRASES)
        if any(k in low for k in ("concurr", "locking", "lock", "deadlock")):
            concepts.update({
                "lock", "locks", "locking", "deadlock", "latch", "latches", "mutex",
                "mutexes", "row-level", "predicate lock", "shared lock", "exclusive lock",
                "auto-increment locking", "innodb_autoinc_lock_mode", "contention",
                "serialization failure", "wait", "blocked", "blocking", "rw-locks",
            })
        if any(k in low for k in ("index", "query planner", "query optimization", "query perf")):
            concepts.update({
                "index", "indexes", "indexing", "b-tree", "btree", "gin", "gist",
                "brin", "hash index", "adaptive hash", "full-text", "spatial",
                "index scan", "sequential scan", "query planner", "optimizer",
                "cardinality", "jsonb", "operator class", "operator classes",
                "leaf page", "leaf pages", "metapage", "clustered",
            })
        if is_sec_tenant:
            concepts.update(SECURITY_TENANT_CONCEPT_PHRASES)
        if is_sec_arch:
            concepts.update(SECURITY_ARCHITECTURE_CONCEPT_PHRASES)
        if any(k in low for k in ("scalab", "latency", "benchmark", "infrastructure", "operational", "throughput", "backup")):
            concepts.update({
                "scalability", "scalable", "replication", "replica", "group replication",
                "multi-primary", "cluster", "sharding", "partition", "throughput",
                "latency", "benchmark", "benchmarks", "disk-bound", "backup", "backups",
                "pg_dump", "checkpoint", "flushing", "adaptive flushing", "memory",
                "swapping", "mysqld", "my.cnf", "postgresql.conf",
            })
        return direct_toks, tuple(sorted(concepts))

    def _score_claim_with_concepts(
        self,
        claim: AtomicClaim,
        direct_toks: Set[str],
        concept_phrases: Tuple[str, ...],
        dim_name: str = "",
    ) -> Tuple[int, int]:
        """Return (total_score, concept_hits) strictly from claim_text and heading."""
        if is_index_or_toc_noise(claim.claim_text or ""):
            return 0, 0
        heading = str((claim.metadata or {}).get("section_heading") or "")
        text_low = f"{claim.claim_text} {heading}".lower()
        if dim_name and is_security_vulnerability_criterion(dim_name):
            # Only the atomic supporting claim can qualify this criterion.
            if not has_security_vulnerability_evidence(claim.claim_text or ""):
                return 0, 0
        elif dim_name and is_security_tenant_criterion(dim_name) and is_security_architecture_criterion(dim_name):
            if not (has_security_tenant_concept(text_low) or has_security_architecture_concept(text_low)):
                return 0, 0
        elif dim_name and is_security_tenant_criterion(dim_name):
            # Transaction isolation alone never qualifies for application security / tenant isolation.
            if not has_security_tenant_concept(text_low):
                return 0, 0
        elif dim_name and is_security_architecture_criterion(dim_name) and any(
            k in dim_name.lower() for k in ("security", "privacy", "attack")
        ):
            # Transaction serialization-failure monitoring alone never qualifies for security architecture.
            if not has_security_architecture_concept(text_low):
                return 0, 0
        text_toks = set(re.findall(r"[a-z0-9]{3,}", text_low))
        direct_hits = len(direct_toks & text_toks)
        concept_hits = sum(
            1
            for ph in concept_phrases
            if re.search(rf"\b{re.escape(ph)}\b", text_low)
        )
        if dim_name and is_security_tenant_criterion(dim_name) and direct_hits == 0 and concept_hits == 0:
            # Qualified via contextual role/policy + security co-occurrence rule.
            concept_hits = 1
        return (3 * direct_hits) + (2 * concept_hits), concept_hits

    def _score_claim_for_criterion(
        self,
        claim: AtomicClaim,
        direct_toks: Set[str],
        concept_phrases: Tuple[str, ...],
        dim_name: str = "",
    ) -> int:
        """Score substantive criterion alignment strictly from claim_text and heading (not multi-criterion query topics)."""
        score, _ = self._score_claim_with_concepts(claim, direct_toks, concept_phrases, dim_name=dim_name)
        return score

    def _generate_analytical_synthesis_section(
        self,
        knowledge: SynthesizedKnowledge,
        passages: Dict[str, EvidencePassage],
        outline: Optional[ReportOutline] = None,
    ) -> Optional[ReportSection]:
        """Integrate KnowledgeSections and higher-order AnalyticalFindings into cohesive body synthesis."""
        findings = [
            f
            for f in (getattr(knowledge, "analytical_findings", ()) or ())
            if f.epistemic_category in ("analytical_interpretation", "conditional_conclusion")
        ]
        thematic_k_sections = [
            ks
            for ks in (knowledge.sections or ())
            if ks.perspective_stance is None
            and "executive" not in ks.title.lower()
            and "deficit" not in ks.title.lower()
            and "unsupported" not in ks.title.lower()
            and "contested" not in ks.title.lower()
            and "hypothes" not in ks.title.lower()
            and ks.title != "Key Empirical & Factual Findings"
        ]
        if not findings and not thematic_k_sections:
            return None

        paragraphs: List[ReportParagraph] = []
        sec_claim_ids: List[str] = []
        sec_ev_ids: List[str] = []
        sec_finding_ids: List[str] = []
        sec_obj_ids: List[str] = []
        sec_calc_ids: List[str] = []

        for ks in thematic_k_sections[:4]:
            valid_eids = [eid for eid in ks.supporting_evidence_ids if eid in passages][:6]
            cnums = sorted(
                {
                    self.citation_renderer.register_evidence(
                        evidence_id=eid,
                        claim_id=ks.claims[0].claim_id if ks.claims else "",
                        passage=passages.get(eid),
                        claim_text=ks.summary,
                    )
                    for eid in valid_eids
                }
            )
            marker = self.citation_renderer.format_inline_marker(cnums) if cnums else ""
            txt = NativeCitationRenderer.deduplicate_inline_markers(
                f"**{ks.title}**: {ks.summary} {marker}".strip()
            )
            c_ids = [c.claim_id for c in ks.claims]
            paragraphs.append(
                ReportParagraph(
                    text=txt,
                    claim_ids=c_ids,
                    evidence_ids=valid_eids,
                    citation_numbers=cnums,
                    analytical_finding_ids=list(ks.analytical_finding_ids),
                    calculation_ids=list(ks.calculation_ids),
                    paragraph_type="body",
                )
            )
            sec_claim_ids.extend(cid for cid in c_ids if cid not in sec_claim_ids)
            sec_ev_ids.extend(eid for eid in valid_eids if eid not in sec_ev_ids)
            sec_finding_ids.extend(fid for fid in ks.analytical_finding_ids if fid not in sec_finding_ids)
            sec_obj_ids.extend(oid for oid in ks.objective_ids if oid not in sec_obj_ids)
            sec_calc_ids.extend(cid for cid in ks.calculation_ids if cid not in sec_calc_ids)

        for af in findings[:6]:
            valid_eids = [
                eid
                for eid in af.supporting_evidence_ids
                if eid in passages or not passages
            ][:6]
            first_cid = af.supporting_claim_ids[0] if af.supporting_claim_ids else ""
            cnums = sorted(
                {
                    self.citation_renderer.register_evidence(
                        evidence_id=eid,
                        claim_id=first_cid,
                        passage=passages.get(eid),
                        claim_text=af.summary,
                    )
                    for eid in valid_eids
                }
            )
            marker = self.citation_renderer.format_inline_marker(cnums) if cnums else ""
            cond_note = (
                f" Conditions: {'; '.join(af.conditions[:2])}."
                if af.conditions
                else ""
            )
            txt = NativeCitationRenderer.deduplicate_inline_markers(
                f"**{af.title}** [{af.epistemic_category}, causal_strength={af.causal_strength}]: "
                f"{af.summary}{cond_note} {marker}".strip()
            )
            paragraphs.append(
                ReportParagraph(
                    text=txt,
                    claim_ids=list(af.supporting_claim_ids),
                    evidence_ids=valid_eids,
                    citation_numbers=cnums,
                    analytical_finding_ids=[af.finding_id],
                    calculation_ids=list(af.calculation_ids),
                    paragraph_type="finding",
                )
            )
            sec_claim_ids.extend(cid for cid in af.supporting_claim_ids if cid not in sec_claim_ids)
            sec_ev_ids.extend(eid for eid in valid_eids if eid not in sec_ev_ids)
            if af.finding_id not in sec_finding_ids:
                sec_finding_ids.append(af.finding_id)
            sec_obj_ids.extend(oid for oid in af.objective_ids if oid not in sec_obj_ids)
            sec_calc_ids.extend(cid for cid in af.calculation_ids if cid not in sec_calc_ids)

        if not paragraphs:
            return None

        return ReportSection(
            title="Analytical Synthesis & Thematic Integration",
            level=2,
            section_type="analytical_synthesis",
            purpose="Integrate higher-order analytical patterns, causal qualifications, and thematic knowledge sections.",
            objective_ids=sec_obj_ids,
            analytical_finding_ids=sec_finding_ids,
            calculation_ids=sec_calc_ids,
            paragraphs=paragraphs[: self.config.max_paragraphs_per_section],
            claim_ids=sec_claim_ids,
            evidence_ids=sec_ev_ids,
        )

    def _generate_quantitative_analysis_section(
        self,
        knowledge: SynthesizedKnowledge,
        passages: Dict[str, EvidencePassage],
    ) -> Optional[ReportSection]:
        """Render reproducible deterministic calculations with explicit formulas, inputs, units, and assumptions."""
        calcs: List[CalculationRecord] = list(getattr(knowledge, "calculations", ()) or ())
        if not calcs:
            return None

        paragraphs: List[ReportParagraph] = []
        sec_claim_ids: List[str] = []
        sec_ev_ids: List[str] = []
        sec_calc_ids: List[str] = []

        for calc in calcs[:8]:
            valid_eids = [eid for eid in calc.evidence_ids if eid in passages or not passages]
            first_cid = calc.claim_ids[0] if calc.claim_ids else ""
            cnums = sorted(
                {
                    self.citation_renderer.register_evidence(
                        evidence_id=eid,
                        claim_id=first_cid,
                        passage=passages.get(eid),
                        claim_text=calc.formula,
                    )
                    for eid in valid_eids
                }
            )
            marker = self.citation_renderer.format_inline_marker(cnums) if cnums else ""
            in_str = ", ".join(
                f"{inp.name}={inp.value} {inp.unit}".strip() for inp in calc.inputs[:5]
            )
            out_str = (
                ", ".join(f"{k}={v}" for k, v in calc.output_values.items())
                if calc.output_values
                else f"{calc.output_value} {calc.output_unit}".strip()
            )
            assump_str = f" Assumptions: {'; '.join(calc.assumptions[:2])}." if calc.assumptions else ""
            lim_str = f" Caveats: {'; '.join(calc.limitations[:2])}." if calc.limitations else ""
            cond_tag = " [Conditional]" if calc.is_conditional else ""
            text = NativeCitationRenderer.deduplicate_inline_markers(
                f"**{calc.metric_name or calc.operation}{cond_tag}**: Computed `{calc.formula}` using "
                f"inputs [{in_str}] -> **{out_str}** ({calc.rounding}).{assump_str}{lim_str} {marker}".strip()
            )
            paragraphs.append(
                ReportParagraph(
                    text=text,
                    claim_ids=list(calc.claim_ids),
                    evidence_ids=valid_eids,
                    citation_numbers=cnums,
                    calculation_ids=[calc.calculation_id],
                    paragraph_type="finding",
                )
            )
            sec_claim_ids.extend(cid for cid in calc.claim_ids if cid not in sec_claim_ids)
            sec_ev_ids.extend(eid for eid in valid_eids if eid not in sec_ev_ids)
            sec_calc_ids.append(calc.calculation_id)

        if not paragraphs:
            return None

        return ReportSection(
            title="Quantitative & Deterministic Analysis",
            level=2,
            section_type="quantitative_analysis",
            purpose="Reproducible deterministic computations derived from extracted numeric evidence.",
            calculation_ids=sec_calc_ids,
            paragraphs=paragraphs,
            claim_ids=sec_claim_ids,
            evidence_ids=sec_ev_ids,
        )

    def _generate_comparative_synthesis_section(
        self,
        knowledge: SynthesizedKnowledge,
        passages: Dict[str, EvidencePassage],
        plan: Optional[ResearchPlan] = None,
    ) -> Optional[ReportSection]:
        """Build criterion-level comparative analysis across 2, 3, or N entities with comparability safeguards."""
        plan_intent = getattr(plan, "intent", None) if plan is not None else None
        entities, intent_criteria = extract_comparison_entities_and_criteria(
            objective=(plan.topic if plan else "") or knowledge.research_objective,
            plan=plan,
            intent=plan_intent,
            claims=knowledge.claims,
        )
        if len(entities) < 2 or not knowledge.claims:
            return None

        comp_findings = [
            f
            for f in (getattr(knowledge, "analytical_findings", ()) or ())
            if f.epistemic_category == "comparative_finding"
        ]
        raw_dims: List[str] = []
        if plan is not None and isinstance(getattr(plan, "metadata", None), dict):
            raw_dims = [
                str(d).strip()
                for d in (plan.metadata.get("domain_detected_dimensions") or [])
                if str(d).strip()
            ]
        if not raw_dims and plan_intent is not None and plan_intent.comparison_criteria:
            raw_dims = [c.text.strip() for c in plan_intent.comparison_criteria if c.text.strip()]
        if not raw_dims and comp_findings and comp_findings[0].comparison_matrix:
            raw_dims = [row.criterion for row in comp_findings[0].comparison_matrix]
        if not raw_dims:
            return None

        entity_tokens: List[Tuple[str, Set[str]]] = []
        for ent in entities:
            toks = {t for t in re.findall(r"[a-z0-9]+", ent.lower()) if len(t) >= 2 and not t[0].isdigit()}
            if not toks:
                toks = {t for t in re.findall(r"[a-z0-9]+", ent.lower()) if len(t) >= 2}
            entity_tokens.append((ent, toks))

        def _claim_matches_entity(c: AtomicClaim, e_toks: Set[str]) -> bool:
            # Prefer explicit mention in claim_text; fall back to originating source title/filename
            claim_low = (c.claim_text or "").lower()
            if any(re.search(rf"\b{re.escape(t)}\b", claim_low) for t in e_toks):
                return True
            src_blob = f"{(c.metadata or {}).get('source_title', '')}".lower()
            for eid in (c.supporting_evidence_ids or c.evidence_ids):
                p = passages.get(eid)
                if p is not None:
                    orig_fn = (p.source.provenance_metadata or {}).get("original_filename", "")
                    src_blob += f" {p.source.title or ''} {orig_fn}".lower()
            return any(re.search(rf"\b{re.escape(t)}\b", src_blob) for t in e_toks)

        paragraphs: List[ReportParagraph] = []
        sec_claim_ids: List[str] = []
        sec_ev_ids: List[str] = []
        used_claim_ids: Set[str] = set()
        used_claim_dims: Dict[str, str] = {}

        eligible_claims = [
            c for c in knowledge.claims
            if c.validation_status
            not in (
                ClaimValidationStatus.UNSUPPORTED,
                ClaimValidationStatus.INSUFFICIENT_EVIDENCE,
                ClaimValidationStatus.UNASSESSED,
            )
            and not is_index_or_toc_noise(c.claim_text or "")
        ]
        insufficient_claims = [
            c for c in knowledge.claims
            if c.validation_status in (
                ClaimValidationStatus.INSUFFICIENT_EVIDENCE,
                ClaimValidationStatus.UNASSESSED,
            )
            and not is_index_or_toc_noise(c.claim_text or "")
        ]
        has_tx_isolation_claims = any(
            has_transaction_isolation_concept(c.claim_text) for c in knowledge.claims
        )

        for dim_name in raw_dims:
            is_sec_tenant = is_security_tenant_criterion(dim_name)
            direct_toks, concept_phrases = self._criterion_concept_patterns(dim_name)
            scored_claims: List[Tuple[int, int, AtomicClaim]] = []
            for c in eligible_claims:
                c_score, c_concepts = self._score_claim_with_concepts(c, direct_toks, concept_phrases, dim_name=dim_name)
                if c_score >= 2:
                    scored_claims.append((c_score, c_concepts, c))

            entity_chunks: List[str] = []
            pair_claims: List[AtomicClaim] = []
            pair_ev_ids: List[str] = []
            pair_cnums: List[int] = []
            has_grounded_pair = False
            missing_or_insuff_entity = False

            for ent_label, e_toks in entity_tokens:
                other_toks: Set[str] = set()
                for ol, ot in entity_tokens:
                    if ol != ent_label:
                        other_toks.update(ot)
                ent_candidates = [
                    (c_score, c_concepts, c)
                    for c_score, c_concepts, c in scored_claims
                    if _claim_matches_entity(c, e_toks)
                ]
                # Separate unused criterion-specific claims from already-paired claims
                fresh_cands = [(sc, chits, c) for sc, chits, c in ent_candidates if c.claim_id not in used_claim_ids]
                # Permit reuse ONLY when zero fresh criterion-relevant claims exist, sc >= 4,
                # and the claim independently satisfies >= 2 distinct concept hits of the target criterion.
                reusable_cands = [
                    (sc, chits, c)
                    for sc, chits, c in ent_candidates
                    if c.claim_id in used_claim_ids and sc >= 4 and chits >= 2
                ]
                pool = fresh_cands if fresh_cands else reusable_cands

                pool.sort(
                    key=lambda item: (
                        item[0],
                        item[1],
                        0 if _claim_matches_entity(item[2], other_toks) else 1,
                        1 if item[2].validation_status == ClaimValidationStatus.SUPPORTED else 0,
                        self._claim_relevance_metrics(item[2], passages)[1],
                    ),
                    reverse=True,
                )
                chosen = pool[0][2] if pool else None
                if chosen is not None:
                    has_grounded_pair = True
                    used_claim_ids.add(chosen.claim_id)
                    used_claim_dims.setdefault(chosen.claim_id, dim_name)
                    target_eids = self._filter_substantiating_evidence_ids(chosen, passages)
                    cnums: List[int] = []
                    seen_works: Set[str] = set()
                    for eid in target_eids:
                        p_obj = passages.get(eid)
                        if p_obj is not None:
                            wkey = canonical_work_identity_key(p_obj.source)
                            if wkey in seen_works and len(cnums) >= 1:
                                continue
                            seen_works.add(wkey)
                        cnum = self.citation_renderer.register_evidence(
                            evidence_id=eid,
                            claim_id=chosen.claim_id,
                            passage=p_obj,
                            source_metadata=chosen.metadata,
                            claim_text=chosen.claim_text,
                        )
                        if cnum not in cnums:
                            cnums.append(cnum)
                        if eid not in pair_ev_ids:
                            pair_ev_ids.append(eid)
                        if cnum not in pair_cnums:
                            pair_cnums.append(cnum)
                    if chosen not in pair_claims:
                        pair_claims.append(chosen)
                    marker = self.citation_renderer.format_inline_marker(cnums) if cnums else ""
                    snippet = chosen.claim_text.rstrip(".")
                    if len(snippet) > 190:
                        snippet = snippet[:187].rsplit(" ", 1)[0] + "..."
                    status_tag = self._effective_claim_status(chosen)
                    entity_chunks.append(f"{ent_label} ({status_tag}): {snippet} {marker}".strip())
                else:
                    missing_or_insuff_entity = True
                    has_insuff = any(
                        self._score_claim_for_criterion(c, direct_toks, concept_phrases, dim_name=dim_name) >= 2
                        and _claim_matches_entity(c, e_toks)
                        for c in insufficient_claims
                    )
                    if has_insuff:
                        entity_chunks.append(
                            f"{ent_label} (insufficient_evidence): No criterion-specific verified evidence retrieved for this dimension; "
                            f"retrieved evidence was insufficient to substantiate this capability "
                            f"(not documented as verified in available evidence; absence of sufficient evidence does not mean the feature does not exist)."
                        )
                    else:
                        entity_chunks.append(
                            f"{ent_label} (missing_evidence): No criterion-specific verified evidence retrieved for this dimension; "
                            f"available documents do not establish this capability "
                            f"(not documented in available evidence; absence of retrieved evidence does not mean the feature does not exist)."
                        )

            if not has_grounded_pair and not entity_chunks:
                continue

            para_text = f"**{dim_name}**: " + " | ".join(entity_chunks)
            if is_sec_tenant and missing_or_insuff_entity and has_tx_isolation_claims:
                para_text += (
                    " Note: Transaction isolation levels (e.g., MVCC, locking, READ COMMITTED, REPEATABLE READ, SERIALIZABLE) "
                    "do not by themselves establish application authorization, RBAC/RLS, or multi-tenant data isolation."
                )
            paragraphs.append(
                ReportParagraph(
                    text=para_text,
                    claim_ids=[c.claim_id for c in pair_claims],
                    evidence_ids=pair_ev_ids,
                    citation_numbers=sorted(list(set(pair_cnums))),
                    paragraph_type="body" if has_grounded_pair else "limitation",
                )
            )
            sec_claim_ids.extend(c.claim_id for c in pair_claims if c.claim_id not in sec_claim_ids)
            sec_ev_ids.extend(pair_ev_ids)

        if not paragraphs:
            return None

        # Append structured multi-entity Markdown comparison matrix & comparability note when >=2 criteria or 3+ entities
        if comp_findings and comp_findings[0].comparison_matrix and len(paragraphs) < self.config.max_paragraphs_per_section:
            cf = comp_findings[0]
            header = "| Criterion | " + " | ".join(entities) + " |"
            sep = "|---|" + "|".join(["---"] * len(entities)) + "|"
            rows_md = [header, sep]
            for row in cf.comparison_matrix[:8]:
                cells_md: List[str] = []
                for ent in entities:
                    c_info = row.cells.get(ent) or {}
                    st = c_info.get("status", "missing_evidence")
                    val_sum = str(c_info.get("value_summary") or "Not observed in retrieved sources").replace("|", "/").replace("\n", " ")
                    if len(val_sum) > 120:
                        val_sum = val_sum[:117] + "..."
                    cells_md.append(f"[{st}] {val_sum}")
                rows_md.append(f"| {row.criterion} | " + " | ".join(cells_md) + " |")
            if cf.scope_differences:
                rows_md.append("\nComparability conditions: " + "; ".join(cf.scope_differences[:4]) + ".")
            paragraphs.append(
                ReportParagraph(
                    text="\n".join(rows_md),
                    claim_ids=[],
                    evidence_ids=[],
                    citation_numbers=[],
                    analytical_finding_ids=[cf.finding_id],
                    paragraph_type="body",
                )
            )

        sec_title = (
            f"Criterion-Level Comparative Synthesis ({entities[0]} vs. {entities[1]})"
            if len(entities) == 2
            else f"Multi-Entity Comparative Synthesis ({', '.join(entities)})"
        )
        return ReportSection(
            title=sec_title,
            level=2,
            section_type="comparative_synthesis",
            purpose=f"Structured criterion-by-criterion evaluation across {len(entities)} entities.",
            analytical_finding_ids=[cf.finding_id for cf in comp_findings],
            paragraphs=paragraphs,
            claim_ids=sec_claim_ids,
            evidence_ids=sorted(list(set(sec_ev_ids))),
        )

    def _generate_perspective_sections(
        self,
        knowledge: SynthesizedKnowledge,
        passages: Dict[str, EvidencePassage],
        plan: Optional[ResearchPlan] = None,
        emitted_claim_ids: Optional[set] = None,
        emitted_text_keys: Optional[set] = None,
        emitted_claims: Optional[List[AtomicClaim]] = None,
    ) -> List[ReportSection]:
        """Construct balanced multi-perspective sections across all discovered stances."""
        by_stance: Dict[EpistemicStance, List[AtomicClaim]] = defaultdict(list)
        all_stances: Set[EpistemicStance] = set()
        for c in knowledge.claims:
            if c.perspective_stance is not None:
                by_stance[c.perspective_stance].append(c)
                all_stances.add(c.perspective_stance)
            for co_s in (c.metadata or {}).get("co_observed_stances", []):
                for member in EpistemicStance:
                    if member.value == str(co_s).strip().lower():
                        all_stances.add(member)
                        if c not in by_stance[member]:
                            by_stance[member].append(c)

        if plan is not None and plan.tasks:
            for t in plan.tasks:
                if t.perspective_stance is not None:
                    all_stances.add(t.perspective_stance)
        for p in passages.values():
            if p.perspective_stance is not None:
                all_stances.add(p.perspective_stance)

        seen_ids = set(emitted_claim_ids or ())
        seen_keys = set(emitted_text_keys or ())
        seen_claims = list(emitted_claims or ())
        sections: List[ReportSection] = []
        for stance in sorted(all_stances, key=lambda s: s.value):
            stance_claims = by_stance.get(stance, [])
            paragraphs: List[ReportParagraph] = []
            s_claim_ids: List[str] = []
            s_ev_ids: List[str] = []
            shared_claims: List[AtomicClaim] = []

            for c in stance_claims:
                eff_status = self._effective_claim_status(c)
                norm_key = self._claim_norm_key(c.claim_text)
                is_already_emitted = (
                    c.claim_id in seen_ids
                    or (norm_key and norm_key in seen_keys)
                    or any(claims_are_near_duplicates(c, prev) for prev in seen_claims)
                )
                if is_already_emitted:
                    shared_claims.append(c)
                    continue
                if eff_status not in ("supported", "partially_supported"):
                    # Contested/contradicted/insufficient/unverifiable claims belong in their dedicated sections.
                    shared_claims.append(c)
                    continue
                seen_ids.add(c.claim_id)
                if norm_key:
                    seen_keys.add(norm_key)
                seen_claims.append(c)
                p_text, p_ev_ids, p_cnums = self._format_claim_paragraph(c, passages, qualify_partial=True)
                paragraphs.append(
                    ReportParagraph(
                        text=p_text,
                        claim_ids=[c.claim_id],
                        evidence_ids=p_ev_ids,
                        citation_numbers=p_cnums,
                        paragraph_type="body",
                    )
                )
                s_claim_ids.append(c.claim_id)
                s_ev_ids.extend(p_ev_ids)

            if shared_claims and not paragraphs:
                # Concise non-repetitive stance synthesis without repeating claims verbatim or attaching arbitrary citations
                sup_n = sum(1 for c in shared_claims if self._effective_claim_status(c) == "supported")
                part_n = sum(1 for c in shared_claims if self._effective_claim_status(c) == "partially_supported")
                cont_n = sum(1 for c in shared_claims if self._effective_claim_status(c) in ("contested", "contradicted"))
                unsup_n = sum(
                    1
                    for c in shared_claims
                    if self._effective_claim_status(c) in ("unsupported", "insufficient_evidence", "unverifiable")
                )
                distinct_topics: List[str] = []
                for c in shared_claims:
                    t = summarize_topic_label((c.topic or "").strip(), max_chars=75) if (c.topic or "").strip() else ""
                    if t and t not in distinct_topics:
                        distinct_topics.append(t)
                    if len(distinct_topics) >= 3:
                        break
                topics_str = ", ".join(distinct_topics) if distinct_topics else "core evaluated dimensions"
                rep_claim_ids: List[str] = [c.claim_id for c in shared_claims[:12]]
                summary_text = (
                    f"From the {stance.value} epistemic perspective, {sup_n} supported, {part_n} partially supported, "
                    f"{cont_n} contested, and {unsup_n} unverified/insufficient assertion(s) concerning {topics_str} "
                    f"are covered in the corresponding primary findings, comparative, or deficit sections."
                )
                paragraphs.append(
                    ReportParagraph(
                        text=summary_text,
                        claim_ids=rep_claim_ids,
                        evidence_ids=[],
                        citation_numbers=[],
                        paragraph_type="body",
                    )
                )
                s_claim_ids.extend(cid for cid in rep_claim_ids if cid not in s_claim_ids)
            elif not paragraphs and stance_claims == [] and any(
                t.perspective_stance == stance for t in (plan.tasks if plan else [])
            ):
                # Explicitly report zero-claim stance limitation without fabricating findings
                paragraphs.append(
                    ReportParagraph(
                        text=(
                            f"The {stance.value} epistemic perspective was investigated during planning, but retrieved evidence "
                            f"passages did not yield distinct verified atomic claims uniquely attributable to this stance."
                        ),
                        claim_ids=[],
                        evidence_ids=[],
                        citation_numbers=[],
                        paragraph_type="limitation",
                    )
                )

            if paragraphs:
                sections.append(
                    ReportSection(
                        title=f"{stance.value.capitalize()} Perspective Analysis",
                        level=2,
                        section_type="perspective_analysis",
                        paragraphs=paragraphs,
                        claim_ids=s_claim_ids,
                        evidence_ids=sorted(list(set(s_ev_ids))),
                        perspective_stance=stance,
                    )
                )

        return sections

    def _generate_contested_section(
        self,
        knowledge: SynthesizedKnowledge,
        passages: Dict[str, EvidencePassage],
    ) -> Optional[ReportSection]:
        """Construct the Contested Findings & Methodological Disagreements section."""
        contested_claims = [
            c
            for c in knowledge.claims
            if self._effective_claim_status(c) in ("contested", "contradicted")
        ]
        if not contested_claims:
            return None

        paragraphs: List[ReportParagraph] = []
        s_claim_ids: List[str] = []
        s_ev_ids: List[str] = []
        uncertainties: List[str] = []

        for c in contested_claims:
            sup_ids = self._filter_substantiating_evidence_ids(c, passages)
            opp_ids = list(dict.fromkeys(eid for eid in c.opposing_evidence_ids if eid))
            # Register supporting citations
            sup_cnums = [
                self.citation_renderer.register_evidence(
                    evidence_id=eid,
                    claim_id=c.claim_id,
                    passage=passages.get(eid),
                    source_metadata=c.metadata,
                    claim_text=c.claim_text,
                )
                for eid in sup_ids
            ]
            # Register opposing citations
            opp_cnums = [
                self.citation_renderer.register_evidence(
                    evidence_id=eid,
                    claim_id=c.claim_id,
                    passage=passages.get(eid),
                    source_metadata=c.metadata,
                    claim_text=c.claim_text,
                )
                for eid in opp_ids
            ]

            sup_marker = self.citation_renderer.format_inline_marker(sup_cnums)
            opp_marker = self.citation_renderer.format_inline_marker(opp_cnums)
            sup_clause = f" {sup_marker}" if sup_marker else ""
            opp_clause = f" {opp_marker}" if opp_marker else ""
            topic_lbl = summarize_topic_label(c.topic or "", max_chars=70) or "Evaluated Topic"

            if opp_ids:
                conflict_sentence = (
                    f"However, conflicting evidence was identified challenging this finding{opp_clause}. "
                    f"Due to direct empirical opposition, this finding carries elevated uncertainty "
                    f"({c.uncertainty:.2f}) and cannot be resolved into an artificial consensus without further targeted studies."
                )
            else:
                conflict_sentence = (
                    f"Verification flagged direct contradiction or inconsistency in source evidence "
                    f"(uncertainty {c.uncertainty:.2f}); both positions require careful validation rather than one-sided adoption."
                )

            # Surface observable scope/condition/methodology differences from Phase 04 contradiction analysis
            scope_note = ""
            for af in (getattr(knowledge, "analytical_findings", ()) or ()):
                if af.epistemic_category == "unresolved_disagreement" and (
                    c.claim_id in af.supporting_claim_ids or (c.topic and c.topic.lower() in af.title.lower())
                ):
                    if af.scope_differences:
                        scope_note = " Observable scope/condition differences: " + "; ".join(af.scope_differences[:3]) + "."
                    elif af.conditions:
                        scope_note = " Contextual factors requiring verification: " + "; ".join(af.conditions[:2]) + "."
                    break

            claim_clean = c.claim_text.strip().rstrip(".")
            if sup_clause:
                assertion_lead = f"Contested Assertion ({topic_lbl}): {claim_clean}.{sup_clause}"
            else:
                assertion_lead = f"Contested Assertion ({topic_lbl}): {claim_clean}."
            text = NativeCitationRenderer.deduplicate_inline_markers(
                f"{assertion_lead} {conflict_sentence}{scope_note}"
            )

            all_ev_ids = list(dict.fromkeys(sup_ids + opp_ids))
            all_cnums = sorted(list(set(sup_cnums + opp_cnums)))

            paragraphs.append(
                ReportParagraph(
                    text=text,
                    claim_ids=[c.claim_id],
                    evidence_ids=all_ev_ids,
                    citation_numbers=all_cnums,
                    paragraph_type="contested",
                )
            )
            s_claim_ids.append(c.claim_id)
            s_ev_ids.extend(all_ev_ids)
            uncertainties.append(f"Contested evidence between {sup_ids} and {opp_ids}.")

        return ReportSection(
            title="Contested Findings & Methodological Disagreements",
            level=2,
            section_type="contested_findings",
            paragraphs=paragraphs,
            claim_ids=s_claim_ids,
            evidence_ids=sorted(list(set(s_ev_ids))),
            uncertainties=uncertainties,
        )

    def _generate_hypotheses_section(
        self,
        knowledge: SynthesizedKnowledge,
        passages: Dict[str, EvidencePassage],
    ) -> Optional[ReportSection]:
        """Construct the Hypotheses, Opinions & Interpretations section."""
        speculative_types = {ClaimType.HYPOTHESIS, ClaimType.OPINION, ClaimType.INTERPRETIVE}
        speculative_claims = [c for c in knowledge.claims if c.claim_type in speculative_types]
        if not speculative_claims:
            return None

        paragraphs: List[ReportParagraph] = []
        s_claim_ids: List[str] = []
        s_ev_ids: List[str] = []

        for c in speculative_claims:
            target_ev_ids = list(dict.fromkeys(c.evidence_ids)) if self._effective_claim_status(c) not in (
                "unsupported", "insufficient_evidence", "unverifiable"
            ) else []
            cnums = [
                self.citation_renderer.register_evidence(
                    evidence_id=eid,
                    claim_id=c.claim_id,
                    passage=passages.get(eid),
                    source_metadata=c.metadata,
                    claim_text=c.claim_text,
                )
                for eid in target_ev_ids
            ]
            cnums = sorted(list(set(cnums)))
            marker = self.citation_renderer.format_inline_marker(cnums) if cnums else ""
            marker_suffix = f" {marker}" if marker else ""
            prefix = "Working Hypothesis" if c.claim_type == ClaimType.HYPOTHESIS else "Practitioner Perspective"
            topic_lbl = summarize_topic_label(c.topic or "", max_chars=70) or "Interpretation"

            claim_clean = c.claim_text.strip().rstrip(".")
            hypo_lead = (
                f"{prefix} ({topic_lbl}): {claim_clean}.{marker_suffix}"
                if marker_suffix
                else f"{prefix} ({topic_lbl}): {claim_clean}."
            )
            text = NativeCitationRenderer.deduplicate_inline_markers(
                f"{hypo_lead} "
                f"[Note: This assertion represents a qualitative interpretation or theoretical hypothesis, "
                f"distinct from verified empirical trial data]."
            )
            paragraphs.append(
                ReportParagraph(
                    text=text,
                    claim_ids=[c.claim_id],
                    evidence_ids=target_ev_ids,
                    citation_numbers=cnums,
                    paragraph_type="hypothesis",
                )
            )
            s_claim_ids.append(c.claim_id)
            s_ev_ids.extend(target_ev_ids)

        return ReportSection(
            title="Hypotheses, Opinions & Interpretations",
            level=2,
            section_type="hypotheses",
            paragraphs=paragraphs,
            claim_ids=s_claim_ids,
            evidence_ids=sorted(list(set(s_ev_ids))),
            uncertainties=["Speculative assertions subject to ongoing experimental verification."],
        )

    def _generate_unsupported_section(
        self,
        knowledge: SynthesizedKnowledge,
        passages: Dict[str, EvidencePassage],
    ) -> Optional[ReportSection]:
        """Construct section documenting unsupported, insufficient-evidence, and unverifiable claims."""
        deficit_claims = [
            c
            for c in knowledge.claims
            if self._effective_claim_status(c) in ("unsupported", "insufficient_evidence", "unverifiable")
        ]
        if not deficit_claims:
            return None

        paragraphs: List[ReportParagraph] = []
        s_claim_ids: List[str] = []

        for c in deficit_claims:
            eff_st = self._effective_claim_status(c)
            topic_lbl = summarize_topic_label(c.topic or "", max_chars=70) or "Unverified Area"
            if eff_st == "unverifiable":
                text = (
                    f"Unverifiable Claim ({topic_lbl}): '{c.claim_text}'. "
                    f"Available passages could not verify this assertion against retrieved evidence; "
                    f"excluded from substantiated conclusions."
                )
            elif eff_st == "insufficient_evidence":
                text = (
                    f"Insufficient Evidence ({topic_lbl}): '{c.claim_text}'. "
                    f"Retrieved passages did not contain sufficient substantiating data "
                    f"(absence of sufficient evidence does not establish that the condition does not exist)."
                )
            else:
                text = (
                    f"Evidence Deficit ({topic_lbl}): '{c.claim_text}'. "
                    f"Retrieved passages did not contain sufficient substantiating data. "
                    f"This area represents an unverified information gap requiring dedicated empirical investigation."
                )
            paragraphs.append(
                ReportParagraph(
                    text=text,
                    claim_ids=[c.claim_id],
                    evidence_ids=[],
                    citation_numbers=[],
                    paragraph_type="limitation",
                )
            )
            s_claim_ids.append(c.claim_id)

        return ReportSection(
            title="Unsupported Areas & Evidence Deficits",
            level=2,
            section_type="unsupported_areas",
            paragraphs=paragraphs,
            claim_ids=s_claim_ids,
            evidence_ids=[],
        )

    def _generate_limitations_section(self, knowledge: SynthesizedKnowledge) -> ReportSection:
        """Construct deduplicated Research Limitations section."""
        paragraphs: List[ReportParagraph] = []
        seen_keys: Set[str] = set()
        for lim in knowledge.limitations:
            lim_clean = (lim or "").strip()
            lk = self._claim_norm_key(lim_clean)
            if not lim_clean or (lk and lk in seen_keys):
                continue
            if lk:
                seen_keys.add(lk)
            paragraphs.append(
                ReportParagraph(
                    text=f"- {lim_clean}",
                    claim_ids=[],
                    evidence_ids=[],
                    citation_numbers=[],
                    paragraph_type="limitation",
                )
            )

        return ReportSection(
            title="Research Limitations",
            level=2,
            section_type="limitations",
            paragraphs=paragraphs,
            claim_ids=[],
            evidence_ids=[],
        )

    def _generate_conclusion_section(
        self,
        knowledge: SynthesizedKnowledge,
        plan: Optional[ResearchPlan] = None,
        coverage_assessment: Optional[Any] = None,
    ) -> ReportSection:
        """Construct objective-aligned Conclusion & Open Questions strictly grounded in verified/qualified findings."""
        supported = [c for c in knowledge.claims if self._effective_claim_status(c) == "supported"]
        partial = [c for c in knowledge.claims if self._effective_claim_status(c) == "partially_supported"]
        contested = [c for c in knowledge.claims if self._effective_claim_status(c) in ("contested", "contradicted")]
        unverified = [
            c
            for c in knowledge.claims
            if self._effective_claim_status(c) in ("unsupported", "insufficient_evidence", "unverifiable")
        ]

        seen_q: Set[str] = set()
        deduped_questions: List[str] = []
        for q in knowledge.unresolved_questions:
            qk = self._claim_norm_key(q)
            if q and qk not in seen_q:
                seen_q.add(qk)
                deduped_questions.append(q)
            if len(deduped_questions) >= 5:
                break

        q_lines = [f"- {q}" for q in deduped_questions]
        q_str = "\n".join(q_lines) if q_lines else "- No critical unresolved questions identified."

        objective_label = summarize_topic_label(knowledge.research_objective)
        if supported:
            basis_line = (
                f"Evidence synthesis substantiated {len(supported)} corroborated finding(s)"
                + (f" alongside {len(partial)} partially supported finding(s)." if partial else ".")
            )
        elif partial:
            basis_line = (
                f"Retrieved evidence provided preliminary or single-source support for {len(partial)} finding(s), "
                f"without independent multi-source corroboration."
            )
        else:
            basis_line = (
                "Retrieved evidence was insufficient to establish corroborated factual conclusions for this topic."
            )

        caution_parts: List[str] = []
        if contested:
            caution_parts.append(f"{len(contested)} contested area(s) remain unresolved due to conflicting evidence")
        if unverified:
            caution_parts.append(
                f"{len(unverified)} assertion(s) remain unverified or lack sufficient evidence and are excluded from conclusions"
            )
        proc_state = (knowledge.synthesis_metadata or {}).get("evidence_processing") or {}
        if isinstance(proc_state, dict) and (proc_state.get("incomplete_processing") or proc_state.get("deferred_ids")):
            caution_parts.append("deferred acquired passages remain unanalyzed due to execution budget limits")
        caution_line = (" " + "; ".join(caution_parts).capitalize() + ".") if caution_parts else ""

        # Objective sufficiency summary (when CoverageAssessmentSummary available)
        obj_line = ""
        if coverage_assessment is not None and getattr(coverage_assessment, "objective_sufficiency", None):
            suff = getattr(coverage_assessment, "objective_sufficiency", {})
            if isinstance(suff, dict) and suff:
                summary_items = [f"{k}: {v}" for k, v in list(suff.items())[:5]]
                obj_line = " Objective sufficiency status — " + "; ".join(summary_items) + "."

        # Conditional recommendations ONLY when explicitly requested in intent / analytical strategy
        meta = knowledge.synthesis_metadata or {}
        strategy = meta.get("analytical_strategy") or {}
        rec_line = ""
        if isinstance(strategy, dict) and strategy.get("recommendation_requested") and (supported or partial):
            rec_line = (
                " Conditional Guidance: Decisions based on these findings should be scoped strictly to the tested "
                "conditions and verified criteria summarized above, pending resolution of remaining evidence gaps."
            )

        text = (
            f"In summary, research on '{objective_label}' demonstrates an overall evidential "
            f"confidence of {knowledge.overall_confidence:.2f}. {basis_line}{caution_line}{obj_line}{rec_line} "
            f"To advance understanding and resolve highlighted discrepancies, the following priority "
            f"investigative questions should guide subsequent research phases:\n{q_str}"
        )
        return ReportSection(
            title="Conclusion & Open Questions",
            level=2,
            section_type="conclusion",
            purpose="Answer primary research objectives proportionally with transparent uncertainty and unresolved questions.",
            paragraphs=[
                ReportParagraph(
                    text=text,
                    claim_ids=[],
                    evidence_ids=[],
                    citation_numbers=[],
                    paragraph_type="body",
                )
            ],
            claim_ids=[],
            evidence_ids=[],
        )

    def compose_sections_with_provider(
        self,
        *,
        knowledge: SynthesizedKnowledge,
        passages: Dict[str, EvidencePassage],
        sections: List[ReportSection],
        provider: Any,
        outline: Optional[ReportOutline] = None,
        cancellation_token: Optional[Callable[[], bool]] = None,
    ) -> Tuple[List[ReportSection], bool]:
        """Coherently refine analytical body prose using bounded context and strict ID verification.

        Returns ``(updated_sections, provider_applied)``. Preserves deterministic baseline
        whenever the provider fails, is denied by resource controls, returns invalid JSON,
        fabricates inline ``[n]`` markers, or references unknown claim/evidence IDs.
        """
        if provider is None or not sections:
            return sections, False
        if not (hasattr(provider, "generate_text") or hasattr(provider, "generate")):
            return sections, False
        if cancellation_token is not None and cancellation_token():
            return sections, False

        target_types = {"analytical_synthesis", "comparative_synthesis", "perspective_analysis"}
        target_indices = [idx for idx, s in enumerate(sections) if s.section_type in target_types and s.paragraphs]
        if not target_indices:
            return sections, False

        known_claim_ids = {c.claim_id for c in knowledge.claims}
        known_ev_ids = set(passages.keys()) | {
            eid
            for c in knowledge.claims
            for eid in (*c.evidence_ids, *c.supporting_evidence_ids, *c.opposing_evidence_ids)
        }
        glossary = outline.terminology_glossary if outline is not None else {}

        # Batch at most 2 bounded LLM requests across analytical sections (resource governance)
        batches: List[List[int]] = [target_indices[:3]]
        if len(target_indices) > 3:
            batches.append(target_indices[3:6])

        updated_sections = list(sections)
        any_applied = False
        budget = getattr(provider, "budget", None)

        for batch in batches:
            if cancellation_token is not None and cancellation_token():
                break
            batch_contexts: List[Dict[str, Any]] = []
            for idx in batch:
                sec = updated_sections[idx]
                spec = {
                    "section_id": sec.section_id,
                    "title": sec.title,
                    "purpose": sec.purpose,
                    "analytical_finding_ids": sec.analytical_finding_ids,
                    "calculation_ids": sec.calculation_ids,
                    "claim_ids": sec.claim_ids,
                    "evidence_ids": sec.evidence_ids,
                    "limitations": sec.uncertainties,
                }
                batch_contexts.append(
                    assemble_section_writing_context(
                        section_spec=spec,
                        knowledge=knowledge,
                        passage_map=passages,
                        terminology_glossary=glossary,
                    )
                )

            prompt = (
                "Write cohesive, analytical prose paragraphs for each section using ONLY facts, conditions, "
                "and calculations present in the section contexts below.\n"
                "STRICT GROUNDING RULES:\n"
                "- NEVER invent facts, numbers, units, or URLs absent from context.\n"
                "- NEVER write bracketed citation numbers like [1] in text; return valid cited_evidence_ids instead.\n"
                "- Only cite claim_ids and evidence_ids that appear in the supplied context.\n"
                "- Return ONLY JSON: {\"sections\": [{\"section_id\": \"...\", \"paragraphs\": [{\"text\": \"...\", \"cited_claim_ids\": [...], \"cited_evidence_ids\": [...]}]}]}.\n\n"
                f"SECTIONS_CONTEXT:\n{json.dumps(batch_contexts, ensure_ascii=False)}"
            )
            try:
                gen_fn = getattr(provider, "generate_text", None) or getattr(provider, "generate")
                if budget is not None and hasattr(budget, "stage_scope"):
                    with budget.stage_scope("mandatory_finalization"):
                        raw = gen_fn(prompt=prompt, temperature=0.1, max_tokens=1100)
                else:
                    raw = gen_fn(prompt=prompt, temperature=0.1, max_tokens=1100)
            except Exception as exc:
                logger.info("Section composition provider skipped/degraded (%s); keeping deterministic sections.", exc)
                continue

            if not isinstance(raw, str) or not raw.strip():
                continue
            try:
                cleaned = re.sub(r"^```json\s*|\s*```$", "", raw.strip(), flags=re.IGNORECASE | re.MULTILINE)
                parsed = json.loads(cleaned)
            except Exception:
                continue

            sec_list = parsed.get("sections") if isinstance(parsed, dict) else None
            if not isinstance(sec_list, list):
                continue

            by_sid = {str(item.get("section_id") or ""): item for item in sec_list if isinstance(item, dict)}
            for idx in batch:
                orig_sec = updated_sections[idx]
                item = by_sid.get(orig_sec.section_id)
                if not item or not isinstance(item.get("paragraphs"), list):
                    continue
                new_paras: List[ReportParagraph] = []
                valid_section_cids: List[str] = []
                valid_section_eids: List[str] = []
                orig_had_ev = bool(orig_sec.evidence_ids)
                for p_raw in item["paragraphs"][: self.config.max_paragraphs_per_section]:
                    if not isinstance(p_raw, dict):
                        continue
                    txt = str(p_raw.get("text") or "").strip()
                    # Reject fabricated inline bracket numbers directly written by LLM
                    if not txt or len(txt) < 20 or re.search(r"\[\d+\]", txt):
                        continue
                    cids = [str(x) for x in (p_raw.get("cited_claim_ids") or []) if str(x) in known_claim_ids]
                    eids = [str(x) for x in (p_raw.get("cited_evidence_ids") or []) if str(x) in known_ev_ids]
                    if orig_had_ev and not eids:
                        continue
                    cnums = sorted(
                        {
                            self.citation_renderer.register_evidence(
                                evidence_id=eid,
                                claim_id=cids[0] if cids else "",
                                passage=passages.get(eid),
                                claim_text=txt,
                            )
                            for eid in eids
                        }
                    )
                    marker = self.citation_renderer.format_inline_marker(cnums) if cnums else ""
                    rendered_txt = NativeCitationRenderer.deduplicate_inline_markers(f"{txt} {marker}".strip())
                    new_paras.append(
                        ReportParagraph(
                            text=rendered_txt,
                            claim_ids=cids,
                            evidence_ids=eids,
                            citation_numbers=cnums,
                            analytical_finding_ids=orig_sec.analytical_finding_ids,
                            calculation_ids=orig_sec.calculation_ids,
                            paragraph_type="finding",
                        )
                    )
                    valid_section_cids.extend(c for c in cids if c not in valid_section_cids)
                    valid_section_eids.extend(e for e in eids if e not in valid_section_eids)

                # Preserve comparison table paragraph if comparative section originally had one
                if orig_sec.section_type == "comparative_synthesis" and new_paras:
                    for op in orig_sec.paragraphs:
                        if op.text.lstrip().startswith("| Criterion |"):
                            new_paras.append(op)
                            break

                if new_paras:
                    updated_sections[idx] = orig_sec.model_copy(
                        update={
                            "paragraphs": new_paras,
                            "claim_ids": list(dict.fromkeys([*orig_sec.claim_ids, *valid_section_cids])),
                            "evidence_ids": list(dict.fromkeys([*orig_sec.evidence_ids, *valid_section_eids])),
                        }
                    )
                    any_applied = True

        return updated_sections, any_applied

    def generate_coverage_gaps_section(
        self,
        coverage_summary: Any,
        knowledge: Optional[SynthesizedKnowledge] = None,
    ) -> Optional[ReportSection]:
        """Construct explicit Criteria Coverage & Evidence Gaps section for the report body."""
        dimensions = list(getattr(coverage_summary, "dimensions", []) or [])
        gaps = list(getattr(coverage_summary, "gaps", []) or [])
        if not dimensions and not gaps:
            return None

        sufficient: List[str] = []
        partial: List[str] = []
        insufficient: List[str] = []

        for dim in dimensions:
            status_val = dim.status.value if hasattr(dim.status, "value") else str(dim.status)
            indep = int(getattr(dim, "independent_sources_count", 0) or 0)
            raw_ev_cnt = getattr(dim, "total_evidence_count", None)
            if raw_ev_cnt is None:
                raw_ev_cnt = getattr(dim, "evidence_count", None)
            if raw_ev_cnt is None:
                raw_ev_cnt = len(getattr(dim, "evidence_mappings", []) or [])
            ev_cnt = int(raw_ev_cnt or 0)
            entry = f"{dim.name} ({ev_cnt} passage(s), {indep} independent source(s))"
            if status_val == "investigated":
                sufficient.append(entry)
            elif status_val in ("partially_investigated", "unresolved"):
                detail = "active disagreement" if status_val == "unresolved" else "limited independent corroboration"
                partial.append(f"{entry} — {detail}")
            else:
                insufficient.append(
                    f"{dim.name} — selected project documents did not provide sufficient evidence ({status_val.replace('_', ' ')})"
                )

        paragraphs: List[ReportParagraph] = []
        summary_lines: List[str] = []
        if sufficient:
            summary_lines.append("Sufficiently evidenced criteria: " + "; ".join(sufficient) + ".")
        if partial:
            summary_lines.append("Partially evidenced criteria: " + "; ".join(partial) + ".")
        if insufficient:
            summary_lines.append("Insufficient or missing evidence criteria: " + "; ".join(insufficient) + ".")

        if summary_lines:
            paragraphs.append(
                ReportParagraph(
                    text="\n".join(summary_lines),
                    claim_ids=[],
                    evidence_ids=[],
                    citation_numbers=[],
                    paragraph_type="limitation" if (insufficient or gaps) else "body",
                )
            )

        for gap in gaps[:6]:
            gap_desc = (getattr(gap, "description", "") or "").strip()
            gap_line = f"- Evidence Gap [{gap.severity.value if hasattr(gap.severity, 'value') else gap.severity}]: {gap.title}."
            if gap_desc:
                gap_line += f" {gap_desc}"
            paragraphs.append(
                ReportParagraph(
                    text=gap_line,
                    claim_ids=[],
                    evidence_ids=[],
                    citation_numbers=[],
                    paragraph_type="limitation",
                )
            )

        if not paragraphs:
            return None

        return ReportSection(
            title="Evaluation Criteria Coverage & Evidence Gaps",
            level=2,
            section_type="evidence_gaps",
            paragraphs=paragraphs,
            claim_ids=[],
            evidence_ids=[],
        )

    # -----------------------------------------------------------------------
    # Helper Formatting
    # -----------------------------------------------------------------------

    def _format_claim_paragraph(
        self,
        claim: AtomicClaim,
        passages: Dict[str, EvidencePassage],
        qualify_partial: bool = False,
    ) -> Tuple[str, List[str], List[int]]:
        """Format an individual claim into an evidence-grounded paragraph with citation markers."""
        target_ev_ids = self._filter_substantiating_evidence_ids(claim, passages)
        citation_numbers: List[int] = []

        for eid in target_ev_ids:
            num = self.citation_renderer.register_evidence(
                evidence_id=eid,
                claim_id=claim.claim_id,
                passage=passages.get(eid),
                source_metadata=claim.metadata,
                claim_text=claim.claim_text,
            )
            if num not in citation_numbers:
                citation_numbers.append(num)

        citation_numbers.sort()
        marker = self.citation_renderer.format_inline_marker(citation_numbers) if citation_numbers else ""
        eff_st = self._effective_claim_status(claim)
        claim_body = claim.claim_text.strip()
        if qualify_partial and eff_st == "partially_supported":
            claim_body = f"{claim_body} *(partially supported — single-source or preliminary evidence)*"
        text = NativeCitationRenderer.deduplicate_inline_markers(f"{claim_body} {marker}".strip())
        return text, list(target_ev_ids), citation_numbers
