"""AXIOM Platform Native Retrieval Package.

Provides provider-independent native vector retrieval services backed by
PostgreSQL pgvector, operating directly within the AXIOM Native Intelligence layer.
"""

from app.services.retrieval.lexical_search import (
    DEFAULT_MIN_LEXICAL_SCORE,
    LexicalSearchResult,
    NativeLexicalSearchService,
)
from app.services.retrieval.vector_search import (
    EmbeddingCompatibilityError,
    NativeVectorSearchService,
    RetrievalError,
    RetrievalValidationError,
    RetrievedPassage,
    VectorSearchResult,
)

__all__ = [
    "DEFAULT_MIN_LEXICAL_SCORE",
    "LexicalSearchResult",
    "NativeLexicalSearchService",
    "NativeVectorSearchService",
    "RetrievedPassage",
    "VectorSearchResult",
    "RetrievalError",
    "RetrievalValidationError",
    "EmbeddingCompatibilityError",
]
