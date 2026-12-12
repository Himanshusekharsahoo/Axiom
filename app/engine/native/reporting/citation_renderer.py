"""AXIOM Native Citation Renderer and Resolver.

Manages inline citation markers, sequential citation numbering, bibliographic reference
formatting, and strict evidence reference validation without fabricating source metadata.
"""

from datetime import datetime, timezone
import logging
import re
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
from urllib.parse import urlparse

from app.engine.native.claim_dedup import claim_similarity_tokens
from app.engine.native.evidence.models import EvidencePassage
from app.engine.native.evidence.semantics import (
    is_index_or_toc_noise,
    is_non_propositional_or_walkthrough,
)
from app.engine.native.reporting.models import (
    ReportCitation,
    ReportParagraph,
    ReportValidationError,
)

logger = logging.getLogger("axiom.engine.native.reporting.citation_renderer")


class NativeCitationRenderer:
    """Manages citation numbering, inline markers, and reference list compilation."""

    def __init__(self, citation_style: str = "numeric") -> None:
        """Initialize citation renderer.

        Args:
            citation_style: Formatting style ('numeric', 'brackets', 'footnotes').
        """
        self.citation_style = citation_style
        # Maps evidence_id -> sequential citation_number (1-based)
        self._evidence_to_num: Dict[str, int] = {}
        # Maps canonical bibliographic key (URL or doc+page/chunk) -> sequential citation_number
        self._canonical_to_num: Dict[str, int] = {}
        # Stores ReportCitation objects by citation_number
        self._citations_by_num: Dict[int, ReportCitation] = {}
        self._next_citation_num: int = 1

    def clear(self) -> None:
        """Reset citation registry."""
        self._evidence_to_num.clear()
        self._canonical_to_num.clear()
        self._citations_by_num.clear()
        self._next_citation_num = 1

    @staticmethod
    def _canonical_source_key(
        *,
        source_type: Optional[str],
        url: Optional[str],
        document_id: Optional[str],
        chunk_id: Optional[str],
        page_number: Optional[int],
    ) -> Optional[str]:
        """Build canonical reference key so duplicate pointers to the same source consolidate cleanly."""
        if url and str(url).strip():
            raw_url = str(url).strip()
            parsed = urlparse(raw_url)
            if parsed.scheme in {"http", "https"} and parsed.netloc:
                path = parsed.path.rstrip("/") or "/"
                query = f"?{parsed.query}" if parsed.query else ""
                return f"web:{parsed.scheme.lower()}://{parsed.netloc.lower()}{path}{query}"
            return f"web:{raw_url.lower()}"

        if document_id and page_number is not None:
            return f"local:{document_id}:p{page_number}"
        if chunk_id:
            return f"chunk:{chunk_id}"
        return None

    def register_evidence(
        self,
        evidence_id: str,
        claim_id: Optional[str] = None,
        passage: Optional[EvidencePassage] = None,
        source_metadata: Optional[Dict[str, Any]] = None,
        claim_text: Optional[str] = None,
    ) -> int:
        """Register an evidence passage, assign a stable sequential number, and store metadata.

        Args:
            evidence_id: Unique evidence passage identifier.
            claim_id: Optional AtomicClaim identifier linked to this citation.
            passage: Optional EvidencePassage from E4/E5 for full provenance extraction.
            source_metadata: Optional dictionary of provenance metadata.

        Returns:
            Assigned citation_number (1-based).
        """
        clean_ev_id = evidence_id.strip()
        if not clean_ev_id:
            raise ReportValidationError("Cannot register citation with empty evidence_id.")

        if clean_ev_id in self._evidence_to_num:
            num = self._evidence_to_num[clean_ev_id]
            existing = self._citations_by_num[num]
            # Append claim_id if not present
            if claim_id and claim_id not in existing.claim_ids:
                updated_claims = list(existing.claim_ids) + [claim_id]
                self._citations_by_num[num] = existing.model_copy(update={"claim_ids": updated_claims})
            return num

        title = "Untitled Source"
        url = None
        domain = None
        source_type = None
        publication_date = None
        retrieved_at = None
        document_id = None
        chunk_id = None
        original_filename = None
        chunk_index = None
        page_number = None
        snippet = None
        retrieval_method = None
        provenance_meta: Dict[str, Any] = {}

        if passage is not None:
            title = passage.source.title
            url = passage.source.url
            domain = passage.source.domain
            source_type = (
                passage.source.source_type.value
                if hasattr(passage.source.source_type, "value")
                else str(passage.source.source_type)
            )
            publication_date = passage.source.publication_date
            retrieved_at = passage.source.retrieved_at
            snippet = self._supporting_snippet(passage.text, claim_text)
            retrieval_method = passage.retrieval_method or None
            if passage.source.document_id is not None:
                document_id = str(passage.source.document_id)
            if passage.source.chunk_id is not None:
                chunk_id = str(passage.source.chunk_id)

            src_prov = passage.source.provenance_metadata if isinstance(passage.source.provenance_metadata, dict) else {}
            raw_fname = src_prov.get("original_filename") or src_prov.get("filename")
            if isinstance(raw_fname, str) and raw_fname.strip():
                original_filename = raw_fname.strip()

            raw_chunk_idx = src_prov.get("chunk_index")
            if isinstance(raw_chunk_idx, int) and not isinstance(raw_chunk_idx, bool) and raw_chunk_idx >= 0:
                chunk_index = raw_chunk_idx

            nested_meta = src_prov.get("metadata") if isinstance(src_prov.get("metadata"), dict) else {}
            raw_page = src_prov.get("page_number")
            if raw_page is None:
                raw_page = nested_meta.get("page_number")
            if raw_page is None:
                raw_page = nested_meta.get("page")
            if isinstance(raw_page, int) and not isinstance(raw_page, bool) and raw_page >= 1:
                page_number = raw_page
            elif isinstance(raw_page, str) and raw_page.strip().isdigit() and int(raw_page.strip()) >= 1:
                page_number = int(raw_page.strip())

            provenance_meta = {
                k: v
                for k, v in {
                    "source_type": source_type,
                    "document_id": document_id,
                    "chunk_id": chunk_id,
                    "original_filename": original_filename,
                    "chunk_index": chunk_index,
                    "page_number": page_number,
                    "retrieval_method": passage.retrieval_method,
                    "publication_date": publication_date if source_type == "web" else None,
                    "retrieved_at": retrieved_at.isoformat() if source_type == "web" and retrieved_at else None,
                }.items()
                if v is not None
            }
        elif source_metadata is not None:
            title = source_metadata.get("title") or source_metadata.get("source_title") or "Untitled Source"
            url = source_metadata.get("url") or source_metadata.get("source_url")
            domain = source_metadata.get("domain") or source_metadata.get("source_domain")
            source_type = source_metadata.get("source_type")
            publication_date = source_metadata.get("publication_date")
            retrieved_at = source_metadata.get("retrieved_at")
            if isinstance(retrieved_at, str):
                try:
                    retrieved_at = datetime.fromisoformat(retrieved_at.replace("Z", "+00:00"))
                except ValueError:
                    retrieved_at = None
            document_id = source_metadata.get("document_id")
            chunk_id = source_metadata.get("chunk_id")
            original_filename = source_metadata.get("original_filename") or source_metadata.get("filename")
            chunk_index = source_metadata.get("chunk_index")
            page_number = source_metadata.get("page_number")
            snippet = source_metadata.get("snippet")
            retrieval_method = source_metadata.get("retrieval_method")

        canon_key = self._canonical_source_key(
            source_type=source_type,
            url=url,
            document_id=document_id,
            chunk_id=chunk_id,
            page_number=page_number,
        )
        if canon_key and canon_key in self._canonical_to_num:
            existing_num = self._canonical_to_num[canon_key]
            self._evidence_to_num[clean_ev_id] = existing_num
            existing = self._citations_by_num[existing_num]
            updated_claims = list(existing.claim_ids)
            if claim_id and claim_id not in updated_claims:
                updated_claims.append(claim_id)
            updated_meta = dict(existing.provenance_metadata or {})
            consolidated = list(updated_meta.get("consolidated_evidence_ids") or [existing.evidence_id])
            if clean_ev_id not in consolidated:
                consolidated.append(clean_ev_id)
            updated_meta["consolidated_evidence_ids"] = consolidated

            new_snippet = existing.snippet
            if (
                snippet
                and not is_index_or_toc_noise(snippet)
                and (not existing.snippet or is_index_or_toc_noise(existing.snippet))
            ):
                new_snippet = snippet
            self._citations_by_num[existing_num] = existing.model_copy(
                update={
                    "claim_ids": updated_claims,
                    "snippet": new_snippet,
                    "publication_date": existing.publication_date or publication_date,
                    "retrieved_at": existing.retrieved_at or retrieved_at,
                    "provenance_metadata": updated_meta,
                }
            )
            return existing_num

        num = self._next_citation_num
        self._next_citation_num += 1
        self._evidence_to_num[clean_ev_id] = num
        if canon_key:
            self._canonical_to_num[canon_key] = num

        marker = self.format_inline_marker([num])
        claim_ids = [claim_id] if claim_id else []

        citation = ReportCitation(
            citation_number=num,
            marker=marker,
            evidence_id=clean_ev_id,
            claim_ids=claim_ids,
            title=title,
            url=url,
            domain=domain,
            source_type=source_type,
            publication_date=publication_date,
            retrieved_at=retrieved_at if source_type == "web" else None,
            document_id=document_id,
            chunk_id=chunk_id,
            original_filename=original_filename,
            chunk_index=chunk_index,
            page_number=page_number,
            snippet=snippet,
            verification_status="evidence_linked",
            retrieval_method=retrieval_method,
            provenance_metadata=provenance_meta,
        )
        self._citations_by_num[num] = citation
        return num

    @staticmethod
    def _supporting_snippet(source_text: str, claim_text: Optional[str]) -> str:
        """Select a verbatim, substantive source sentence relevant to the cited claim."""
        if not source_text:
            return ""

        # Split along sentence boundaries OR blank-line / newline boundaries following TOC lines
        # while maintaining exact character offsets into source_text.
        raw_spans: List[Tuple[int, int]] = []
        start = 0
        for match in re.finditer(r"(?:\n{2,}|(?<=[.!?])\s+(?=[A-Z0-9\u201c\"'])|(?<=Section\s)\b|\n(?=\d+\.\d+|Section\s|Chapter\s))", source_text):
            # Ignore dummy lookahead inside "Section " - split cleanly on \n or sentence boundaries
            if match.group(0) == "":
                continue
            if source_text[start:match.start()].strip():
                raw_spans.append((start, match.start()))
            start = match.end()
        if source_text[start:].strip():
            raw_spans.append((start, len(source_text)))

        # Advance leading offset `a` past any non-propositional / TOC header lines inside a multi-line span
        candidates: List[Tuple[int, int, str]] = []
        for raw_a, raw_b in raw_spans:
            a, b = raw_a, raw_b
            while a < b:
                nl = source_text.find("\n", a, b)
                if nl == -1:
                    break
                line = source_text[a:nl].strip()
                if (
                    not line
                    or is_index_or_toc_noise(line)
                    or is_non_propositional_or_walkthrough(line)
                    or re.search(r"\.{3,}|(?:\s\.){3,}", line)
                ):
                    a = nl + 1
                else:
                    break
            seg = source_text[a:b].strip()
            if (
                len(seg) >= 15
                and not is_index_or_toc_noise(seg)
                and not is_non_propositional_or_walkthrough(seg)
                and not re.search(r"\.{3,}|(?:\s\.){3,}", seg)
            ):
                # Trim leading whitespace without altering verbatim slice
                while a < b and source_text[a].isspace():
                    a += 1
                while b > a and source_text[b - 1].isspace():
                    b -= 1
                if b > a:
                    candidates.append((a, b, source_text[a:b]))

        # Secondary line-by-line scan if coarse spans got merged across single newlines
        if not candidates:
            pos = 0
            for raw_line in source_text.splitlines(keepends=True):
                line_clean = raw_line.strip()
                if (
                    len(line_clean) >= 20
                    and not is_index_or_toc_noise(line_clean)
                    and not is_non_propositional_or_walkthrough(line_clean)
                    and not re.search(r"\.{3,}|(?:\s\.){3,}", line_clean)
                ):
                    la = source_text.find(line_clean, pos)
                    if la >= 0:
                        candidates.append((la, la + len(line_clean), line_clean))
                pos += len(raw_line)

        if not candidates:
            return source_text[:200]

        if claim_text:
            claim_tokens = claim_similarity_tokens(claim_text)
            ranked = []
            for index, (a, b, sentence) in enumerate(candidates):
                tokens = claim_similarity_tokens(sentence)
                overlap = len(claim_tokens & tokens)
                if overlap >= 2:
                    ranked.append((overlap / max(1, len(claim_tokens)), overlap, -index, a, b, sentence))
            if ranked:
                selected = max(ranked)[-1]
                return selected[:200]

        # Prefer a substantive source sentence over any leading index/TOC prefix.
        return candidates[0][2][:200]

    @staticmethod
    def deduplicate_inline_markers(text: str) -> str:
        """Collapse repeated adjacent citation markers such as '[1][1]' or '[1] [1]'."""
        if not text:
            return text
        cleaned = re.sub(r"(\[\^?\d+(?:,\s*\d+)*\])(?:\s*\1)+", r"\1", text)
        def _dedupe_group(match: re.Match[str]) -> str:
            nums = []
            seen: Set[int] = set()
            for part in match.group(1).split(","):
                n = int(part.strip())
                if n not in seen:
                    seen.add(n)
                    nums.append(n)
            nums.sort()
            return f"[{', '.join(str(n) for n in nums)}]"
        cleaned = re.sub(r"\[(\d+(?:,\s*\d+)+)\]", _dedupe_group, cleaned)
        return cleaned

    def get_citation_number(self, evidence_id: str) -> Optional[int]:
        """Lookup existing citation number for an evidence ID."""
        return self._evidence_to_num.get(evidence_id.strip())

    def format_inline_marker(self, numbers: Sequence[int]) -> str:
        """Format inline marker for a sequence of citation numbers."""
        if not numbers:
            return ""
        sorted_nums = sorted(list(set(numbers)))
        if self.citation_style == "footnotes":
            return "".join(f"[^{n}]" for n in sorted_nums)
        # default numeric: [1] or [1, 2]
        return f"[{', '.join(str(n) for n in sorted_nums)}]"

    def get_all_citations(self) -> List[ReportCitation]:
        """Return all registered citations ordered by citation number."""
        return [self._citations_by_num[n] for n in sorted(self._citations_by_num.keys())]

    def render_references_section(self) -> str:
        """Render markdown text for the References section."""
        citations = self.get_all_citations()
        if not citations:
            return ""

        lines = ["## References\n"]
        for c in citations:
            if self.citation_style == "footnotes":
                date_str = f" ({c.publication_date})" if c.publication_date else ""
                retrieved_str = (
                    f" Retrieved {c.retrieved_at.astimezone(timezone.utc).isoformat(timespec='seconds')} UTC."
                    if c.retrieved_at else ""
                )
                url_str = f" {c.url}" if c.url else ""
                lines.append(f"[^{c.citation_number}]: {c.title}{date_str}{retrieved_str}{url_str}\n")
            else:
                lines.append(f"{c.format_reference(self.citation_style)}\n")
        return "\n".join(lines)

    # -----------------------------------------------------------------------
    # Validation & Integrity Checks
    # -----------------------------------------------------------------------

    def validate_citation_integrity(
        self,
        paragraphs: Sequence[ReportParagraph],
        known_evidence_ids: Set[str],
        known_claim_ids: Optional[Set[str]] = None,
    ) -> Tuple[List[str], List[str], List[int], List[int]]:
        """Verify evidential grounding, orphan citations, and missing markers.

        Returns:
            Tuple of (errors, warnings, orphaned_citations, missing_markers).
        """
        errors: List[str] = []
        warnings: List[str] = []

        all_registered_nums = set(self._citations_by_num.keys())
        cited_nums_in_paragraphs: Set[int] = set()

        for p in paragraphs:
            # 1. Verify cited evidence IDs exist in known evidence pool
            for ev_id in p.evidence_ids:
                if ev_id not in known_evidence_ids:
                    errors.append(f"Paragraph '{p.paragraph_id}' references unknown evidence ID '{ev_id}'.")

            # 2. Verify cited claim IDs exist in known claims pool
            if known_claim_ids is not None:
                for cid in p.claim_ids:
                    if cid not in known_claim_ids:
                        errors.append(f"Paragraph '{p.paragraph_id}' references unknown claim ID '{cid}'.")

            # 3. Collect citation numbers cited in paragraphs
            for cnum in p.citation_numbers:
                cited_nums_in_paragraphs.add(cnum)
                if cnum not in all_registered_nums:
                    errors.append(
                        f"Paragraph '{p.paragraph_id}' cites citation number [{cnum}] which is missing from references."
                    )

            # 4. Check inline marker syntax matching and duplicate inline markers
            inline_matches = re.findall(r"\[(?:\^)?(\d+)\]", p.text)
            for m in inline_matches:
                num = int(m)
                if num not in all_registered_nums:
                    errors.append(
                        f"Inline citation marker [{num}] in paragraph '{p.paragraph_id}' has no registered reference."
                    )
            if re.search(r"(\[\^?\d+(?:,\s*\d+)*\])\s*\1\b", p.text):
                warnings.append(
                    f"Paragraph '{p.paragraph_id}' contains adjacent duplicate citation markers."
                )
            for group in re.findall(r"\[(\d+(?:,\s*\d+)+)\]", p.text):
                nums_in_group = [int(x.strip()) for x in group.split(",")]
                if len(nums_in_group) != len(set(nums_in_group)):
                    warnings.append(
                        f"Paragraph '{p.paragraph_id}' contains duplicate numbers inside citation marker '[{group}]'."
                    )

        # 5. Detect orphaned citations (in reference list but never cited in any paragraph)
        orphaned = sorted(list(all_registered_nums - cited_nums_in_paragraphs))
        for o_num in orphaned:
            warnings.append(
                f"Citation [{o_num}] ('{self._citations_by_num[o_num].title}') is registered in references but never cited in text."
            )

        # 6. Verify each registered citation's evidence_id exists in known evidence pool
        for num, c in self._citations_by_num.items():
            if c.evidence_id not in known_evidence_ids:
                errors.append(
                    f"Citation [{num}] cites nonexistent evidence ID '{c.evidence_id}'."
                )

        missing_markers = sorted(list(cited_nums_in_paragraphs - all_registered_nums))
        return errors, warnings, orphaned, missing_markers
