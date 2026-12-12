"""AXIOM Deterministic Lexical Retrieval Service for Mock Mode.

Implements tenant- and project-scoped deterministic BM25 + lexical term coverage
retrieval over indexed DocumentChunk records without relying on random hash-based
mock vector cosine similarities or introducing database migrations.
"""

from __future__ import annotations

import collections
from dataclasses import dataclass
import logging
import math
import re
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple, Union
import uuid

from sqlalchemy import and_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError
from app.db.models.documents import Document, DocumentChunk
from app.db.session import set_workspace_context
from app.services.retrieval.attribution import (
    extract_page_number,
    read_pdf_title_cached,
    resolve_document_attribution,
)
from app.services.retrieval.vector_search import (
    RetrievalError,
    RetrievalValidationError,
    RetrievedPassage,
    _sanitize_metadata,
)

logger = logging.getLogger("axiom.services.retrieval.lexical_search")

# Calibrated minimum lexical relevance gate [0.0, 1.0].
# Empirical calibration across 15,313 indexed reference chunks:
# - Relevant multi-term PostgreSQL/MySQL queries score 0.60 - 0.91.
# - Focused research questions score 0.31 - 0.46.
# - Unrelated/off-topic queries score <= 0.26 (or 0 matches).
DEFAULT_MIN_LEXICAL_SCORE: float = 0.30

_STOPWORDS: Set[str] = {
    "a", "an", "the", "and", "or", "of", "in", "on", "at", "to", "for", "with", "by",
    "from", "into", "as", "is", "are", "was", "were", "be", "been", "being", "have",
    "has", "had", "do", "does", "did", "what", "how", "why", "when", "where", "which",
    "who", "whom", "whose", "this", "that", "these", "those", "it", "its", "they",
    "them", "their", "we", "our", "you", "your", "can", "could", "should", "would",
    "may", "might", "will", "shall", "than", "then", "very", "only", "also", "more",
    "most", "some", "any", "each", "all", "both", "such", "about", "between", "through",
    "during", "before", "after", "under", "above", "below", "not", "no", "arise",
    "concerning", "explain", "using", "used", "based",
}

_TOKEN_RX = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def tokenize_lexical_text(text: str) -> List[str]:
    """Extract lowercase alphanumeric and hyphen-split tokens for deterministic matching."""
    if not text:
        return []
    tokens: List[str] = []
    for match in _TOKEN_RX.findall(text.lower()):
        tokens.append(match)
        if "-" in match:
            tokens.extend(part for part in match.split("-") if len(part) >= 2)
    return tokens


def extract_query_terms(query: str) -> List[str]:
    """Extract deduplicated substantive query terms preserving order."""
    raw = tokenize_lexical_text(query)
    terms = list(dict.fromkeys(t for t in raw if len(t) >= 2 and t not in _STOPWORDS))
    if not terms:
        terms = list(dict.fromkeys(t for t in raw if len(t) >= 2))
    return terms


@dataclass(frozen=True)
class LexicalSearchResult:
    """Typed container for deterministic lexical retrieval results and gate diagnostics."""

    passages: List[RetrievedPassage]
    total_matched: int
    total_candidates_evaluated: int
    rejected_below_threshold: int
    query: str
    retrieval_method: str = "lexical_bm25"
    min_score_threshold: float = DEFAULT_MIN_LEXICAL_SCORE


@dataclass
class _CorpusIndex:
    """In-memory inverted BM25 index scoped to one (session, workspace, project)."""

    rows: List[Any]
    doc_lens: List[int]
    avgdl: float
    inverted: Dict[str, List[Tuple[int, int]]]


def _build_corpus_index(rows: Sequence[Any]) -> _CorpusIndex:
    inverted: Dict[str, List[Tuple[int, int]]] = collections.defaultdict(list)
    doc_lens: List[int] = []
    for idx, row in enumerate(rows):
        toks = tokenize_lexical_text(row.chunk_text or "")
        doc_lens.append(len(toks))
        for term, freq in collections.Counter(toks).items():
            inverted[term].append((idx, freq))
    avgdl = (sum(doc_lens) / float(len(rows))) if rows else 1.0
    return _CorpusIndex(
        rows=list(rows),
        doc_lens=doc_lens,
        avgdl=max(1.0, avgdl),
        inverted=dict(inverted),
    )


