"""Deterministic application-level document attribution and location provenance helpers.

Resolves trustworthy document display titles from already-available metadata
(extracted PDF metadata, authoritative original filename, and stored database title)
without modifying PostgreSQL records or hardcoding document identifiers.
"""

from __future__ import annotations

from functools import lru_cache
import logging
from pathlib import Path
import re
from typing import Any, Dict, Optional, Set
import uuid

logger = logging.getLogger("axiom.services.retrieval.attribution")

# Tokens describing paper format, packaging, compression, or generic placeholders
# rather than document subject identity.
_FORMAT_OR_GENERIC_TOKENS: Set[str] = {
    "a4",
    "letter",
    "pdf",
    "docx",
    "txt",
    "md",
    "doc",
    "docs",
    "document",
    "documents",
    "file",
    "untitled",
    "source",
    "unknown",
    "en",
    "us",
    "compressed",
    "compressed2",
    "final",
    "draft",
    "copy",
    "part",
    "vol",
    "volume",
    "upload",
    "uploaded",
}

_GENERIC_TITLES: Set[str] = {
    "",
    "untitled",
    "untitled source",
    "untitled document",
    "document",
    "source",
    "unknown",
    "unknown source",
    "workspace document",
}

_TOKEN_RX = re.compile(r"[a-z0-9]+")


def _subject_tokens(text: Optional[str]) -> Set[str]:
    """Extract normalized subject-bearing alphanumeric tokens from a title or filename."""
    if not text or not isinstance(text, str):
        return set()
    stem = Path(text.strip()).stem if "." in text.strip() else text.strip()
    tokens = {
        tok
        for tok in _TOKEN_RX.findall(stem.lower())
        if len(tok) >= 2 and tok not in _FORMAT_OR_GENERIC_TOKENS
    }
    return tokens


def _looks_like_identifier_slug(title: str) -> bool:
    """Return True when title resembles a filename or version slug rather than prose."""
    cleaned = title.strip()
    if not cleaned:
        return False
    return " " not in cleaned and ("-" in cleaned or "_" in cleaned or any(c.isdigit() for c in cleaned))


def _is_generic_text(value: Optional[str]) -> bool:
    if not value or not isinstance(value, str):
        return True
    cleaned = value.strip().lower()
    if cleaned in _GENERIC_TITLES:
        return True
    return len(_subject_tokens(cleaned)) == 0


def resolve_document_attribution(
    stored_title: Optional[str],
    original_filename: Optional[str],
    pdf_title: Optional[str] = None,
) -> str:
    """Resolve authoritative display title without mutating database records.

    Preserves valid stored titles while protecting reports and citations from
    mismatched or misleading stored titles (e.g. when a stored filename-like
    title names a different document than its actual PDF metadata and original
    filename). Never fabricates domain or product titles when metadata is empty.
    """
    clean_stored = (stored_title or "").strip()
    clean_filename = (original_filename or "").strip()
    clean_pdf_title = (pdf_title or "").strip()

    stored_tokens = _subject_tokens(clean_stored)
    filename_tokens = _subject_tokens(clean_filename)
    pdf_tokens = _subject_tokens(clean_pdf_title)

    authoritative_pdf = clean_pdf_title if not _is_generic_text(clean_pdf_title) else ""
    filename_stem = Path(clean_filename).stem if clean_filename else ""
    authoritative_filename = filename_stem if not _is_generic_text(filename_stem) else ""

    # 1. Missing or generic placeholder stored title -> use authoritative metadata
    if _is_generic_text(clean_stored):
        return authoritative_pdf or authoritative_filename or clean_stored or "Untitled Document"

    # 2. Check explicit conflict against PDF metadata / original filename
    has_pdf_conflict = bool(
        authoritative_pdf
        and stored_tokens
        and pdf_tokens
        and not (stored_tokens & pdf_tokens)
        and (not filename_tokens or not (stored_tokens & filename_tokens))
    )
    has_filename_slug_conflict = bool(
        authoritative_filename
        and _looks_like_identifier_slug(clean_stored)
        and stored_tokens
        and filename_tokens
        and not (stored_tokens & filename_tokens)
    )

    if has_pdf_conflict or has_filename_slug_conflict:
        return authoritative_pdf or authoritative_filename or clean_filename

    return clean_stored


def extract_page_number(chunk_metadata: Optional[Dict[str, Any]]) -> Optional[int]:
    """Extract an authentic 1-based page number from chunk metadata if present."""
    if not isinstance(chunk_metadata, dict):
        return None
    raw = chunk_metadata.get("page_number")
    if raw is None:
        raw = chunk_metadata.get("page")
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw >= 1 else None
    if isinstance(raw, str) and raw.strip().isdigit():
        parsed = int(raw.strip())
        return parsed if parsed >= 1 else None
    return None


@lru_cache(maxsize=256)
def read_pdf_title_cached(
    workspace_id_str: str,
    project_id_str: str,
    document_id_str: str,
    file_type: str = "pdf",
) -> Optional[str]:
    """Safely read PDF /Title metadata from local durable storage if accessible.

    Returns None gracefully when the file is absent (e.g. unit tests) or unreadable.
    """
    if (file_type or "").strip().lower() != "pdf":
        return None
    try:
        from pypdf import PdfReader
        from app.services.storage import DocumentStorageService

        ws_uuid = uuid.UUID(workspace_id_str)
        proj_uuid = uuid.UUID(project_id_str)
        doc_uuid = uuid.UUID(document_id_str)
        file_path = DocumentStorageService.resolve_document_path(ws_uuid, proj_uuid, doc_uuid, ".pdf")
        if not file_path.exists() or not file_path.is_file():
            return None
        reader = PdfReader(str(file_path))
        meta = reader.metadata
        if not meta:
            return None
        raw_title = meta.get("/Title")
        if raw_title is None:
            return None
        title = str(raw_title).strip()
        return title if title else None
    except Exception as exc:
        logger.debug("Skipping PDF metadata title lookup for document %s: %s", document_id_str, exc)
        return None
