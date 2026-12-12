"""Storm AI Embedding Provider Abstraction and Deterministic Mock Implementation.

Provides canonical 1536-dimensional vector embedding generation for semantic search,
dimension enforcement, numerical finiteness validation, and unit-length L2 normalization.
Gates live external providers behind explicit authorization.
"""

import hashlib
import logging
import math
from abc import ABC, abstractmethod
from typing import List, Optional

import numpy as np

from app.core.config import settings
from app.core.exceptions import ProviderConfigurationError, ValidationError

logger = logging.getLogger("storm_ai.embedding_provider")


def validate_vector_embedding(embedding: List[float], expected_dim: int = 1536) -> None:
    """Validate that an embedding vector has correct dimension and finite numerical values."""
    if not isinstance(embedding, (list, tuple)):
        raise ValidationError(f"Embedding must be a list of floats (got {type(embedding).__name__})")

    if len(embedding) != expected_dim:
        raise ValidationError(
            f"Embedding dimension mismatch: expected {expected_dim}, got {len(embedding)}"
        )

    for idx, val in enumerate(embedding):
        if not isinstance(val, (float, int)) or not math.isfinite(val):
            raise ValidationError(
                f"Embedding contains invalid non-finite value at index {idx}: {val!r}"
            )


class BaseEmbeddingProvider(ABC):
    """Abstract base class defining the embedding provider interface."""

    @abstractmethod
    def embed_text(self, text: str) -> List[float]:
        """Embed a single text string into a float vector."""
        pass

    @abstractmethod
    def embed_texts(self, texts: List[str]) -> List[List[float]]:
        """Embed a batch of text strings into float vectors."""
        pass

    @property
    @abstractmethod
    def dimension(self) -> int:
        """Vector dimensionality (canonical 1536 for AXIOM pgvector storage)."""
        pass

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Name of the embedding provider (e.g. 'mock', 'openai')."""
        pass

    @property
    @abstractmethod
    def model_name(self) -> str:
        """Model identifier (e.g. 'text-embedding-3-small')."""
        pass

    @property
    def is_normalized(self) -> bool:
        """Whether the returned vectors are L2-normalized."""
        return True


class MockEmbeddingProvider(BaseEmbeddingProvider):
    """Deterministic, offline embedding provider generating reproducible 1536-dimensional vectors.

    Produces unit-length (L2-normalized) vectors based on cryptographic hashing of the input text.
    Guarantees:
    - Exactly 1536 dimensions.
    - Zero NaN or infinite values.
    - Identical text always produces the exact same vector.
    - Different text produces distinct, realistic semantic distributions.
    - Completely offline with zero external API calls.
    """

    def __init__(self, model_name: str = "text-embedding-3-small", dimension: int = 1536):
        self._model_name = model_name
        self._dimension = dimension

    @property
    def dimension(self) -> int:
        return self._dimension

    @property
    def provider_name(self) -> str:
        return "mock"

    @property
    def model_name(self) -> str:
        return self._model_name

    def embed_text(self, text: str) -> List[float]:
        """Generate a deterministic 1536-dimensional L2-normalized vector from text."""
        # 1. Compute 64-bit integer seed from text SHA-256
        hash_digest = hashlib.sha256(text.encode("utf-8")).digest()
        seed = int.from_bytes(hash_digest[:8], byteorder="big", signed=False)

        # 2. Draw reproducible normal samples
        rng = np.random.RandomState(seed % (2**32 - 1))
        raw_vector = rng.randn(self._dimension).astype(np.float64)

        # 3. L2 normalize
        norm = np.linalg.norm(raw_vector)
        if norm > 0:
            norm_vector = raw_vector / norm
        else:
            norm_vector = raw_vector

        result: List[float] = [float(x) for x in norm_vector]

        # 4. Strictly validate output
        validate_vector_embedding(result, self._dimension)
        return result

    def embed_texts(self, texts: List[str]) -> List[List[float]]:
        """Batch embedding generation."""
        return [self.embed_text(t) for t in texts]


def get_embedding_provider(provider_type: Optional[str] = None) -> BaseEmbeddingProvider:
    """Factory creating an embedding provider.

    Defaults to MockEmbeddingProvider for hermetic development and test execution.
    Live providers (e.g. OpenAI) remain strictly gated.
    """
    selected = (provider_type or settings.EMBEDDING_PROVIDER or "mock").lower().strip()

    if selected == "mock":
        return MockEmbeddingProvider(
            model_name=settings.EMBEDDING_MODEL,
            dimension=settings.EMBEDDING_DIMENSION,
        )

    if selected == "openai":
        raise ProviderConfigurationError(
            "Live OpenAI embedding provider integration is not authorized in this phase. "
            "Configure EMBEDDING_PROVIDER='mock' to use the deterministic offline embedding foundation."
        )

    raise ProviderConfigurationError(f"Unsupported embedding provider: '{selected}'")