class NativeLexicalSearchService:
    """Tenant-isolated deterministic BM25 + lexical coverage search for Mock Mode."""

    def __init__(self, use_session_cache: bool = True) -> None:
        self._use_session_cache = use_session_cache
        self._corpus_cache: Dict[Tuple[int, uuid.UUID, Optional[uuid.UUID]], _CorpusIndex] = {}

    def clear_cache(self) -> None:
        """Clear cached corpus indices."""
        self._corpus_cache.clear()

    async def search_async(
        self,
        session: AsyncSession,
        workspace_id: Union[uuid.UUID, str],
        query: str,
        project_id: Optional[Union[uuid.UUID, str]] = None,
        top_k: int = 5,
        min_score: Optional[float] = DEFAULT_MIN_LEXICAL_SCORE,
        enforce_workspace_context: bool = True,
        exclude_chunk_ids: Optional[Sequence[Union[uuid.UUID, str]]] = None,
        allowed_document_ids: Optional[Sequence[uuid.UUID]] = None,
    ) -> LexicalSearchResult:
        """Execute deterministic lexical BM25 retrieval scoped to workspace and project."""
        ws_uuid = self._validate_uuid(workspace_id, "workspace_id")
        proj_uuid = self._validate_uuid(project_id, "project_id") if project_id is not None else None

        if not isinstance(query, str) or not query.strip():
            raise RetrievalValidationError("Query string must be a non-empty, non-whitespace string.")
        if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1 or top_k > 100:
            raise RetrievalValidationError(f"top_k must be an integer between 1 and 100 (got {top_k}).")

        effective_min_score = DEFAULT_MIN_LEXICAL_SCORE if min_score is None else float(min_score)
        if effective_min_score < 0.0 or effective_min_score > 1.0:
            raise RetrievalValidationError(
                f"min_score must be between 0.0 and 1.0 (got {effective_min_score})."
            )

        if enforce_workspace_context:
            try:
                await set_workspace_context(session, ws_uuid)
            except Exception as exc:
                logger.error("Failed to set workspace context for lexical retrieval (%s): %s", ws_uuid, exc)
                raise RetrievalError(f"Failed to set workspace security context: {exc}") from exc

        cache_key = (id(session), ws_uuid, proj_uuid)
        corpus = self._corpus_cache.get(cache_key) if self._use_session_cache else None

        if corpus is None:
            try:
                stmt = (
                    select(
                        DocumentChunk.id.label("chunk_id"),
                        DocumentChunk.document_id,
                        Document.title.label("document_title"),
                        Document.original_filename.label("document_filename"),
                        Document.file_type.label("document_file_type"),
                        DocumentChunk.chunk_index,
                        DocumentChunk.chunk_text,
                        DocumentChunk.token_count,
                        DocumentChunk.workspace_id,
                        Document.project_id,
                        DocumentChunk.chunk_metadata,
                    )
                    .join(
                        Document,
                        and_(
                            DocumentChunk.document_id == Document.id,
                            DocumentChunk.workspace_id == Document.workspace_id,
                        ),
                    )
                    .where(
                        DocumentChunk.workspace_id == ws_uuid,
                        DocumentChunk.deleted_at.is_(None),
                        Document.workspace_id == ws_uuid,
                        Document.deleted_at.is_(None),
                        Document.parsing_status == "completed",
                    )
                    .order_by(DocumentChunk.chunk_index.asc(), DocumentChunk.id.asc())
                )
                if allowed_document_ids is not None:
                    stmt = stmt.where(Document.id.in_(allowed_document_ids))
                elif proj_uuid is not None:
                    stmt = stmt.where(Document.project_id == proj_uuid)

                res = await session.execute(stmt)
                rows = res.all()
            except SQLAlchemyError as exc:
                logger.error("Database error executing lexical retrieval: %s", exc, exc_info=True)
                raise RetrievalError(f"Database error during lexical retrieval: {exc}") from exc

            corpus = _build_corpus_index(rows)
            if self._use_session_cache:
                self._corpus_cache[cache_key] = corpus

        if not corpus.rows:
            return LexicalSearchResult(
                passages=[],
                total_matched=0,
                total_candidates_evaluated=0,
                rejected_below_threshold=0,
                query=query.strip(),
                min_score_threshold=effective_min_score,
            )

        q_terms = extract_query_terms(query)
        if not q_terms:
            return LexicalSearchResult(
                passages=[],
                total_matched=0,
                total_candidates_evaluated=len(corpus.rows),
                rejected_below_threshold=0,
                query=query.strip(),
                min_score_threshold=effective_min_score,
            )

        num_docs = len(corpus.rows)
        idfs: Dict[str, float] = {}
        for term in q_terms:
            df = len(corpus.inverted.get(term, ()))
            raw_idf = math.log(1.0 + (num_docs - df + 0.5) / (df + 0.5))
            idfs[term] = max(0.25, raw_idf)

        # Normalize long natural-language questions against top-6 substantive terms so
        # verbose planner questions remain matchable without admitting weak 1-term noise.
        eff_n = min(len(q_terms), 6)
        top_idfs = sorted(idfs.values(), reverse=True)[:eff_n]
        eff_total_idf = max(1e-9, sum(top_idfs))
        k1, b = 1.5, 0.75
        max_bm25 = eff_total_idf * (k1 + 1.0)

        cand_bm25: Dict[int, float] = collections.defaultdict(float)
        cand_idf: Dict[int, float] = collections.defaultdict(float)
        cand_hits: Dict[int, int] = collections.defaultdict(int)

        for term in q_terms:
            postings = corpus.inverted.get(term)
            if not postings:
                continue
            idf = idfs[term]
            for idx, freq in postings:
                dl = corpus.doc_lens[idx]
                bm = idf * ((freq * (k1 + 1.0)) / (freq + k1 * (1.0 - b + b * dl / corpus.avgdl)))
                cand_bm25[idx] += bm
                cand_idf[idx] += idf
                cand_hits[idx] += 1

        min_hits = 1 if len(q_terms) == 1 else (2 if len(q_terms) <= 6 else 3)

        excluded_chunk_strs: Set[str] = {
            str(cid).strip().lower()
            for cid in (exclude_chunk_ids or ())
            if cid is not None and str(cid).strip()
        }

        qualified: List[Tuple[float, int, str, Any]] = []
        rejected_count = 0

        for idx, hits in cand_hits.items():
            row = corpus.rows[idx]
            if excluded_chunk_strs and str(row.chunk_id).lower() in excluded_chunk_strs:
                continue
            if hits < min_hits:
                rejected_count += 1
                continue

            idf_cov = min(1.0, cand_idf[idx] / eff_total_idf)
            tf_sat = min(1.0, cand_bm25[idx] / max_bm25)
            term_cov = min(1.0, hits / float(eff_n))
            score = round(min(1.0, max(0.0, 0.55 * idf_cov + 0.30 * tf_sat + 0.15 * term_cov)), 6)

            if score < effective_min_score:
                rejected_count += 1
                continue

            qualified.append((score, row.chunk_index, str(row.chunk_id), row))

        # Deterministic descending score, then ascending chunk_index and chunk_id
        qualified.sort(key=lambda item: (-item[0], item[1], item[2]))
        selected = qualified[:top_k]

        passages: List[RetrievedPassage] = []
        pdf_title_cache: Dict[uuid.UUID, Optional[str]] = {}
        for score, _chunk_idx, _cid_str, row in selected:
            doc_id = row.document_id
            if doc_id not in pdf_title_cache:
                file_type = getattr(row, "document_file_type", None) or "pdf"
                pdf_title_cache[doc_id] = read_pdf_title_cached(
                    str(row.workspace_id),
                    str(row.project_id),
                    str(doc_id),
                    file_type,
                )

            resolved_title = resolve_document_attribution(
                stored_title=row.document_title,
                original_filename=row.document_filename,
                pdf_title=pdf_title_cache[doc_id],
            )
            sanitized_meta = _sanitize_metadata(row.chunk_metadata)
            page_num = extract_page_number(sanitized_meta)
            if page_num is not None and "page_number" not in sanitized_meta:
                sanitized_meta["page_number"] = page_num

            passages.append(
                RetrievedPassage(
                    chunk_id=row.chunk_id,
                    document_id=doc_id,
                    document_title=resolved_title,
                    document_filename=row.document_filename,
                    chunk_index=row.chunk_index,
                    text=row.chunk_text,
                    distance=round(max(0.0, 1.0 - score), 6),
                    similarity_score=score,
                    token_count=row.token_count,
                    workspace_id=row.workspace_id,
                    project_id=row.project_id,
                    chunk_metadata=sanitized_meta,
                )
            )

        return LexicalSearchResult(
            passages=passages,
            total_matched=len(passages),
            total_candidates_evaluated=len(cand_hits),
            rejected_below_threshold=rejected_count,
            query=query.strip(),
            min_score_threshold=effective_min_score,
        )

    @staticmethod
    def _validate_uuid(val: Any, field_name: str) -> uuid.UUID:
        if isinstance(val, uuid.UUID):
            return val
        if isinstance(val, str):
            try:
                return uuid.UUID(val)
            except (ValueError, AttributeError):
                pass
        raise RetrievalValidationError(f"Invalid {field_name}: expected valid UUID (got {val!r}).")
