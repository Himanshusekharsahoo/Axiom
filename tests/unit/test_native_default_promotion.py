"""Unit Tests for Phase E8-E: Native Engine Default Promotion.

Verifies:
1. ResearchJobCreate schema defaults engine_type to "native" when omitted.
2. Explicit "native", "storm", and "costorm" selections are strictly preserved.
3. Legacy aliases ("co_storm", "collaborative_storm", "co-storm") normalize cleanly to "costorm".
4. Case variations ("STORM", "CO_STORM", "NATIVE") normalize cleanly to lower-case canonical identifiers.
5. Unsupported engine identifiers are rejected with validation errors.
6. SQLAlchemy ResearchJob ORM model column defaults to "native".
7. EngineType canonical enum and from_string() resolver support NATIVE, STORM, and CO_STORM.
8. ResearchRequest accepts and validates EngineType.NATIVE without requiring STORM stage flags.
"""

import uuid
import pytest
from pydantic import ValidationError

from app.db.models.research import ResearchJob
from app.engine.contracts import (
    EngineType,
    ResearchRequest,
)
from app.modules.research.schemas import ResearchJobCreate


# =============================================================================
# 1. Pydantic Schema Defaults, Explicit Selections & Alias Normalization Tests
# =============================================================================


def test_research_job_create_schema_defaults_to_native():
    """Verify that omitting engine_type in ResearchJobCreate defaults to 'native'."""
    project_id = uuid.uuid4()
    req = ResearchJobCreate(
        project_id=project_id,
        topic="Synthetic Biology and Gene Drives",
    )
    assert req.engine_type == "native"
    assert req.topic == "Synthetic Biology and Gene Drives"
    assert req.project_id == project_id


@pytest.mark.parametrize("explicit_engine", ["native", "storm", "costorm"])
def test_research_job_create_schema_preserves_explicit_engines(explicit_engine: str):
    """Verify that explicitly specified engine types are preserved exactly."""
    req = ResearchJobCreate(
        project_id=uuid.uuid4(),
        topic="Semiconductor Physics",
        engine_type=explicit_engine,
    )
    assert req.engine_type == explicit_engine


@pytest.mark.parametrize(
    "alias_input, expected_normalized",
    [
        ("co_storm", "costorm"),
        ("CO_STORM", "costorm"),
        ("co-storm", "costorm"),
        ("collaborative_storm", "costorm"),
        ("collaborative-storm", "costorm"),
        ("storm", "storm"),
        ("STORM", "storm"),
        ("storm_wiki", "storm"),
        ("stormwiki", "storm"),
        ("native", "native"),
        ("NATIVE", "native"),
        ("axiom", "native"),
        ("axiom_native", "native"),
    ],
)
def test_research_job_create_schema_normalizes_aliases(alias_input: str, expected_normalized: str):
    """Verify that alias variants are normalized to their canonical engine representations."""
    req = ResearchJobCreate(
        project_id=uuid.uuid4(),
        topic="Topological Quantum Computing",
        engine_type=alias_input,
    )
    assert req.engine_type == expected_normalized


@pytest.mark.parametrize(
    "invalid_engine",
    [
        "unknown_engine",
        "gpt4",
        "claude",
        "deepseek",
        "invalid",
        "",
        "   ",
    ],
)
def test_research_job_create_schema_rejects_invalid_engines(invalid_engine: str):
    """Verify that unsupported engine identifiers fail validation cleanly."""
    with pytest.raises(ValidationError):
        ResearchJobCreate(
            project_id=uuid.uuid4(),
            topic="General AI",
            engine_type=invalid_engine,
        )


# =============================================================================
# 2. Database Model Defaults & Contract Enum Tests
# =============================================================================


def test_research_job_orm_model_defaults_to_native():
    """Verify that the SQLAlchemy ResearchJob column defaults engine_type to 'native'."""
    col_default = ResearchJob.__table__.columns["engine_type"].default
    assert col_default is not None
    assert col_default.arg == "native"


def test_engine_type_contract_enum_and_from_string():
    """Verify EngineType enum includes NATIVE, STORM, CO_STORM and parses case-insensitively."""
    assert EngineType.NATIVE == "native"
    assert EngineType.STORM == "storm"
    assert EngineType.CO_STORM == "co_storm"

    # String resolution
    assert EngineType.from_string("native") == EngineType.NATIVE
    assert EngineType.from_string("NATIVE") == EngineType.NATIVE
    assert EngineType.from_string("axiom") == EngineType.NATIVE
    assert EngineType.from_string("axiom_native") == EngineType.NATIVE

    assert EngineType.from_string("storm") == EngineType.STORM
    assert EngineType.from_string("STORM") == EngineType.STORM
    assert EngineType.from_string("storm_wiki") == EngineType.STORM

    assert EngineType.from_string("costorm") == EngineType.CO_STORM
    assert EngineType.from_string("co_storm") == EngineType.CO_STORM
    assert EngineType.from_string("CO_STORM") == EngineType.CO_STORM
    assert EngineType.from_string("collaborative_storm") == EngineType.CO_STORM

    with pytest.raises(ValueError, match="Unsupported engine type"):
        EngineType.from_string("unsupported_engine")


def test_research_request_validation_with_native():
    """Verify that ResearchRequest accepts and validates EngineType.NATIVE."""
    req = ResearchRequest(
        topic="Native Intelligence Verification",
        engine_type=EngineType.NATIVE,
    )
    req.validate()  # Must not raise
    assert req.engine_type == EngineType.NATIVE
