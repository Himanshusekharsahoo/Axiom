"""Isolated SQLite coverage for caller-owned Activity persistence semantics."""

from datetime import datetime, timezone
import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.base import Base
from app.db.models.activity import ActivityEvent
from app.db.models.identity import User
from app.db.models.workspaces import Workspace
from app.modules.activity import (
    ActivityActorType,
    ActivityCategory,
    ActivityEventInput,
    ActivityEventType,
    ActivityResourceType,
    ActivityIdempotencyConflict,
    append_activity_event,
)


def make_event(workspace_id: uuid.UUID, actor_id: uuid.UUID, key: uuid.UUID, label: str = "Inquiry"):
    return ActivityEventInput(
        workspace_id=workspace_id,
        category=ActivityCategory.RESEARCH,
        event_type=ActivityEventType.RESEARCH_SUBMITTED,
        occurred_at=datetime(2026, 2, 3, 4, 5, tzinfo=timezone.utc),
        actor_type=ActivityActorType.USER,
        actor_user_id=actor_id,
        resource_type=ActivityResourceType.RESEARCH_JOB,
        resource_id=uuid.uuid4(),
        resource_label=label,
        idempotency_key=key,
    )


@pytest.mark.asyncio
async def test_activity_insert_rolls_back_with_the_callers_transaction() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    workspace_id, actor_id = uuid.uuid4(), uuid.uuid4()
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with sessions() as session:
            session.add_all([
                User(id=actor_id, email=f"{actor_id}@example.test", is_active=True, is_verified=True),
                Workspace(id=workspace_id, name="Test workspace", slug=f"ws-{workspace_id.hex}"),
            ])
            await session.commit()

        async with sessions() as session:
            await append_activity_event(session, make_event(workspace_id, actor_id, uuid.uuid4()))
            await session.rollback()

        async with sessions() as session:
            count = await session.scalar(select(func.count()).select_from(ActivityEvent))
            assert count == 0
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_idempotent_delivery_returns_existing_event_and_rejects_changed_payload() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    workspace_id, actor_id, key = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with sessions() as session:
            session.add_all([
                User(id=actor_id, email=f"{actor_id}@example.test", is_active=True, is_verified=True),
                Workspace(id=workspace_id, name="Test workspace", slug=f"ws-{workspace_id.hex}"),
            ])
            await session.commit()

        event = make_event(workspace_id, actor_id, key)
        async with sessions() as session:
            first = await append_activity_event(session, event)
            await session.commit()
        async with sessions() as session:
            replay = await append_activity_event(session, event)
            assert replay.id == first.id
            with pytest.raises(ActivityIdempotencyConflict):
                await append_activity_event(session, make_event(workspace_id, actor_id, key, "Changed label"))
            await session.rollback()
        async with sessions() as session:
            count = await session.scalar(select(func.count()).select_from(ActivityEvent))
            assert count == 1
    finally:
        await engine.dispose()
