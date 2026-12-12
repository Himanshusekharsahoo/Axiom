"""AXIOM Native Evidence Quality Assessor and Citation Integrity Auditor.

Implements explainable, deterministic evidence assessment:
1. Evidence completeness metrics (traceability attributes, extract substance, missing fields).
2. Transparent source credibility and provenance signals (primary, secondary, vault, indeterminate).
3. Redundancy vs independent corroboration analysis (exact duplicates, near-duplicates, cross-domain corroboration).
4. Citation integrity audit (resolution, malformed markers, orphan references, claim grounding).
5. Epistemic perspective coverage distributions.
6. Composite normalized reliability scoring without fabricating authority or suppressing valid evidence.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import logging
import re
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Set, Tuple, Union
from urllib.parse import urlparse

from app.engine.native.evidence.models import (
    EvaluatedEvidenceCollection,
    EvidencePassage,
    EvidenceSource,
    SourceType,
)
from app.engine.native.evidence.semantics import canonical_work_identity_key
from app.engine.native.evidence.quality_models import (
    CitationIntegrityAudit,
    EvidenceCompletenessMetrics,
    EvidencePassageQuality,
    EvidenceQualityAssessment,
    PerspectiveEvidenceCoverage,
    RedundancyClassification,
    SourceProvenanceClassification,
)
from app.engine.native.perspective_discovery.diversity_scorer import _compute_lexical_jaccard

if TYPE_CHECKING:
    from app.engine.native.reporting.models import ReportCitation, ReportParagraph, ReportSection, ResearchReport
    from app.engine.native.synthesis.models import AtomicClaim, SynthesizedKnowledge

logger = logging.getLogger("axiom.engine.native.evidence.quality_assessor")

# ---------------------------------------------------------------------------
# Domain Classification Reference Dictionaries
# ---------------------------------------------------------------------------

# Primary Sources: Institutional, peer-reviewed, academic, and government scientific portals
_PRIMARY_DOMAINS: Set[str] = {
    ".gov",
    ".mil",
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
    "cdc.gov",
    "fda.gov",
    "nih.gov",
    "who.int",
    "europa.eu",
    "nasa.gov",
    "nist.gov",
}

# Secondary Sources: Established news organizations, financial periodicals, and encyclopedic reference
_SECONDARY_DOMAINS: Set[str] = {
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
    "scientificamerican.com",
    "theguardian.com",
    "washingtonpost.com",
    "wikipedia.org",
}


def _extract_tokens_for_jaccard(text: str) -> Set[str]:
    """Tokenize text for near-duplicate lexical comparison."""
    words = re.findall(r"\b[a-z0-9_-]{3,}\b", text.lower())
    return set(words)


def _content_hash(text: str) -> str:
    """Compute deterministic SHA256 content hash of normalized text."""
    normalized = " ".join(text.lower().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


class NativeEvidenceQualityAssessor:
    """Evaluates evidence completeness, source credibility, redundancy, and citation integrity."""

    def __init__(
        self,
        near_duplicate_threshold: float = 0.85,
        min_substantive_char_count: int = 150,
    ) -> None:
        """Initialize the quality assessor.

        Args:
            near_duplicate_threshold: Lexical Jaccard threshold for near-duplicate clustering.
            min_substantive_char_count: Character count required for full content substance score.
        """
        self.near_duplicate_threshold = near_duplicate_threshold
        self.min_substantive_char_count = min_substantive_char_count

    # -----------------------------------------------------------------------
    # Dimension 1: Evidence Completeness Assessment
    # -----------------------------------------------------------------------

    def assess_passage_completeness(self, passage: EvidencePassage) -> EvidenceCompletenessMetrics:
        """Evaluate whether passage contains essential traceability and metadata fields.

        Missing fields never crash the pipeline; they are recorded as diagnostic notices.
        """
        missing_fields: List[str] = []
        source = passage.source

        # 1. Traceability identifier (URL or Document UUID)
        has_url_or_doc_id = bool(
            (source.url and source.url.strip())
            or source.document_id
            or source.chunk_id
        )
        if not has_url_or_doc_id:
            missing_fields.append("source_identifier")

        # 2. Meaningful title
        title_str = source.title.strip() if source.title else ""
        has_title = bool(
            title_str
            and title_str.lower() not in ("untitled source", "untitled", "source", "")
        )
        if not has_title:
            missing_fields.append("title")

        # 3. Content extract substance
        text_str = passage.text.strip() if passage.text else ""
        char_len = len(text_str)
        if char_len >= self.min_substantive_char_count:
            content_substance_score = 1.0
        elif char_len >= 50:
            content_substance_score = 0.5
        elif char_len > 0:
            content_substance_score = 0.25
        else:
            content_substance_score = 0.0
            missing_fields.append("content_text")

        # 4. Originating query
        query_str = passage.query.strip() if passage.query else ""
        has_query = bool(len(query_str) >= 2)
        if not has_query:
            missing_fields.append("retrieval_query")

        # 5. Publication date
        pub_date = source.publication_date.strip() if source.publication_date else ""
        has_pub_date = bool(pub_date)
        if not has_pub_date:
            missing_fields.append("publication_date")

        # Weighted completeness calculation:
        # url/doc_id: 0.25, title: 0.20, substance: 0.25, query: 0.15, pub_date: 0.15
        weighted_score = (
            (0.25 if has_url_or_doc_id else 0.0)
            + (0.20 if has_title else 0.0)
            + (0.25 * content_substance_score)
            + (0.15 if has_query else 0.0)
            + (0.15 if has_pub_date else 0.0)
        )
        completeness_score = max(0.0, min(1.0, round(weighted_score, 4)))

        return EvidenceCompletenessMetrics(
            has_url_or_doc_id=has_url_or_doc_id,
            has_title=has_title,
            content_length=char_len,
            content_substance_score=content_substance_score,
            has_retrieval_query=has_query,
            has_publication_date=has_pub_date,
            completeness_score=completeness_score,
            missing_fields=missing_fields,
        )

    # -----------------------------------------------------------------------
    # Dimension 2: Source Provenance and Credibility Signals
    # -----------------------------------------------------------------------

    def classify_source_provenance(
        self,
        passage: EvidencePassage,
    ) -> Tuple[SourceProvenanceClassification, float, List[str]]:
        """Classify evidence source origin and compute explainable domain traceability score.

        Does NOT fabricate credibility; relies strictly on verifiable origin signals.
        """
        source = passage.source
        notes: List[str] = []

        # Local workspace documents are strictly isolated tenant-verified assets
        is_local = (
            source.source_type == SourceType.LOCAL_DOCUMENT
            or (hasattr(source.source_type, "value") and source.source_type.value == "local_document")
            or bool(source.document_id)
        )
        if is_local:
            notes.append("Originates from authenticated workspace document vault.")
            return SourceProvenanceClassification.LOCAL_VAULT, 0.90, notes

        # Web sources: inspect canonical domain and scheme
        url = source.url or ""
        parsed = urlparse(url)
        domain = (source.domain or parsed.netloc or "").strip().lower()

        # Strip standard port if present
        if ":" in domain:
            domain = domain.split(":")[0]

        is_https = parsed.scheme.lower() == "https"
        if not is_https and url:
            notes.append("Insecure HTTP transport protocol.")

        # Check Primary academic / institutional domains
        is_primary = False
        for p_dom in _PRIMARY_DOMAINS:
            if p_dom.startswith(".") and domain.endswith(p_dom):
                is_primary = True
                break
            if domain == p_dom or domain.endswith("." + p_dom):
                is_primary = True
                break

        if is_primary:
            notes.append(f"Domain '{domain}' matches institutional / academic repository registry.")
            traceability = 0.95 if is_https else 0.85
            return SourceProvenanceClassification.PRIMARY, traceability, notes

        # Check Secondary established news / periodicals
        is_secondary = False
        for s_dom in _SECONDARY_DOMAINS:
            if domain == s_dom or domain.endswith("." + s_dom):
                is_secondary = True
                break

        if is_secondary:
            notes.append(f"Domain '{domain}' matches established professional / encyclopedic publication registry.")
            traceability = 0.75 if is_https else 0.65
            return SourceProvenanceClassification.SECONDARY, traceability, notes

        # Indeterminate general web source
        notes.append("General web domain without institutional academic registry verification.")
        traceability = 0.50 if is_https else 0.35
        return SourceProvenanceClassification.INDETERMINATE, traceability, notes

    # -----------------------------------------------------------------------
    # Dimension 3: Redundancy vs Genuine Corroboration Analysis
    # -----------------------------------------------------------------------

    def analyze_redundancy_and_corroboration(
        self,
        passages: Sequence[EvidencePassage],
        duplicate_clusters: Optional[Dict[str, List[Any]]] = None,
    ) -> Tuple[
        Dict[str, RedundancyClassification],
        Dict[str, str],
        Dict[str, int],
        Dict[str, List[str]],
    ]:
        """Classify redundancy vs independent corroboration across all evidence passages.

        Distinguishes:
        - Exact duplicate: identical URL or identical content hash.
        - Near-duplicate: lexical Jaccard >= 0.85 from different URLs.
        - Independent corroboration: distinct origins/domains corroborating findings.
        """
        redundancy_map: Dict[str, RedundancyClassification] = {}
        dup_of_map: Dict[str, str] = {}
        cluster_size_map: Dict[str, int] = defaultdict(lambda: 1)
        corroboration_map: Dict[str, List[str]] = defaultdict(list)

        if not passages:
            return redundancy_map, dup_of_map, dict(cluster_size_map), dict(corroboration_map)

        url_to_canonical_id: Dict[str, str] = {}
        hash_to_canonical_id: Dict[str, str] = {}
        canonical_passages: List[EvidencePassage] = []

        # Step 1: Exact duplication detection (URL or exact content hash)
        for p in passages:
            url = (p.source.url or "").strip().lower()
            text_hash = _content_hash(p.text)

            is_exact = False
            canonical_id = None

            if url and url in url_to_canonical_id:
                is_exact = True
                canonical_id = url_to_canonical_id[url]
            elif text_hash in hash_to_canonical_id:
                is_exact = True
                canonical_id = hash_to_canonical_id[text_hash]

            if is_exact and canonical_id and canonical_id != p.evidence_id:
                redundancy_map[p.evidence_id] = RedundancyClassification.EXACT_DUPLICATE
                dup_of_map[p.evidence_id] = canonical_id
                cluster_size_map[canonical_id] += 1
            else:
                redundancy_map[p.evidence_id] = RedundancyClassification.CANONICAL
                if url:
                    url_to_canonical_id[url] = p.evidence_id
                hash_to_canonical_id[text_hash] = p.evidence_id
                canonical_passages.append(p)

        # Step 2: Near-duplicate detection among canonical passages
        near_dup_marked: Set[str] = set()
        tokens_cache = {p.evidence_id: _extract_tokens_for_jaccard(p.text) for p in canonical_passages}

        for i in range(len(canonical_passages)):
            p1 = canonical_passages[i]
            if p1.evidence_id in near_dup_marked:
                continue

            tok1 = tokens_cache[p1.evidence_id]
            if not tok1:
                continue

            for j in range(i + 1, len(canonical_passages)):
                p2 = canonical_passages[j]
                if p2.evidence_id in near_dup_marked:
                    continue

                tok2 = tokens_cache[p2.evidence_id]
                if not tok2:
                    continue

                jaccard = _compute_lexical_jaccard(tok1, tok2)
                if jaccard >= self.near_duplicate_threshold:
                    # Same wire/syndication duplicate from different URL
                    redundancy_map[p2.evidence_id] = RedundancyClassification.NEAR_DUPLICATE_CONTENT
                    dup_of_map[p2.evidence_id] = p1.evidence_id
                    cluster_size_map[p1.evidence_id] += 1
                    near_dup_marked.add(p2.evidence_id)
                elif jaccard >= 0.35:
                    # Genuine independent corroboration across distinct canonical works/sources
                    work1 = canonical_work_identity_key(p1.source)
                    work2 = canonical_work_identity_key(p2.source)
                    if work1 != work2:
                        corroboration_map[p1.evidence_id].append(p2.evidence_id)
                        corroboration_map[p2.evidence_id].append(p1.evidence_id)

        # Step 3: Account for pre-existing clusters from EvaluatedEvidenceCollection
        if duplicate_clusters:
            for canon_id, dups in duplicate_clusters.items():
                cluster_size_map[canon_id] += len(dups)

        return redundancy_map, dup_of_map, dict(cluster_size_map), dict(corroboration_map)

    # -----------------------------------------------------------------------
    # Dimension 4: Passage Quality Synthesis
    # -----------------------------------------------------------------------

    def assess_passage(
        self,
        passage: EvidencePassage,
        redundancy_status: RedundancyClassification = RedundancyClassification.CANONICAL,
        duplicate_of_id: Optional[str] = None,
        cluster_size: int = 1,
    ) -> EvidencePassageQuality:
        """Evaluate a single evidence passage producing transparent quality scores."""
        completeness = self.assess_passage_completeness(passage)
        classification, traceability_score, prov_notes = self.classify_source_provenance(passage)

        notes: List[str] = list(prov_notes)
        if completeness.missing_fields:
            notes.append(f"Missing attributes: {', '.join(completeness.missing_fields)}.")

        # Duplicate penalty for redundant copies
        redundancy_factor = 1.0
        if redundancy_status == RedundancyClassification.EXACT_DUPLICATE:
            redundancy_factor = 0.50
            notes.append(f"Exact duplicate of canonical passage '{duplicate_of_id}'.")
        elif redundancy_status == RedundancyClassification.NEAR_DUPLICATE_CONTENT:
            redundancy_factor = 0.70
            notes.append(f"Near-duplicate content cluster matching canonical passage '{duplicate_of_id}'.")
        elif cluster_size > 1:
            notes.append(f"Canonical source representing {cluster_size} corroborating/duplicate extracts.")

        # Weighted passage score with textual coherence & retrieval relevance gating (Phase 2 P1-F):
        # Prevents LOCAL_DOCUMENT provenance alone from inflating score on noisy or weakly retrieved chunks.
        from app.engine.native.synthesis.text_preprocessor import preprocess_evidence_text

        preprocessed = preprocess_evidence_text(passage.text)
        noise_ratio = preprocessed.noise_ratio
        clean_len = len(preprocessed.cleaned_text)
        coherence_factor = 1.0
        if noise_ratio > 0.35 or (passage.text and clean_len < max(25, int(len(passage.text) * 0.45))):
            coherence_factor = max(0.35, 1.0 - (0.65 * max(noise_ratio, 0.35)))
            notes.append(
                f"Textual quality reduced due to PDF formatting noise, fragmentation, or boilerplate (cleaned length={clean_len})."
            )

        relevance_factor = 1.0
        has_measured_retrieval = passage.retrieval_method != "unknown" or passage.retrieval_score > 0.0
        if has_measured_retrieval and passage.retrieval_score < 0.45:
            # Calibrated penalty for weak retrieval relevance (< 0.45): monotonically damps
            # score into the marginal/insufficient range so low-relevance chunks never rate 'adequate' or 'high'.
            relevance_factor = max(0.25, min(0.54, 0.25 + (passage.retrieval_score / 0.45) * 0.29))
            notes.append(
                f"Low retrieval score ({passage.retrieval_score:.2f}) restricts evidentiary tier to marginal/insufficient despite source classification."
            )
        elif has_measured_retrieval and passage.retrieval_score < 0.60:
            relevance_factor = max(0.75, min(0.90, 0.75 + ((passage.retrieval_score - 0.45) / 0.15) * 0.15))
            notes.append(
                f"Moderate retrieval score ({passage.retrieval_score:.2f}) caps quality below high tier."
            )

        # Completeness (0.40) + Traceability (0.40) + Substance (0.20), scaled by redundancy, coherence & relevance
        base_score = (
            (0.40 * completeness.completeness_score)
            + (0.40 * traceability_score)
            + (0.20 * completeness.content_substance_score)
        )
        final_score = max(0.0, min(1.0, round(base_score * redundancy_factor * coherence_factor * relevance_factor, 4)))
        if has_measured_retrieval and passage.retrieval_score < 0.25:
            final_score = min(final_score, 0.29)
        elif has_measured_retrieval and passage.retrieval_score < 0.45:
            final_score = min(final_score, 0.48)
        elif has_measured_retrieval and passage.retrieval_score < 0.60:
            final_score = min(final_score, 0.74)

        # Tier classification
        if final_score >= 0.75:
            tier = "high"
        elif final_score >= 0.50:
            tier = "adequate"
        elif final_score >= 0.30:
            tier = "marginal"
        else:
            tier = "insufficient"

        source_id = passage.source.url or str(passage.source.document_id or "unknown_source")
        origin_val = (
            passage.source.source_type.value
            if hasattr(passage.source.source_type, "value")
            else str(passage.source.source_type)
        )

        return EvidencePassageQuality(
            evidence_id=passage.evidence_id,
            source_identifier=source_id,
            source_origin=origin_val if origin_val in ("local_document", "web") else "unknown",
            completeness=completeness,
            source_classification=classification,
            traceability_score=traceability_score,
            redundancy_status=redundancy_status,
            duplicate_of_id=duplicate_of_id,
            cluster_size=cluster_size,
            passage_quality_score=final_score,
            quality_tier=tier,
            quality_notes=notes,
        )

    # -----------------------------------------------------------------------
    # Dimension 5: Citation Integrity & Claim Traceability Audit
    # -----------------------------------------------------------------------

    def audit_citation_integrity(
        self,
        report: Optional[ResearchReport],
        knowledge: Optional[SynthesizedKnowledge],
        passages: Sequence[EvidencePassage],
    ) -> Optional[CitationIntegrityAudit]:
        """Perform comprehensive citation-to-claim audit of research report and synthesis.

        Verifies:
        1. All citation markers resolve to registered bibliography entries.
        2. Detection of malformed citation markers.
        3. Identification of orphaned citations.
        4. Traceability of atomic claims back to cited sources.
        5. Balance of evidence cited for contested claims.
        """
        if report is None:
            return None

        integrity_notes: List[str] = []
        known_evidence_ids = {p.evidence_id for p in passages}

        # 1. Collect all paragraphs across sections and subsections
        all_paragraphs: List[ReportParagraph] = []

        def walk_sections(secs: Sequence[ReportSection]) -> None:
            for s in secs:
                all_paragraphs.extend(s.paragraphs)
                if s.subsections:
                    walk_sections(s.subsections)

        walk_sections(report.sections)

        # 2. Registered references map
        registered_citations_by_num: Dict[int, ReportCitation] = {
            c.citation_number: c for c in report.citations
        }
        all_registered_nums = set(registered_citations_by_num.keys())

        # 3. Audit inline citations in paragraphs
        cited_nums_in_text: Set[int] = set()
        malformed_count = 0
        resolved_count = 0

        for p in all_paragraphs:
            # Inline regex extraction of bracketed numbers [1], [^1], [1, 2]
            markers = re.findall(r"\[(?:\^)?(\d+)\]", p.text)
            for m in markers:
                try:
                    num = int(m)
                    cited_nums_in_text.add(num)
                    if num in all_registered_nums:
                        resolved_count += 1
                    else:
                        integrity_notes.append(
                            f"Paragraph '{p.paragraph_id}' contains inline marker [{num}] with no matching bibliographic entry."
                        )
                except ValueError:
                    malformed_count += 1

            for cnum in p.citation_numbers:
                cited_nums_in_text.add(cnum)

        # 4. Orphaned citations (in bibliography but never cited in paragraph text)
        orphaned = sorted(list(all_registered_nums - cited_nums_in_text))
        if orphaned:
            integrity_notes.append(f"Bibliography contains {len(orphaned)} orphaned citation(s) never referenced in text: {orphaned}.")

        # 5. Missing in bibliography (cited in text but not in references list)
        missing_bib = sorted(list(cited_nums_in_text - all_registered_nums))
        if missing_bib:
            integrity_notes.append(f"Report text cites {len(missing_bib)} marker(s) absent from references: {missing_bib}.")

        # 6. Unreferenced evidence passages (retrieved in E4 but never cited in report)
        cited_evidence_ids = {c.evidence_id for c in report.citations if c.evidence_id}
        unreferenced_evidence = sorted(list(known_evidence_ids - cited_evidence_ids))
        if unreferenced_evidence:
            integrity_notes.append(f"{len(unreferenced_evidence)} retrieved evidence passage(s) were not cited in the final report.")

        # 7. Claim Grounding and Unsupported Claims
        unsupported_claims: List[str] = []
        contested_missing_opp: List[str] = []
        total_claims = 0
        grounded_claims = 0

        if knowledge and knowledge.claims:
            total_claims = len(knowledge.claims)
            paragraph_claim_ids = {cid for p in all_paragraphs for cid in p.claim_ids}
            cited_claim_ids = {cid for c in report.citations for cid in c.claim_ids}

            for claim in knowledge.claims:
                has_paragraph_link = claim.claim_id in paragraph_claim_ids
                has_citation_link = claim.claim_id in cited_claim_ids
                has_supporting_evidence = bool(claim.supporting_evidence_ids or claim.evidence_ids)

                if has_paragraph_link or has_citation_link or has_supporting_evidence:
                    grounded_claims += 1
                else:
                    unsupported_claims.append(claim.claim_id)

                # Check contested claims for opposing evidence citations
                is_contested = (
                    getattr(claim.validation_status, "value", str(claim.validation_status)) == "contested"
                )
                if is_contested and claim.opposing_evidence_ids:
                    # Check if any opposing evidence was cited in the report
                    has_opp_cited = any(eid in cited_evidence_ids for eid in claim.opposing_evidence_ids)
                    if not has_opp_cited:
                        contested_missing_opp.append(claim.claim_id)

            if unsupported_claims:
                integrity_notes.append(f"{len(unsupported_claims)} synthesized atomic claim(s) lack supporting evidence citations.")
            if contested_missing_opp:
                integrity_notes.append(f"{len(contested_missing_opp)} contested claim(s) lack opposing evidence citations in the report.")

        if total_claims == 0 and len(report.citations) == 0 and not cited_nums_in_text and not passages:
            integrity_notes.append(
                "Citation integrity not applicable: empty evidence collection with zero claims and zero citations."
            )
            return CitationIntegrityAudit(
                total_citations=0,
                resolved_citations_count=0,
                malformed_citations_count=0,
                orphaned_citations=[],
                missing_in_bibliography=[],
                unreferenced_evidence_ids=[],
                unsupported_claim_ids=[],
                contested_claims_missing_opposition=[],
                grounded_claims_ratio=0.0,
                citation_traceability_score=0.0,
                integrity_notes=integrity_notes,
                applicability_status="not_applicable_empty",
            )

        grounded_ratio = round(grounded_claims / total_claims, 4) if total_claims > 0 else (1.0 if resolved_count > 0 else 0.0)

        # Calculate citation traceability score [0.0, 1.0]
        # Start at 1.0, penalize missing bib, orphaned citations, malformed markers, and ungrounded claims
        traceability_deductions = (
            (0.30 * min(1.0, len(missing_bib) / max(1, len(cited_nums_in_text))))
            + (0.15 * min(1.0, len(orphaned) / max(1, len(all_registered_nums))))
            + (0.15 * min(1.0, malformed_count / max(1, len(all_paragraphs))))
            + (0.40 * (1.0 - grounded_ratio))
        )
        citation_score = max(0.0, min(1.0, round(1.0 - traceability_deductions, 4)))

        return CitationIntegrityAudit(
            total_citations=len(report.citations),
            resolved_citations_count=resolved_count,
            malformed_citations_count=malformed_count,
            orphaned_citations=orphaned,
            missing_in_bibliography=missing_bib,
            unreferenced_evidence_ids=unreferenced_evidence,
            unsupported_claim_ids=unsupported_claims,
            contested_claims_missing_opposition=contested_missing_opp,
            grounded_claims_ratio=grounded_ratio,
            citation_traceability_score=citation_score,
            integrity_notes=integrity_notes,
            applicability_status="assessed",
        )

    # -----------------------------------------------------------------------
    # Dimension 6: Perspective Evidence Coverage
    # -----------------------------------------------------------------------

    def assess_perspective_coverage(
        self,
        passages: Sequence[EvidencePassage],
        passage_qualities: Dict[str, EvidencePassageQuality],
    ) -> Dict[str, PerspectiveEvidenceCoverage]:
        """Measure evidence distribution and average quality across investigated perspective stances."""
        coverage: Dict[str, PerspectiveEvidenceCoverage] = {}
        passages_by_stance: Dict[str, List[EvidencePassageQuality]] = defaultdict(list)

        for p in passages:
            stance_name = "general_inquiry"
            if p.perspective_stance is not None:
                stance_name = (
                    p.perspective_stance.value
                    if hasattr(p.perspective_stance, "value")
                    else str(p.perspective_stance)
                )
            qual = passage_qualities.get(p.evidence_id)
            if qual is not None:
                passages_by_stance[stance_name].append(qual)

        for stance, quals in passages_by_stance.items():
            count = len(quals)
            avg_score = round(sum(q.passage_quality_score for q in quals) / count, 4) if count > 0 else 0.0

            if count >= 4 and avg_score >= 0.60:
                tier = "comprehensive"
            elif count >= 2:
                tier = "adequate"
            elif count == 1:
                tier = "sparse"
            else:
                tier = "absent"

            coverage[stance] = PerspectiveEvidenceCoverage(
                stance_name=stance,
                passages_count=count,
                average_quality_score=avg_score,
                coverage_tier=tier,
            )

        return coverage

    # -----------------------------------------------------------------------
    # Orchestrating Assessment Method
    # -----------------------------------------------------------------------

    def assess(
        self,
        passages: Optional[Sequence[EvidencePassage]] = None,
        collection: Optional[EvaluatedEvidenceCollection] = None,
        knowledge: Optional[SynthesizedKnowledge] = None,
        report: Optional[ResearchReport] = None,
        claim_verification: Optional[Any] = None,
    ) -> EvidenceQualityAssessment:
        """Execute unified, deterministic evidence quality and citation integrity assessment.

        Gracefully handles missing, partial, or empty inputs without raising uncaught exceptions.
        """
        warnings: List[str] = []

        # Resolve passages sequence
        eval_passages: List[EvidencePassage] = []
        dup_clusters: Dict[str, List[Any]] = {}

        if passages is not None:
            eval_passages = list(passages)
        elif collection is not None:
            eval_passages = list(collection.passages)
            dup_clusters = collection.duplicate_clusters
            warnings.extend(collection.warnings)

        if not eval_passages:
            warnings.append("Assessment evaluated an empty evidence collection.")
            citation_audit = self.audit_citation_integrity(report, knowledge, [])
            empty_citation_score = (
                citation_audit.citation_traceability_score
                if citation_audit is not None and citation_audit.applicability_status == "assessed"
                else 0.0
            )
            return EvidenceQualityAssessment(
                overall_evidence_quality_score=0.0,
                citation_integrity_score=empty_citation_score,
                composite_reliability_score=0.0,
                corroboration_index=0.0,
                total_passages_evaluated=0,
                warnings=warnings,
                citation_audit=citation_audit,
                applicability_status="not_applicable_empty",
                semantic_verification_integrated=claim_verification is not None,
                semantic_citation_support_score=0.0,
                quality_dimensions={
                    "evidence_passages": {"score": 0.0, "denominator": 0, "applicable": False},
                    "citation_structural": {"score": empty_citation_score, "denominator": len(report.citations) if report else 0, "applicable": bool(report and report.citations)},
                    "semantic_citation_support": {"score": 0.0, "denominator": 0, "applicable": False},
                },
                research_quality_outcome="insufficient_evidence",
            )

        # 1. Redundancy & Corroboration Analysis
        redundancy_map, dup_of_map, cluster_size_map, corroboration_map = (
            self.analyze_redundancy_and_corroboration(eval_passages, dup_clusters)
        )

        # 2. Individual Passage Assessment
        passage_qualities: Dict[str, EvidencePassageQuality] = {}
        quality_counts = {"high": 0, "adequate": 0, "marginal": 0, "insufficient": 0}
        source_counts = {"primary": 0, "secondary": 0, "local_vault": 0, "indeterminate": 0}
        redundancy_counts = {"canonical_unique": 0, "exact_duplicates": 0, "near_duplicates": 0, "corroborating_sources": 0}

        for p in eval_passages:
            red_status = redundancy_map.get(p.evidence_id, RedundancyClassification.CANONICAL)
            dup_id = dup_of_map.get(p.evidence_id)
            c_size = cluster_size_map.get(p.evidence_id, 1)

            qual = self.assess_passage(p, redundancy_status=red_status, duplicate_of_id=dup_id, cluster_size=c_size)
            passage_qualities[p.evidence_id] = qual

            quality_counts[qual.quality_tier] += 1
            source_counts[qual.source_classification.value] += 1

            if red_status == RedundancyClassification.CANONICAL:
                redundancy_counts["canonical_unique"] += 1
            elif red_status == RedundancyClassification.EXACT_DUPLICATE:
                redundancy_counts["exact_duplicates"] += 1
            elif red_status == RedundancyClassification.NEAR_DUPLICATE_CONTENT:
                redundancy_counts["near_duplicates"] += 1

            if corroboration_map.get(p.evidence_id):
                redundancy_counts["corroborating_sources"] += 1

        # 3. Overall Evidence Quality Score
        total_p = len(eval_passages)
        avg_quality = round(sum(q.passage_quality_score for q in passage_qualities.values()) / total_p, 4)

        # 4. Corroboration Index: ratio of passages that have independent corroboration
        corroborated_count = sum(1 for p in eval_passages if len(corroboration_map.get(p.evidence_id, [])) > 0)
        corroboration_index = round(corroborated_count / total_p, 4) if total_p > 0 else 0.0

        # 5. Perspective Evidence Coverage
        perspective_coverage = self.assess_perspective_coverage(eval_passages, passage_qualities)

        # 6. Citation Integrity Audit (Structural)
        citation_audit = self.audit_citation_integrity(report, knowledge, eval_passages)
        citation_score = citation_audit.citation_traceability_score if citation_audit else 0.0

        # 7. Disaggregated Semantic Verification & Quality Dimensions (Phase 05)
        sem_integrated = claim_verification is not None
        sem_citation_score = 0.0
        quality_outcome = "unassessed"
        quality_dims: Dict[str, Any] = {
            "evidence_passages": {"score": avg_quality, "denominator": total_p, "applicable": True},
            "citation_structural": {
                "score": citation_score,
                "denominator": len(report.citations) if report else 0,
                "applicable": bool(report and report.citations),
            },
        }
        if claim_verification is not None:
            cv_dict = claim_verification if isinstance(claim_verification, dict) else claim_verification.model_dump(mode="json")
            sem_citation_score = float(cv_dict.get("semantic_citation_support_score", 0.0) or 0.0)
            total_stmts = int(cv_dict.get("total_statements_assessed", 0) or 0)
            calc_verifs = cv_dict.get("calculation_verifications") or []
            verified_calcs = sum(1 for c in calc_verifs if isinstance(c, dict) and c.get("verified"))
            inconsistencies = cv_dict.get("cross_section_inconsistencies") or []
            obj_ful = cv_dict.get("objective_fulfillment") or []
            fulfilled_objs = sum(1 for o in obj_ful if isinstance(o, dict) and o.get("fulfilled") == "fulfilled")
            quality_outcome = str(cv_dict.get("verification_sufficiency_outcome") or "partially_supported")
            quality_dims.update({
                "semantic_citation_support": {
                    "score": sem_citation_score,
                    "denominator": total_stmts,
                    "applicable": total_stmts > 0,
                },
                "calculation_reproducibility": {
                    "score": round(verified_calcs / float(len(calc_verifs)), 4) if calc_verifs else 0.0,
                    "denominator": len(calc_verifs),
                    "applicable": bool(calc_verifs),
                },
                "objective_fulfillment": {
                    "score": round(fulfilled_objs / float(len(obj_ful)), 4) if obj_ful else 0.0,
                    "denominator": len(obj_ful),
                    "applicable": bool(obj_ful),
                },
                "cross_section_consistency": {
                    "issues_count": len(inconsistencies),
                    "consistent": len(inconsistencies) == 0,
                },
                "verification_mode": cv_dict.get("verification_mode", "deterministic_offline"),
            })

        # 8. Composite Reliability Score (structural baseline preserved; semantic kept explicit & separate)
        composite_score = round((0.50 * avg_quality) + (0.50 * citation_score), 4)

        return EvidenceQualityAssessment(
            overall_evidence_quality_score=avg_quality,
            citation_integrity_score=citation_score,
            composite_reliability_score=composite_score,
            corroboration_index=corroboration_index,
            total_passages_evaluated=total_p,
            quality_distribution=quality_counts,
            source_classification_counts=source_counts,
            redundancy_summary=redundancy_counts,
            perspective_coverage=perspective_coverage,
            warnings=warnings,
            passage_assessments=passage_qualities,
            citation_audit=citation_audit,
            semantic_verification_integrated=sem_integrated,
            semantic_citation_support_score=sem_citation_score,
            quality_dimensions=quality_dims,
            research_quality_outcome=quality_outcome,
        )
