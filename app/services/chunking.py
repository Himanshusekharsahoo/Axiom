"""Storm AI Deterministic Document Chunking Engine.

Splits extracted document sections into deterministic, non-empty text chunks
with configurable token limits, bounded overlap, and provenance metadata tracking.
Uses OpenAI cl100k_base BPE tokenization for exact token counts.
"""

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import tiktoken

from app.core.config import settings
from app.services.document_extractors import ExtractedDocument, ExtractedSection

logger = logging.getLogger("storm_ai.chunking")


@dataclass
class TextChunk:
    """Represents an individual text chunk ready for vector embedding and persistence."""

    chunk_index: int
    chunk_text: str
    token_count: int
    metadata: Dict[str, Any] = field(default_factory=dict)


class DeterministicChunker:
    """Configurable, deterministic text chunker with token-level sliding windows and metadata preservation."""

    def __init__(
        self,
        max_chunk_size: Optional[int] = None,
        chunk_overlap: Optional[int] = None,
        encoding_name: str = "cl100k_base",
    ):
        self.max_chunk_size = max_chunk_size or settings.DOCUMENT_CHUNK_SIZE
        self.chunk_overlap = chunk_overlap or settings.DOCUMENT_CHUNK_OVERLAP

        if self.chunk_overlap >= self.max_chunk_size:
            raise ValueError(
                f"chunk_overlap ({self.chunk_overlap}) must be strictly less than max_chunk_size ({self.max_chunk_size})"
            )

        try:
            self._encoder = tiktoken.get_encoding(encoding_name)
        except Exception:
            logger.warning("Could not load tiktoken %s encoding; falling back to cl100k_base", encoding_name)
            self._encoder = tiktoken.get_encoding("cl100k_base")

    def count_tokens(self, text: str) -> int:
        """Count exact tokens for a given string."""
        if not text:
            return 0
        return len(self._encoder.encode(text, disallowed_special=()))

    def chunk_document(
        self,
        doc: ExtractedDocument,
        base_metadata: Optional[Dict[str, Any]] = None,
    ) -> List[TextChunk]:
        """Split an ExtractedDocument into an ordered list of TextChunks.

        Maintains section/page provenance while adhering strictly to chunk size and overlap boundaries.
        Guarantees deterministic chunk ordering and avoids duplicate or empty chunks.
        """
        chunks: List[TextChunk] = []
        chunk_idx = 0
        base_meta = base_metadata or {}

        step_size = self.max_chunk_size - self.chunk_overlap

        for sec_idx, section in enumerate(doc.sections):
            sec_text = section.text.strip()
            if not sec_text:
                continue

            sec_tokens = self._encoder.encode(sec_text, disallowed_special=())
            total_tokens = len(sec_tokens)

            if total_tokens == 0:
                continue

            # If section fits within max chunk size, keep it whole
            if total_tokens <= self.max_chunk_size:
                chunk_meta = {
                    **base_meta,
                    **section.metadata,
                    "section_index": sec_idx,
                    "token_start": 0,
                    "token_end": total_tokens,
                }
                chunks.append(
                    TextChunk(
                        chunk_index=chunk_idx,
                        chunk_text=sec_text,
                        token_count=total_tokens,
                        metadata=chunk_meta,
                    )
                )
                chunk_idx += 1
            else:
                # Sliding window chunking over token sequence
                token_start = 0
                while token_start < total_tokens:
                    token_end = min(token_start + self.max_chunk_size, total_tokens)
                    token_slice = sec_tokens[token_start:token_end]

                    if not token_slice:
                        break

                    chunk_text = self._encoder.decode(token_slice).strip()
                    if chunk_text:
                        chunk_meta = {
                            **base_meta,
                            **section.metadata,
                            "section_index": sec_idx,
                            "token_start": token_start,
                            "token_end": token_end,
                            "is_subchunk": True,
                        }
                        chunks.append(
                            TextChunk(
                                chunk_index=chunk_idx,
                                chunk_text=chunk_text,
                                token_count=len(token_slice),
                                metadata=chunk_meta,
                            )
                        )
                        chunk_idx += 1

                    if token_end >= total_tokens:
                        break

                    token_start += step_size

        return chunks
