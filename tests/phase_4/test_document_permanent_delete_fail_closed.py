"""Focused regression coverage for the permanent-delete feature boundary."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.config import settings
from app.core.exceptions import ConflictError, NotFoundError
from app.modules.documents.service import DocumentService
from app.services.storage import DocumentStorageService


class StubSession:
    def __init__(self, dialect: str = "sqlite", scalar_values=()):
        self.bind = SimpleNamespace(dialect=SimpleNamespace(name=dialect))
        self.scalar = AsyncMock(side_effect=scalar_values)
        self.execute = AsyncMock()
        self.commit = AsyncMock()
        self.rollback = AsyncMock()


@pytest.mark.asyncio
async def test_disabled_delete_rejects_without_mutation_or_storage_access(monkeypatch):
    monkeypatch.setattr(settings, "DOCUMENT_PERMANENT_DELETE_ENABLED", False)
    session = StubSession(scalar_values=(True,))
    get_policy = AsyncMock(side_effect=AssertionError("disabled deletion must stop before prerequisite checks"))
    delete_file = MagicMock(side_effect=AssertionError("disabled deletion must not touch storage"))
    monkeypatch.setattr(DocumentService, "get_permanent_deletion_policy", get_policy)
    monkeypatch.setattr(DocumentStorageService, "delete_document_file", delete_file)

    with pytest.raises(ConflictError) as exc_info:
        await DocumentService.delete_document(session, uuid.uuid4(), uuid.uuid4())

    assert exc_info.value.error_code == "PERMANENT_DELETION_DISABLED"
    assert session.scalar.await_count == 1  # workspace-scoped existence check only
    assert session.execute.await_count == 0
    session.commit.assert_not_awaited()
    session.rollback.assert_not_awaited()
    get_policy.assert_not_awaited()
    delete_file.assert_not_called()
    assert not hasattr(DocumentService, "_delete_document_legacy")


@pytest.mark.asyncio
async def test_disabled_delete_preserves_workspace_scoped_not_found_behavior(monkeypatch):
    monkeypatch.setattr(settings, "DOCUMENT_PERMANENT_DELETE_ENABLED", False)
    session = StubSession(scalar_values=(False,))

    with pytest.raises(NotFoundError):
        await DocumentService.delete_document(session, uuid.uuid4(), uuid.uuid4())

    session.commit.assert_not_awaited()
    session.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_enabled_delete_still_uses_atomic_cleanup_function(monkeypatch):
    monkeypatch.setattr(settings, "DOCUMENT_PERMANENT_DELETE_ENABLED", True)
    monkeypatch.setattr(DocumentService, "get_permanent_deletion_policy", AsyncMock(return_value=True))
    operation_id = uuid.uuid4()
    document_id = uuid.uuid4()
    workspace_id = uuid.uuid4()
    session = StubSession(
        dialect="postgresql",
        scalar_values=(
            True,
            {"cleanup_operation_id": str(operation_id), "status": "pending", "associated_project_ids": []},
        ),
    )

    result = await DocumentService.delete_document(session, workspace_id, document_id)

    assert result.document_id == document_id
    assert result.cleanup_operation_id == operation_id
    assert "permanently_delete_document_with_cleanup" in str(session.scalar.await_args_list[1].args[0])
    session.commit.assert_awaited_once()
    session.rollback.assert_not_awaited()


@pytest.mark.asyncio
async def test_enabled_delete_with_unavailable_cleanup_prerequisites_fails_closed(monkeypatch):
    monkeypatch.setattr(settings, "DOCUMENT_PERMANENT_DELETE_ENABLED", True)
    monkeypatch.setattr(DocumentService, "get_permanent_deletion_policy", AsyncMock(return_value=False))
    session = StubSession(dialect="postgresql")

    with pytest.raises(ConflictError) as exc_info:
        await DocumentService.delete_document(session, uuid.uuid4(), uuid.uuid4())

    assert exc_info.value.error_code == "PERMANENT_DELETION_UNAVAILABLE"
    session.scalar.assert_not_awaited()
    session.execute.assert_not_awaited()
    session.commit.assert_not_awaited()
    session.rollback.assert_not_awaited()


@pytest.mark.asyncio
async def test_enabled_delete_with_missing_database_function_fails_without_fallback(monkeypatch):
    monkeypatch.setattr(settings, "DOCUMENT_PERMANENT_DELETE_ENABLED", True)
    monkeypatch.setattr(DocumentService, "get_permanent_deletion_policy", AsyncMock(return_value=True))
    session = StubSession(dialect="postgresql", scalar_values=(False,))

    with pytest.raises(ConflictError) as exc_info:
        await DocumentService.delete_document(session, uuid.uuid4(), uuid.uuid4())

    assert exc_info.value.error_code == "PERMANENT_DELETION_UNAVAILABLE"
    session.scalar.assert_awaited_once()
    session.execute.assert_not_awaited()
    session.commit.assert_not_awaited()
    session.rollback.assert_not_awaited()
