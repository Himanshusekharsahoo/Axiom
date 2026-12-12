"""PostgreSQL row-lock concurrency coverage for account session lifecycle.

These integration tests require a dedicated disposable database already upgraded
through migration 0032. They refuse databases outside the named test target.
"""

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import fakeredis
import fakeredis.aioredis
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.security import (
    create_access_token, decode_access_token, encrypt_token_pair,
    generate_random_token, hash_password, hash_token,
)
from app.db.models.identity import RefreshTokenRecord, User
from app.modules.identity import service as identity_service
from app.modules.identity.service import IdentityService
from app.modules.identity.schemas import ChangePasswordRequest, UserLoginRequest
from app.core.exceptions import AppException

APP_URL = os.getenv("STORM_AUTH_TEST_APP_DATABASE_URL")
ADMIN_URL = os.getenv("STORM_AUTH_TEST_ADMIN_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not APP_URL or not ADMIN_URL,
    reason="Requires isolated STORM_AUTH_TEST PostgreSQL roles and database",
)


async def _assert_isolated_target(engine, expected_role: str | None = None) -> None:
    async with engine.connect() as connection:
        database, role = (await connection.execute(
            text("SELECT current_database(), current_user")
        )).one()
    assert database == "storm_ai_auth_test", "Refusing a non-disposable database"
    if expected_role:
        assert role == expected_role, "Unexpected database role for auth concurrency test"


async def _seed_user_with_families(admin_sessions, email_tag: str, password_hash: str | None, *families):
    user_id = uuid.uuid4()
    async with admin_sessions() as session:
        session.add(User(
            id=user_id, email=f"{email_tag}-{user_id}@example.test", hashed_password=password_hash,
            is_active=True, is_verified=True,
        ))
        for family_id, raw, record_fields in families:
            session.add(RefreshTokenRecord(
                user_id=user_id, family_id=family_id, token_hash=hash_token(raw),
                expires_at=datetime.now(timezone.utc) + timedelta(days=2), **record_fields,
            ))
        await session.commit()
    return user_id


def _barrier_before_account_lock(monkeypatch, participants: int = 2) -> None:
    original = IdentityService._lock_user
    arrived = 0
    ready = asyncio.Event()

    async def synchronized(session, user_id):
        nonlocal arrived
        if arrived < participants:
            arrived += 1
            if arrived == participants:
                ready.set()
            await ready.wait()
        return await original(session, user_id)

    monkeypatch.setattr(IdentityService, "_lock_user", synchronized)


