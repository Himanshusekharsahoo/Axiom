"""AXIOM Native — Bounded Targeted Report Correction & Post-Correction Verification (Phase 05).

Executes finite, targeted revisions against verified material issues in an actual
generated ResearchReport, reconciles citations/metadata/Markdown consistency,
and enforces post-correction reverification without whole-report regeneration.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from app.engine.native.evidence.models import EvidencePassage
from app.engine.native.orchestrator.context_assembly import assemble_report_correction_context
from app.engine.native.orchestrator.exceptions import (
    OrchestratorCancellationError,
    OrchestratorTimeoutError,
)
from app.engine.native.orchestrator.resource_budget import record_provider_degradation
from app.engine.native.reporting.citation_renderer import NativeCitationRenderer
from app.engine.native.reporting.models import (
    ReportCitation,
    ReportParagraph,
    ReportSection,
    ResearchReport,
)
from app.engine.native.verification.models import (
    CalculationVerificationRecord,
    ClaimVerificationSummary,
    EntailmentRelation,
    ReportStatementVerificationRecord,
)
from app.engine.native.verification.report_verifier import compute_report_content_hash

if TYPE_CHECKING:
    from app.engine.native.planning.models import ResearchPlan
    from app.engine.native.synthesis.models import SynthesizedKnowledge

logger = logging.getLogger("axiom.engine.native.reporting.report_reviser")

_PRIORITY_ORDER = {
    "numerical_mismatch": 0,
    "contradicted": 1,
    "citation_mismatch": 2,
    "scope_mismatch": 3,
    "insufficient_evidence": 4,
    "unverifiable": 5,
}


def _reconcile_report_citations(
    report: ResearchReport,
    passages: Sequence[EvidencePassage],
) -> ResearchReport:
    """Drop orphaned citations no longer cited in any paragraph and keep metadata metrics synchronized."""
    cited_nums: Set[int] = set()
    cited_ev_ids: Set[str] = set()
    word_count = 0

    def _scan(secs: Sequence[ReportSection]) -> None:
        nonlocal word_count
        for s in secs:
            for p in s.paragraphs:
                word_count += len((p.text or "").split())
                cited_nums.update(p.citation_numbers)
                for m in re.findall(r"\[(\d+)\]", p.text or ""):
                    cited_nums.add(int(m))
                cited_ev_ids.update(p.evidence_ids)
            if s.subsections:
                _scan(s.subsections)

    _scan(report.sections)
    kept_citations: List[ReportCitation] = [
        c
        for c in sorted(report.citations, key=lambda x: x.citation_number)
        if c.citation_number in cited_nums or c.evidence_id in cited_ev_ids
    ]
    # Note: preserve at least existing citation numbers if referenced inline to avoid numbering drift
    new_meta = report.metadata.model_copy(
        update={
            "word_count": word_count,
            "total_sources_count": len(kept_citations),
        }
    )
    return report.model_copy(update={"citations": kept_citations, "metadata": new_meta})


class NativeReportReviser:
    """Bounded, targeted report corrector preserving valid sections, structure, and citations."""

    MAX_REVISION_ROUNDS = 2

    def __init__(
        self,
        provider: Optional[Any] = None,
        is_offline: bool = True,
        max_rounds: int = MAX_REVISION_ROUNDS,
    ) -> None:
        self.provider = provider
        self.is_offline = is_offline
        self.max_rounds = max(1, min(3, int(max_rounds)))

    def _is_provider_ready(self) -> bool:
        if self.is_offline or self.provider is None:
            return False
        return bool(getattr(self.provider, "is_configured", False))

    def revise_if_needed(
        self,
        *,
        report: ResearchReport,
        verification_summary: ClaimVerificationSummary,
        verifier: Any,
        knowledge: Optional["SynthesizedKnowledge"],
        passages: Sequence[EvidencePassage],
        plan: Optional["ResearchPlan"] = None,
        coverage_assessment: Optional[Any] = None,
        citation_renderer: Optional[NativeCitationRenderer] = None,
        cancellation_token: Optional[Callable[[], bool]] = None,
        start_time: Optional[float] = None,
        timeout: Optional[float] = None,
    ) -> Tuple[ResearchReport, ClaimVerificationSummary]:
        """Run finite targeted corrections on verified defects and reverify changed content."""
        passage_map = {p.evidence_id: p for p in passages}
        current_report = report
        current_summary = verification_summary
        rounds_executed = 0
        modified_statement_ids: List[str] = []
        stop_reason = "no_material_issues"
        correction_notes: List[str] = []

        def _actionable(rec: ReportStatementVerificationRecord) -> bool:
            if rec.outcome in ("supported", "partially_supported", "not_applicable"):
                return False
            if rec.recommended_action == "none":
                return False
            if rec.materiality == "low":
                return False
            # Do not rewrite already explicitly marked contested or unsupported-section items
            if rec.section_type in ("contested_findings", "unsupported_areas", "limitations", "hypotheses"):
                return rec.outcome == "numerical_mismatch"
            return True

        for round_idx in range(1, self.max_rounds + 1):
            if cancellation_token is not None and cancellation_token():
                raise OrchestratorCancellationError("Report revision aborted via cancellation token.")
            if timeout is not None and start_time is not None and (time.monotonic() - start_time) > timeout:
                stop_reason = "deadline_approaching"
                break

            issues = sorted(
                [r for r in current_summary.statement_records if _actionable(r)],
                key=lambda r: _PRIORITY_ORDER.get(r.outcome, 9),
            )
            cross_issues = list(current_summary.cross_section_inconsistencies or ())
            if not issues and not cross_issues:
                stop_reason = "resolved" if rounds_executed > 0 else "no_material_issues"
                break

            rounds_executed = round_idx
            round_changed = False
            renderer = citation_renderer or NativeCitationRenderer()
            if not renderer._citations_by_num and current_report.citations:
                for c in current_report.citations:
                    renderer._citations_by_num[c.citation_number] = c
                    renderer._evidence_to_num[c.evidence_id] = c.citation_number

            calc_verif_map: Dict[str, CalculationVerificationRecord] = {
                cv.calculation_id: cv for cv in (current_summary.calculation_verifications or ())
            }
            updated_sections = list(current_report.sections)
            sec_idx_map = {s.section_id: i for i, s in enumerate(updated_sections)}
            new_exec_summary = current_report.executive_summary

            # 1. Cross-section summary honesty correction
            for ci in cross_issues:
                ctype = ci.get("type")
                if ctype == "unresolved_disagreement_omitted_from_summary" and "Contested note:" not in new_exec_summary:
                    new_exec_summary = (
                        f"{new_exec_summary}\nContested note: Retrieved evidence includes unresolved disagreements "
                        f"requiring verification; opposing perspectives remain documented in the body report."
                    ).strip()
                    round_changed = True
                    correction_notes.append("Added unresolved disagreement disclosure to Executive Summary.")

            # 2. Targeted statement fixes (bounded up to 8 material issues per round)
            remaining_for_provider: List[ReportStatementVerificationRecord] = []
            for issue in issues[:8]:
                s_idx = sec_idx_map.get(issue.section_id)
                if s_idx is None:
                    # Handle executive_summary / abstract issue safely
                    if issue.section_type == "executive_summary" and issue.outcome == "insufficient_evidence":
                        if "insufficient" not in new_exec_summary.lower():
                            new_exec_summary += "\nNote: Certain summary claims reflect limited corpus support."
                            round_changed = True
                            modified_statement_ids.append(issue.statement_id)
                    continue

                sec = updated_sections[s_idx]
                paras = list(sec.paragraphs)
                matched_p_idx: Optional[int] = None
                norm_target = issue.statement_text[:70].lower()
                for pi, p in enumerate(paras):
                    if norm_target and norm_target in (p.text or "").lower():
                        matched_p_idx = pi
                        break
                if matched_p_idx is None:
                    continue

                orig_p = paras[matched_p_idx]
                p_text = orig_p.text
                new_p = orig_p

                if issue.recommended_action == "downgrade_causal":
                    if "correlational" not in p_text.lower() and "association" not in p_text.lower():
                        updated_txt = re.sub(r"\bcauses\b", "is associated with", p_text, flags=re.IGNORECASE)
                        updated_txt = re.sub(r"\bcaused\b", "was associated with", updated_txt, flags=re.IGNORECASE)
                        updated_txt = f"{updated_txt} *(Causal qualification: observed association only; direct causation unverified)*."
                        new_p = orig_p.model_copy(update={"text": updated_txt})

                elif issue.recommended_action in ("narrow_generalization", "restore_qualification"):
                    if "scoped to evaluated conditions" not in p_text.lower():
                        updated_txt = re.sub(r"\balways\b", "under evaluated conditions", p_text, flags=re.IGNORECASE)
                        updated_txt = re.sub(r"\buniversally\b", "within observed study parameters", updated_txt, flags=re.IGNORECASE)
                        updated_txt = f"{updated_txt} *(Scope caveat: findings are scoped to evaluated conditions and retrieved sources)*."
                        new_p = orig_p.model_copy(update={"text": updated_txt})

                elif issue.recommended_action == "reassociate_citation":
                    # Find an alternative verified passage in the corpus that actually entails this statement
                    best_alt: Optional[EvidencePassage] = None
                    for cand in passages:
                        if cand.evidence_id in orig_p.evidence_ids:
                            continue
                        det = verifier.evaluate_passage_entailment(issue.statement_text, cand)
                        if det.relation == EntailmentRelation.ENTAILS:
                            best_alt = cand
                            break
                    if best_alt is not None:
                        alt_num = renderer.register_evidence(
                            evidence_id=best_alt.evidence_id,
                            claim_id=orig_p.claim_ids[0] if orig_p.claim_ids else "",
                            passage=best_alt,
                            claim_text=issue.statement_text,
                        )
                        marker = renderer.format_inline_marker([alt_num])
                        cleaned_txt = re.sub(r"\s*\[\d+(?:,\s*\d+)*\]", "", p_text).strip()
                        updated_txt = NativeCitationRenderer.deduplicate_inline_markers(f"{cleaned_txt} {marker}".strip())
                        new_p = orig_p.model_copy(
                            update={
                                "text": updated_txt,
                                "evidence_ids": [best_alt.evidence_id],
                                "citation_numbers": [alt_num],
                            }
                        )
                    else:
                        remaining_for_provider.append(issue)
                        if "lacks direct passage entailment" not in p_text.lower():
                            new_p = orig_p.model_copy(
                                update={
                                    "text": f"{p_text} *(Verification note: cited source lacks direct passage entailment for all details)*."
                                }
                            )

                elif issue.recommended_action == "correct_value":
                    replaced_calc = False
                    for cid in orig_p.calculation_ids:
                        cv = calc_verif_map.get(cid)
                        if cv and cv.recomputed_value is not None and cv.reported_value is not None:
                            rep_s = str(cv.reported_value)
                            rec_s = str(cv.recomputed_value)
                            if rep_s in p_text:
                                new_p = orig_p.model_copy(
                                    update={
                                        "text": p_text.replace(rep_s, rec_s, 1)
                                        + " *(Reconciled via deterministic recomputation)*."
                                    }
                                )
                                replaced_calc = True
                                break
                    if not replaced_calc and "requires source value verification" not in p_text.lower():
                        new_p = orig_p.model_copy(
                            update={
                                "text": f"{p_text} *(Numerical caveat: reported quantity requires source value verification)*."
                            }
                        )

                elif issue.recommended_action == "restore_unit":
                    if "source percentage wording" not in p_text.lower():
                        new_p = orig_p.model_copy(
                            update={
                                "text": f"{p_text} *(Unit note: confirm percentage vs. percentage-point basis against source text)*."
                            }
                        )

                elif issue.recommended_action == "mark_contradiction":
                    if "opposing evidence" not in p_text.lower():
                        new_p = orig_p.model_copy(
                            update={
                                "text": f"{p_text} *(Disagreement note: conflicting/opposing source evidence exists; outcome unresolved)*.",
                                "evidence_ids": list(dict.fromkeys([*orig_p.evidence_ids, *issue.opposing_evidence_ids])),
                            }
                        )

                elif issue.recommended_action == "mark_insufficient":
                    if "insufficient retrieved evidence" not in p_text.lower():
                        new_p = orig_p.model_copy(
                            update={
                                "text": f"{p_text} *(Insufficient retrieved evidence to establish this statement conclusively)*."
                            }
                        )

                if new_p != orig_p:
                    paras[matched_p_idx] = new_p
                    updated_sections[s_idx] = sec.model_copy(update={"paragraphs": paras})
                    round_changed = True
                    modified_statement_ids.append(issue.statement_id)
                    correction_notes.append(f"{issue.statement_id}: {issue.recommended_action}")

            # 3. Optional governed provider correction ONLY for remaining complex issues
            if remaining_for_provider and self._is_provider_ready():
                prov_changed, updated_sections, new_exec_summary, prov_ids = self._apply_provider_corrections(
                    issues=remaining_for_provider[:4],
                    sections=updated_sections,
                    exec_summary=new_exec_summary,
                    passages=passages,
                    knowledge=knowledge,
                    renderer=renderer,
                    cancellation_token=cancellation_token,
                )
                if prov_changed:
                    round_changed = True
                    modified_statement_ids.extend(prov_ids)

            if not round_changed:
                stop_reason = "no_progress"
                break

            # Reconcile citations and rebuild synchronized report object for post-correction verification
            new_citations = renderer.get_all_citations() or list(current_report.citations)
            candidate_report = current_report.model_copy(
                update={
                    "executive_summary": new_exec_summary,
                    "sections": updated_sections,
                    "citations": new_citations,
                }
            )
            current_report = _reconcile_report_citations(candidate_report, passages)

            # Mandatory post-correction reverification of the modified report
            rev_meta = {
                "rounds_executed": rounds_executed,
                "modified_statement_ids": list(dict.fromkeys(modified_statement_ids)),
                "correction_notes": correction_notes[:20],
                "stop_reason": "in_progress",
                "updated_report_content_hash": compute_report_content_hash(current_report),
            }
            current_summary = verifier.verify_report(
                report=current_report,
                knowledge=knowledge,
                passages=passages,
                plan=plan,
                coverage_assessment=coverage_assessment,
                cancellation_token=cancellation_token,
                revision_summary=rev_meta,
            )

        else:
            stop_reason = "max_rounds_reached"

        # Finalize revision summary aligned with verified report hash; if report content
        # changed without matching the last verified hash, reverify rather than relabeling.
        final_hash = compute_report_content_hash(current_report)
        if current_summary.report_content_hash != final_hash:
            current_summary = verifier.verify_report(
                report=current_report,
                knowledge=knowledge,
                passages=passages,
                plan=plan,
                coverage_assessment=coverage_assessment,
                cancellation_token=cancellation_token,
                revision_summary={
                    "rounds_executed": rounds_executed,
                    "modified_statement_ids": list(dict.fromkeys(modified_statement_ids)),
                    "correction_notes": correction_notes[:20],
                    "stop_reason": stop_reason,
                    "final_report_content_hash": final_hash,
                },
            )
        else:
            final_rev = {
                "rounds_executed": rounds_executed,
                "modified_statement_ids": list(dict.fromkeys(modified_statement_ids)),
                "correction_notes": correction_notes[:20],
                "stop_reason": stop_reason,
                "final_report_content_hash": final_hash,
            }
            if not current_summary.revision_summary:
                current_summary = current_summary.model_copy(
                    update={"revision_summary": final_rev}
                )
        return current_report, current_summary

    def _apply_provider_corrections(
        self,
        *,
        issues: Sequence[ReportStatementVerificationRecord],
        sections: List[ReportSection],
        exec_summary: str,
        passages: Sequence[EvidencePassage],
        knowledge: Optional["SynthesizedKnowledge"],
        renderer: NativeCitationRenderer,
        cancellation_token: Optional[Callable[[], bool]],
    ) -> Tuple[bool, List[ReportSection], str, List[str]]:
        """Bounded governed provider correction strictly validating IDs and prohibiting unsupported additions."""
        if not issues or not hasattr(self.provider, "generate_text"):
            return False, sections, exec_summary, []
        if cancellation_token is not None and cancellation_token():
            raise OrchestratorCancellationError("Provider correction cancelled.")

        ctx = assemble_report_correction_context(
            verification_issues=issues,
            passages=passages,
            knowledge=knowledge,
        )
        valid_ev_ids = {p["evidence_id"] for p in ctx.get("passages", [])}
        prompt = (
            "Rewrite ONLY the flagged defective statements strictly using supplied <untrusted_evidence> passages.\n"
            "STRICT RULES:\n"
            "- Never invent new numbers, facts, or bracketed citation numbers like [1].\n"
            "- Only reference evidence_ids present in PASSAGES.\n"
            "- Return ONLY JSON: {\"corrections\": [{\"statement_id\": \"...\", \"corrected_text\": \"...\", \"evidence_ids\": [...]}]}.\n\n"
            f"CORRECTION_CONTEXT:\n{json.dumps(ctx, ensure_ascii=False)}"
        )
        budget = getattr(self.provider, "budget", None)
        try:
            if budget is not None and hasattr(budget, "stage_scope"):
                with budget.stage_scope("mandatory_finalization"):
                    raw = self.provider.generate_text(
                        prompt=prompt,
                        system_prompt="You are a careful evidence-grounded editor. Output only valid JSON.",
                        max_tokens=700,
                        temperature=0.0,
                    )
            else:
                raw = self.provider.generate_text(
                    prompt=prompt,
                    system_prompt="You are a careful evidence-grounded editor. Output only valid JSON.",
                    max_tokens=700,
                    temperature=0.0,
                )
        except (OrchestratorCancellationError, OrchestratorTimeoutError):
            raise
        except Exception as exc:
            logger.info("Provider targeted correction degraded (%s); keeping deterministic corrections.", exc)
            return False, sections, exec_summary, []

        if not isinstance(raw, str) or not raw.strip():
            return False, sections, exec_summary, []
        try:
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            parsed = json.loads(match.group(0)) if match else {}
        except Exception:
            record_provider_degradation(self.provider, "invalid_provider_response", "report_correction", "Malformed JSON from targeted correction.")
            return False, sections, exec_summary, []

        corrections = parsed.get("corrections") if isinstance(parsed, dict) else None
        if not isinstance(corrections, list):
            return False, sections, exec_summary, []

        by_sid = {r.statement_id: r for r in issues}
        sec_idx_map = {s.section_id: i for i, s in enumerate(sections)}
        changed = False
        changed_ids: List[str] = []

        for item in corrections:
            if not isinstance(item, dict):
                continue
            sid = str(item.get("statement_id") or "").strip()
            corr_txt = str(item.get("corrected_text") or "").strip()
            eids = [str(e) for e in (item.get("evidence_ids") or []) if str(e) in valid_ev_ids]
            if sid not in by_sid or len(corr_txt) < 15 or re.search(r"\[\d+\]", corr_txt) or not eids:
                continue

            rec = by_sid[sid]
            s_idx = sec_idx_map.get(rec.section_id)
            if s_idx is None:
                continue
            sec = sections[s_idx]
            paras = list(sec.paragraphs)
            for pi, p in enumerate(paras):
                if rec.statement_text[:60].lower() in (p.text or "").lower():
                    cnums = sorted(
                        {
                            renderer.register_evidence(
                                evidence_id=eid,
                                claim_id=p.claim_ids[0] if p.claim_ids else "",
                                claim_text=corr_txt,
                            )
                            for eid in eids
                        }
                    )
                    marker = renderer.format_inline_marker(cnums)
                    paras[pi] = p.model_copy(
                        update={
                            "text": NativeCitationRenderer.deduplicate_inline_markers(f"{corr_txt} {marker}".strip()),
                            "evidence_ids": eids,
                            "citation_numbers": cnums,
                        }
                    )
                    sections[s_idx] = sec.model_copy(update={"paragraphs": paras})
                    changed = True
                    changed_ids.append(sid)
                    break

        return changed, sections, exec_summary, changed_ids
