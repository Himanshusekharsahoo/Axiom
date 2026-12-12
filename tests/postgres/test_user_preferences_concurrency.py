"""PostgreSQL-only tests for preference upsert and account-lock semantics."""

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.db.models.identity import RefreshTokenRecord, User, UserPreferences
from app.modules.identity import service as identity_service
from app.modules.identity.preferences_service import reset_preferences, update_preferences
from app.modules.identity.schemas import UserPreferencesUpdateRequest
from app.core.security import generate_random_token, hash_token

APP_URL = os.getenv("STORM_AUTH_TEST_APP_DATABASE_URL")
ADMIN_URL = os.getenv("STORM_AUTH_TEST_ADMIN_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not APP_URL or not ADMIN_URL,
    reason="Requires isolated STORM_AUTH_TEST PostgreSQL roles, database, and migration 0033",
)


async def _assert_target(engine, expected_role=None):
    async with engine.connect() as connection:
        database, role = (await connection.execute(
            text("SELECT current_database(), current_user")
        )).one()
    assert database == "storm_ai_auth_test", "Refusing a non-disposable database"
    if expected_role:
        assert role == expected_role


def _synchronize_account_locks(monkeypatch):
    original = identity_service.IdentityService._lock_user
    condition = asyncio.Condition()
    generation = 0
    arrived = 0

    async def synchronized(session, user_id):
        nonlocal generation, arrived
        async with condition:
            current_generation = generation
            arrived += 1
            if arrived == 2:
                arrived = 0
                generation += 1
                condition.notify_all()
            else:
                await condition.wait_for(lambda: generation > current_generation)
        return await original(session, user_id)

    monkeypatch.setattr(identity_service.IdentityService, "_lock_user", synchronized)


@pytest.mark.asyncio
async def test_concurrent_first_writes_and_disjoint_reset_updates_preserve_both_fields(monkeypatch):
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_sessions = async_sessionmaker(app_engine, expire_on_commit=False, autoflush=False)
    admin_sessions = async_sessionmaker(admin_engine, expire_on_commit=False)
    user_id, family_id = uuid.uuid4(), uuid.uuid4()
    raw_refresh = generate_random_token()
    seeded = False
    try:
        await _assert_target(app_engine, "storm_app")
        await _assert_target(admin_engine)
        async with admin_sessions() as session:
            session.add(User(id=user_id, email=f"preferences-race-{user_id}@example.test",
                             is_active=True, is_verified=True))
            session.add(RefreshTokenRecord(
                user_id=user_id, family_id=family_id, token_hash=hash_token(raw_refresh),
                expires_at=datetime.now(timezone.utc) + timedelta(days=2),
            ))
            await session.commit()
            seeded = True

        async def change(values):
            async with app_sessions() as session:
                return await update_preferences(
                    session, user_id, family_id, 1, UserPreferencesUpdateRequest(**values),
                )

        _synchronize_account_locks(monkeypatch)
        await asyncio.gather(
            change({"theme_preference": "dark"}),
            change({"max_search_results": 21}),
        )
        async with admin_sessions() as session:
            stored = await session.scalar(select(UserPreferences).where(UserPreferences.user_id == user_id))
        assert stored.theme_preference == "dark"
        assert stored.max_search_results == 21

        async def appearance_reset():
            async with app_sessions() as session:
                return await reset_preferences(session, user_id, family_id, 1, "appearance")

        async def research_update():
            async with app_sessions() as session:
                return await update_preferences(
                    session, user_id, family_id, 1,
                    UserPreferencesUpdateRequest(max_search_results=25),
                )

        await asyncio.gather(appearance_reset(), research_update())
        async with admin_sessions() as session:
            stored = await session.scalar(select(UserPreferences).where(UserPreferences.user_id == user_id))
        assert stored.theme_preference == "system"
        assert stored.max_search_results == 25
    finally:
        if seeded:
            async with admin_sessions() as session:
                await session.execute(text("DELETE FROM public.refresh_token_records WHERE user_id=:uid"), {"uid": user_id})
                await session.execute(text("DELETE FROM public.users WHERE id=:uid"), {"uid": user_id})
                await session.commit()
        await app_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_postgres_preference_constraints_reject_invalid_values():
    engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    user_id = uuid.uuid4()
    seeded = False
    try:
        await _assert_target(engine)
        async with sessions() as session:
            session.add(User(id=user_id, email=f"preferences-check-{user_id}@example.test",
                             is_active=True, is_verified=True))
            await session.commit()
            seeded = True
        invalid_rows = (
            ("theme_preference", "contrast"),
            ("max_search_results", 31),
            ("max_perspective_count", 9),
        )
        for column, value in invalid_rows:
            async with sessions() as session:
                with pytest.raises(IntegrityError):
                    await session.execute(text(
                        f"INSERT INTO public.user_preferences (user_id, {column}) VALUES (:uid, :value)"
                    ), {"uid": user_id, "value": value})
                    await session.commit()
                await session.rollback()
    finally:
        if seeded:
            async with sessions() as session:
                await session.execute(text("DELETE FROM public.users WHERE id=:uid"), {"uid": user_id})
                await session.commit()
        await engine.dispose()