@pytest.mark.asyncio
async def test_concurrent_refresh_reuses_one_successor_head(monkeypatch):
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_sessions = async_sessionmaker(app_engine, expire_on_commit=False, autoflush=False)
    admin_sessions = async_sessionmaker(admin_engine, expire_on_commit=False)
    user_id, family_id = uuid.uuid4(), uuid.uuid4()
    raw = generate_random_token()
    seeded = False
    try:
        await _assert_isolated_target(app_engine, "storm_app")
        await _assert_isolated_target(admin_engine)
        async with admin_sessions() as session:
            session.add(User(id=user_id, email=f"auth-race-{user_id}@example.test",
                             hashed_password="unused", is_active=True, is_verified=True))
            session.add(RefreshTokenRecord(
                user_id=user_id, family_id=family_id, token_hash=hash_token(raw),
                expires_at=datetime.now(timezone.utc) + timedelta(days=2),
            ))
            await session.commit()
            seeded = True

        async def rotate():
            async with app_sessions() as session:
                return await IdentityService.refresh_tokens(session, raw)

        _barrier_before_account_lock(monkeypatch)
        first, second = await asyncio.gather(rotate(), rotate())
        assert first.refresh_token == second.refresh_token
        async with admin_sessions() as session:
            heads = await session.scalar(select(func.count()).select_from(RefreshTokenRecord).where(
                RefreshTokenRecord.user_id == user_id,
                RefreshTokenRecord.family_id == family_id,
                RefreshTokenRecord.is_revoked.is_(False),
                RefreshTokenRecord.rotated_at.is_(None),
            ))
        assert heads == 1
    finally:
        if seeded:
            async with admin_sessions() as session:
                await session.execute(text("DELETE FROM public.refresh_token_records WHERE user_id = :uid"), {"uid": user_id})
                await session.execute(text("DELETE FROM public.users WHERE id = :uid"), {"uid": user_id})
                await session.commit()
        await app_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_individual_revocation_racing_refresh_cannot_resurrect_family(monkeypatch):
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_sessions = async_sessionmaker(app_engine, expire_on_commit=False, autoflush=False)
    admin_sessions = async_sessionmaker(admin_engine, expire_on_commit=False)
    user_id, current_family, target_family = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    current_raw, target_raw = generate_random_token(), generate_random_token()
    seeded = False
    try:
        await _assert_isolated_target(app_engine, "storm_app")
        await _assert_isolated_target(admin_engine)
        async with admin_sessions() as session:
            session.add(User(id=user_id, email=f"auth-revoke-race-{user_id}@example.test",
                             hashed_password="unused", is_active=True, is_verified=True))
            for family_id, raw in ((current_family, current_raw), (target_family, target_raw)):
                session.add(RefreshTokenRecord(
                    user_id=user_id, family_id=family_id, token_hash=hash_token(raw),
                    expires_at=datetime.now(timezone.utc) + timedelta(days=2),
                ))
            await session.commit()
            seeded = True

        async def rotate_target():
            async with app_sessions() as session:
                try:
                    return await IdentityService.refresh_tokens(session, target_raw)
                except Exception as exc:
                    return exc

        async def revoke_target():
            async with app_sessions() as session:
                return await IdentityService.revoke_session(
                    session, user_id, current_family, 1, target_family
                )

        _barrier_before_account_lock(monkeypatch)
        await asyncio.gather(rotate_target(), revoke_target())
        async with admin_sessions() as session:
            remaining = await session.scalar(select(func.count()).select_from(RefreshTokenRecord).where(
                RefreshTokenRecord.user_id == user_id,
                RefreshTokenRecord.family_id == target_family,
                RefreshTokenRecord.is_revoked.is_(False),
            ))
        assert remaining == 0
    finally:
        if seeded:
            async with admin_sessions() as session:
                await session.execute(text("DELETE FROM public.refresh_token_records WHERE user_id = :uid"), {"uid": user_id})
                await session.execute(text("DELETE FROM public.users WHERE id = :uid"), {"uid": user_id})
                await session.commit()
        await app_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_postgres_active_head_constraint_rejects_a_second_unrotated_head():
    engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    user_id, family_id = uuid.uuid4(), uuid.uuid4()
    seeded = False
    try:
        await _assert_isolated_target(engine)
        async with sessions() as session:
            session.add(User(id=user_id, email=f"auth-head-{user_id}@example.test",
                             hashed_password="unused", is_active=True, is_verified=True))
            session.add(RefreshTokenRecord(
                user_id=user_id, family_id=family_id, token_hash=hash_token(generate_random_token()),
                expires_at=datetime.now(timezone.utc) + timedelta(days=2),
            ))
            await session.commit()
            seeded = True
        async with sessions() as session:
            session.add(RefreshTokenRecord(
                user_id=user_id, family_id=family_id, token_hash=hash_token(generate_random_token()),
                expires_at=datetime.now(timezone.utc) + timedelta(days=2),
            ))
            with pytest.raises(IntegrityError):
                await session.flush()
            await session.rollback()
    finally:
        if seeded:
            async with sessions() as session:
                await session.execute(text("DELETE FROM public.refresh_token_records WHERE user_id = :uid"), {"uid": user_id})
                await session.execute(text("DELETE FROM public.users WHERE id = :uid"), {"uid": user_id})
                await session.commit()
        await engine.dispose()


@pytest.mark.asyncio
async def test_password_change_commit_failure_rolls_back_hash_version_and_revocation(monkeypatch):
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_sessions = async_sessionmaker(app_engine, expire_on_commit=False, autoflush=False)
    admin_sessions = async_sessionmaker(admin_engine, expire_on_commit=False)
    user_id, family_id = uuid.uuid4(), uuid.uuid4()
    old_hash = hash_password("OldPassword123!")
    raw = generate_random_token()
    seeded = False
    redis_server = fakeredis.FakeServer()
    try:
        await _assert_isolated_target(app_engine, "storm_app")
        await _assert_isolated_target(admin_engine)
        async with admin_sessions() as session:
            session.add(User(id=user_id, email=f"auth-rollback-{user_id}@example.test",
                             hashed_password=old_hash, is_active=True, is_verified=True))
            session.add(RefreshTokenRecord(
                user_id=user_id, family_id=family_id, token_hash=hash_token(raw),
                expires_at=datetime.now(timezone.utc) + timedelta(days=2),
            ))
            await session.commit()
            seeded = True

        monkeypatch.setattr(
            identity_service, "get_async_redis_client",
            lambda: fakeredis.aioredis.FakeRedis(server=redis_server, decode_responses=True),
        )
        async with app_sessions() as session:
            async def fail_commit():
                raise RuntimeError("injected commit failure")
            monkeypatch.setattr(session, "commit", fail_commit)
            with pytest.raises(RuntimeError):
                await IdentityService.change_password(
                    session, user_id, family_id, 1,
                    ChangePasswordRequest(current_password="OldPassword123!", new_password="NewPassword456!"),
                    old_hash,
                )
        async with admin_sessions() as session:
            persisted = await session.scalar(select(User).where(User.id == user_id))
            active = await session.scalar(select(func.count()).select_from(RefreshTokenRecord).where(
                RefreshTokenRecord.user_id == user_id, RefreshTokenRecord.is_revoked.is_(False),
            ))
        assert persisted.hashed_password == old_hash
        assert persisted.token_version == 1
        assert active == 1
    finally:
        if seeded:
            async with admin_sessions() as session:
                await session.execute(text("DELETE FROM public.refresh_token_records WHERE user_id = :uid"), {"uid": user_id})
                await session.execute(text("DELETE FROM public.users WHERE id = :uid"), {"uid": user_id})
                await session.commit()
        await fakeredis.aioredis.FakeRedis(server=redis_server, decode_responses=True).aclose()
        await app_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_stale_password_mutation_is_rejected_after_account_lock(monkeypatch):
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_sessions = async_sessionmaker(app_engine, expire_on_commit=False, autoflush=False)
    admin_sessions = async_sessionmaker(admin_engine, expire_on_commit=False)
    user_id, family_id = uuid.uuid4(), uuid.uuid4()
    old_hash = hash_password("CurrentPassword123!")
    raw = generate_random_token()
    seeded = False
    redis_server = fakeredis.FakeServer()
    try:
        await _assert_isolated_target(app_engine, "storm_app")
        await _assert_isolated_target(admin_engine)
        async with admin_sessions() as session:
            session.add(User(id=user_id, email=f"auth-stale-{user_id}@example.test",
                             hashed_password=old_hash, token_version=2,
                             is_active=True, is_verified=True))
            session.add(RefreshTokenRecord(
                user_id=user_id, family_id=family_id, token_hash=hash_token(raw),
                expires_at=datetime.now(timezone.utc) + timedelta(days=2),
            ))
            await session.commit()
            seeded = True
        monkeypatch.setattr(
            identity_service, "get_async_redis_client",
            lambda: fakeredis.aioredis.FakeRedis(server=redis_server, decode_responses=True),
        )
        async with app_sessions() as session:
            with pytest.raises(AppException) as rejected:
                await IdentityService.change_password(
                    session, user_id, family_id, 1,
                    ChangePasswordRequest(current_password="CurrentPassword123!", new_password="DifferentPassword456!"),
                    old_hash,
                )
        assert rejected.value.code == "AUTH_STATE_CHANGED"
        async with admin_sessions() as session:
            persisted = await session.scalar(select(User).where(User.id == user_id))
            active = await session.scalar(select(func.count()).select_from(RefreshTokenRecord).where(
                RefreshTokenRecord.user_id == user_id, RefreshTokenRecord.is_revoked.is_(False),
            ))
        assert persisted.hashed_password == old_hash
        assert persisted.token_version == 2
        assert active == 1
    finally:
        if seeded:
            async with admin_sessions() as session:
                await session.execute(text("DELETE FROM public.refresh_token_records WHERE user_id = :uid"), {"uid": user_id})
                await session.execute(text("DELETE FROM public.users WHERE id = :uid"), {"uid": user_id})
                await session.commit()
        await app_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_password_change_racing_password_login_never_keeps_an_old_credential_session(monkeypatch):
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_sessions = async_sessionmaker(app_engine, expire_on_commit=False, autoflush=False)
    admin_sessions = async_sessionmaker(admin_engine, expire_on_commit=False)
    family_id = uuid.uuid4()
    password, old_hash = "CurrentPassword123!", hash_password("CurrentPassword123!")
    current_raw = generate_random_token()
    seeded = False
    redis_server = fakeredis.FakeServer()
    try:
        await _assert_isolated_target(app_engine, "storm_app")
        await _assert_isolated_target(admin_engine)
        user_id = await _seed_user_with_families(
            admin_sessions, "auth-password-login-race", old_hash,
            (family_id, current_raw, {}),
        )
        seeded = True
        monkeypatch.setattr(
            identity_service, "get_async_redis_client",
            lambda: fakeredis.aioredis.FakeRedis(server=redis_server, decode_responses=True),
        )

        async def change():
            async with app_sessions() as session:
                return await IdentityService.change_password(
                    session, user_id, family_id, 1,
                    ChangePasswordRequest(current_password=password, new_password="NewPassword456!"),
                    old_hash,
                )

        async def login():
            async with app_sessions() as session:
                try:
                    return await IdentityService.login_user(
                        session, UserLoginRequest(email=f"auth-password-login-race-{user_id}@example.test", password=password)
                    )
                except Exception as error:
                    return error

        _barrier_before_account_lock(monkeypatch)
        await asyncio.gather(change(), login())
        async with admin_sessions() as session:
            persisted = await session.scalar(select(User).where(User.id == user_id))
            active = await session.scalar(select(func.count()).select_from(RefreshTokenRecord).where(
                RefreshTokenRecord.user_id == user_id, RefreshTokenRecord.is_revoked.is_(False),
            ))
        assert persisted.token_version == 2
        assert active == 0
    finally:
        if seeded:
            async with admin_sessions() as session:
                await session.execute(text("DELETE FROM public.refresh_token_records WHERE user_id = :uid"), {"uid": user_id})
                await session.execute(text("DELETE FROM public.users WHERE id = :uid"), {"uid": user_id})
                await session.commit()
        await app_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_password_change_racing_refresh_revokes_every_refresh_successor(monkeypatch):
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_sessions = async_sessionmaker(app_engine, expire_on_commit=False, autoflush=False)
    admin_sessions = async_sessionmaker(admin_engine, expire_on_commit=False)
    family_id = uuid.uuid4()
    password, old_hash, raw = "CurrentPassword123!", hash_password("CurrentPassword123!"), generate_random_token()
    seeded = False
    redis_server = fakeredis.FakeServer()
    try:
        await _assert_isolated_target(app_engine, "storm_app")
        await _assert_isolated_target(admin_engine)
        user_id = await _seed_user_with_families(
            admin_sessions, "auth-password-refresh-race", old_hash,
            (family_id, raw, {}),
        )
        seeded = True
        monkeypatch.setattr(
            identity_service, "get_async_redis_client",
            lambda: fakeredis.aioredis.FakeRedis(server=redis_server, decode_responses=True),
        )

        async def change():
            async with app_sessions() as session:
                return await IdentityService.change_password(
                    session, user_id, family_id, 1,
                    ChangePasswordRequest(current_password=password, new_password="NewPassword456!"), old_hash,
                )

        async def rotate():
            async with app_sessions() as session:
                try:
                    return await IdentityService.refresh_tokens(session, raw)
                except Exception as error:
                    return error

        _barrier_before_account_lock(monkeypatch)
        await asyncio.gather(change(), rotate())
        async with admin_sessions() as session:
            persisted = await session.scalar(select(User).where(User.id == user_id))
            active = await session.scalar(select(func.count()).select_from(RefreshTokenRecord).where(
                RefreshTokenRecord.user_id == user_id, RefreshTokenRecord.is_revoked.is_(False),
            ))
        assert persisted.token_version == 2
        assert active == 0
    finally:
        if seeded:
            async with admin_sessions() as session:
                await session.execute(text("DELETE FROM public.refresh_token_records WHERE user_id = :uid"), {"uid": user_id})
                await session.execute(text("DELETE FROM public.users WHERE id = :uid"), {"uid": user_id})
                await session.commit()
        await app_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_concurrent_password_changes_serialize_and_only_one_commits(monkeypatch):
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_sessions = async_sessionmaker(app_engine, expire_on_commit=False, autoflush=False)
    admin_sessions = async_sessionmaker(admin_engine, expire_on_commit=False)
    family_id = uuid.uuid4()
    old_password, old_hash = "CurrentPassword123!", hash_password("CurrentPassword123!")
    raw = generate_random_token()
    seeded = False
    redis_server = fakeredis.FakeServer()
    try:
        await _assert_isolated_target(app_engine, "storm_app")
        await _assert_isolated_target(admin_engine)
        user_id = await _seed_user_with_families(
            admin_sessions, "auth-password-double-race", old_hash, (family_id, raw, {}),
        )
        seeded = True
        monkeypatch.setattr(
            identity_service, "get_async_redis_client",
            lambda: fakeredis.aioredis.FakeRedis(server=redis_server, decode_responses=True),
        )

        async def change(new_password):
            async with app_sessions() as session:
                try:
                    await IdentityService.change_password(
                        session, user_id, family_id, 1,
                        ChangePasswordRequest(current_password=old_password, new_password=new_password), old_hash,
                    )
                    return "changed"
                except Exception as error:
                    return error

        _barrier_before_account_lock(monkeypatch)
        results = await asyncio.gather(change("NewPassword456!"), change("OtherPassword789!"))
        async with admin_sessions() as session:
            persisted = await session.scalar(select(User).where(User.id == user_id))
        assert results.count("changed") == 1
        assert persisted.token_version == 2
        assert persisted.hashed_password != old_hash
    finally:
        if seeded:
            async with admin_sessions() as session:
                await session.execute(text("DELETE FROM public.refresh_token_records WHERE user_id = :uid"), {"uid": user_id})
                await session.execute(text("DELETE FROM public.users WHERE id = :uid"), {"uid": user_id})
                await session.commit()
        await app_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_logout_all_racing_refresh_revokes_new_head_and_increments_version(monkeypatch):
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_sessions = async_sessionmaker(app_engine, expire_on_commit=False, autoflush=False)
    admin_sessions = async_sessionmaker(admin_engine, expire_on_commit=False)
    current_family, target_family = uuid.uuid4(), uuid.uuid4()
    current_raw, target_raw = generate_random_token(), generate_random_token()
    user_id = uuid.uuid4()
    seeded = False
    try:
        await _assert_isolated_target(app_engine, "storm_app")
        await _assert_isolated_target(admin_engine)
        async with admin_sessions() as session:
            session.add(User(id=user_id, email=f"auth-logout-refresh-{user_id}@example.test",
                             hashed_password="unused", is_active=True, is_verified=True))
            for family_id, raw in ((current_family, current_raw), (target_family, target_raw)):
                session.add(RefreshTokenRecord(
                    user_id=user_id, family_id=family_id, token_hash=hash_token(raw),
                    expires_at=datetime.now(timezone.utc) + timedelta(days=2),
                ))
            await session.commit()
            seeded = True

        async def sign_out_all():
            async with app_sessions() as session:
                return await IdentityService.logout_all(session, user_id, current_family, 1)

        async def rotate():
            async with app_sessions() as session:
                try:
                    return await IdentityService.refresh_tokens(session, target_raw)
                except Exception as error:
                    return error

        _barrier_before_account_lock(monkeypatch)
        await asyncio.gather(sign_out_all(), rotate())
        async with admin_sessions() as session:
            persisted = await session.scalar(select(User).where(User.id == user_id))
            active = await session.scalar(select(func.count()).select_from(RefreshTokenRecord).where(
                RefreshTokenRecord.user_id == user_id, RefreshTokenRecord.is_revoked.is_(False),
            ))
        assert persisted.token_version == 2
        assert active == 0
    finally:
        if seeded:
            async with admin_sessions() as session:
                await session.execute(text("DELETE FROM public.refresh_token_records WHERE user_id = :uid"), {"uid": user_id})
                await session.execute(text("DELETE FROM public.users WHERE id = :uid"), {"uid": user_id})
                await session.commit()
        await app_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("auth_path", ["password_login", "google_session_issuance"])
async def test_logout_all_serializes_concurrent_authentication_issuance(monkeypatch, auth_path):
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_sessions = async_sessionmaker(app_engine, expire_on_commit=False, autoflush=False)
    admin_sessions = async_sessionmaker(admin_engine, expire_on_commit=False)
    user_id, current_family = uuid.uuid4(), uuid.uuid4()
    password = "ConcurrentLogin123!"
    current_raw = generate_random_token()
    seeded = False
    try:
        await _assert_isolated_target(app_engine, "storm_app")
        await _assert_isolated_target(admin_engine)
        async with admin_sessions() as session:
            session.add(User(
                id=user_id, email=f"auth-logout-issue-{user_id}@example.test",
                hashed_password=(hash_password(password) if auth_path == "password_login" else None),
                is_active=True, is_verified=True,
            ))
            session.add(RefreshTokenRecord(
                user_id=user_id, family_id=current_family, token_hash=hash_token(current_raw),
                expires_at=datetime.now(timezone.utc) + timedelta(days=2),
            ))
            await session.commit()
            seeded = True

        async def sign_out_all():
            async with app_sessions() as session:
                return await IdentityService.logout_all(session, user_id, current_family, 1)

        async def issue():
            async with app_sessions() as session:
                if auth_path == "password_login":
                    return await IdentityService.login_user(
                        session, UserLoginRequest(
                            email=f"auth-logout-issue-{user_id}@example.test", password=password,
                        )
                    )
                user = await session.scalar(select(User).where(User.id == user_id))
                # Represents the common locked session-issuance boundary reached
                # after Google OIDC claims and identity policy have been verified.
                return await IdentityService._issue_session_tokens(session, user)

        _barrier_before_account_lock(monkeypatch)
        _, issued = await asyncio.gather(sign_out_all(), issue())
        issued_claims = decode_access_token(issued.access_token)
        async with admin_sessions() as session:
            persisted = await session.scalar(select(User).where(User.id == user_id))
            active_families = (await session.execute(
                select(RefreshTokenRecord.family_id).where(
                    RefreshTokenRecord.user_id == user_id,
                    RefreshTokenRecord.is_revoked.is_(False),
                    RefreshTokenRecord.rotated_at.is_(None),
                )
            )).scalars().all()
        assert persisted.token_version == 2
        if issued_claims["tv"] == 1:
            assert active_families == []
        else:
            assert issued_claims["tv"] == 2
            assert set(active_families) == {uuid.UUID(issued_claims["sid"])}
    finally:
        if seeded:
            async with admin_sessions() as session:
                await session.execute(text("DELETE FROM public.refresh_token_records WHERE user_id = :uid"), {"uid": user_id})
                await session.execute(text("DELETE FROM public.users WHERE id = :uid"), {"uid": user_id})
                await session.commit()
        await app_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("inside_grace", [True, False])
async def test_reuse_or_grace_replay_racing_revocation_cannot_restore_family(monkeypatch, inside_grace):
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_sessions = async_sessionmaker(app_engine, expire_on_commit=False, autoflush=False)
    admin_sessions = async_sessionmaker(admin_engine, expire_on_commit=False)
    user_id, current_family, target_family = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    current_raw, old_raw, successor_raw = (generate_random_token() for _ in range(3))
    now = datetime.now(timezone.utc)
    rotated_at = now - timedelta(seconds=1 if inside_grace else 30)
    seeded = False
    try:
        await _assert_isolated_target(app_engine, "storm_app")
        await _assert_isolated_target(admin_engine)
        access = create_access_token(str(user_id), session_id=str(target_family), token_version=1)
        async with admin_sessions() as session:
            session.add(User(id=user_id, email=f"auth-reuse-race-{user_id}@example.test",
                             hashed_password="unused", is_active=True, is_verified=True))
            session.add(RefreshTokenRecord(
                user_id=user_id, family_id=current_family, token_hash=hash_token(current_raw),
                expires_at=now + timedelta(days=2),
            ))
            session.add(RefreshTokenRecord(
                user_id=user_id, family_id=target_family, token_hash=hash_token(old_raw),
                expires_at=now + timedelta(days=2), rotated_at=rotated_at,
                successor_token_hash=hash_token(successor_raw),
                successor_encrypted_pair=encrypt_token_pair(access, successor_raw),
            ))
            session.add(RefreshTokenRecord(
                user_id=user_id, family_id=target_family, token_hash=hash_token(successor_raw),
                expires_at=now + timedelta(days=2),
            ))
            await session.commit()
            seeded = True

        async def replay_or_detect_reuse():
            async with app_sessions() as session:
                try:
                    return await IdentityService.refresh_tokens(session, old_raw)
                except Exception as error:
                    return error

        async def revoke():
            async with app_sessions() as session:
                return await IdentityService.revoke_session(
                    session, user_id, current_family, 1, target_family,
                )

        _barrier_before_account_lock(monkeypatch)
        await asyncio.gather(replay_or_detect_reuse(), revoke())
        async with admin_sessions() as session:
            remaining = await session.scalar(select(func.count()).select_from(RefreshTokenRecord).where(
                RefreshTokenRecord.user_id == user_id,
                RefreshTokenRecord.family_id == target_family,
                RefreshTokenRecord.is_revoked.is_(False),
            ))
        assert remaining == 0
    finally:
        if seeded:
            async with admin_sessions() as session:
                await session.execute(text("DELETE FROM public.refresh_token_records WHERE user_id = :uid"), {"uid": user_id})
                await session.execute(text("DELETE FROM public.users WHERE id = :uid"), {"uid": user_id})
                await session.commit()
        await app_engine.dispose()
        await admin_engine.dispose()
