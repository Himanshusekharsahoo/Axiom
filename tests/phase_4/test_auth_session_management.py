"""Behavioral coverage for session-bound authentication and account security mutations."""

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import fakeredis.aioredis
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token, decode_access_token, generate_random_token, hash_token
from app.db.models.identity import RefreshTokenRecord, User
from app.modules.identity import service as identity_service
from app.core.exceptions import AppException


def _token(headers: dict[str, str]) -> str:
    return headers["Authorization"].removeprefix("Bearer ")


@pytest.mark.asyncio
async def test_access_session_claims_and_session_list_are_family_scoped(
    client: AsyncClient, create_user_helper, auth_headers_helper,
):
    user = await create_user_helper(email="session-list@example.test")
    current_headers = await auth_headers_helper(user)
    other_headers = await auth_headers_helper(user)
    claims = decode_access_token(_token(current_headers))
    assert claims["sid"]
    assert claims["tv"] == user.token_version

    response = await client.get("/api/v1/auth/sessions", headers=current_headers)
    assert response.status_code == 200
    payload = response.json()
    assert payload["total"] == 2
    assert payload["items"][0]["session_id"] == claims["sid"]
    assert payload["items"][0]["is_current"] is True
    assert all("ip_address" not in item and "user_agent" not in item for item in payload["items"])
    assert all(item["client_label"] is None for item in payload["items"])


@pytest.mark.asyncio
async def test_session_list_pages_every_active_family_with_stable_current_first_order(
    client: AsyncClient, create_user_helper, auth_headers_helper,
):
    user = await create_user_helper(email="session-pages@example.test")
    current = await auth_headers_helper(user)
    await auth_headers_helper(user)
    await auth_headers_helper(user)
    first = await client.get("/api/v1/auth/sessions?limit=2&offset=0", headers=current)
    second = await client.get("/api/v1/auth/sessions?limit=2&offset=2", headers=current)
    assert first.status_code == second.status_code == 200
    assert first.json()["total"] == 3
    assert first.json()["offset"] == 0 and first.json()["has_more"] is True
    assert first.json()["next_offset"] == 2
    assert first.json()["items"][0]["is_current"] is True
    assert second.json()["offset"] == 2 and second.json()["has_more"] is False
    assert second.json()["next_offset"] is None
    assert len(first.json()["items"]) + len(second.json()["items"]) == 3


@pytest.mark.asyncio
async def test_session_client_label_never_returns_untrusted_user_agent(
    client: AsyncClient, create_user_helper, auth_headers_helper,
):
    user = await create_user_helper(email="session-agent@example.test")
    hostile_agent = '<script>alert("x")</script> unknown client'
    headers = await auth_headers_helper(user, user_agent=hostile_agent)
    response = await client.get("/api/v1/auth/sessions", headers=headers)
    assert response.status_code == 200
    assert response.json()["items"][0]["client_label"] == "Unknown client"
    assert hostile_agent not in response.text


@pytest.mark.asyncio
async def test_revoking_another_session_preserves_requesting_session(
    client: AsyncClient, create_user_helper, auth_headers_helper,
):
    user = await create_user_helper(email="session-revoke@example.test")
    current_headers = await auth_headers_helper(user)
    other_headers = await auth_headers_helper(user)
    other_sid = decode_access_token(_token(other_headers))["sid"]

    revoked = await client.delete(f"/api/v1/auth/sessions/{other_sid}", headers=current_headers)
    assert revoked.status_code == 200
    assert revoked.json()["revoked_current"] is False
    assert (await client.get("/api/v1/auth/me", headers=current_headers)).status_code == 200
    assert (await client.get("/api/v1/auth/me", headers=other_headers)).status_code == 401
    foreign = await client.delete(f"/api/v1/auth/sessions/{uuid.uuid4()}", headers=current_headers)
    assert foreign.status_code == 404


@pytest.mark.asyncio
async def test_token_version_mismatch_and_cross_account_family_are_rejected(
    client: AsyncClient, create_user_helper, auth_headers_helper, db_session: AsyncSession,
):
    first = await create_user_helper(email="session-owner@example.test")
    second = await create_user_helper(email="session-foreign@example.test")
    first_headers = await auth_headers_helper(first)
    second_headers = await auth_headers_helper(second)
    foreign_sid = decode_access_token(_token(second_headers))["sid"]
    cross_account = create_access_token(
        str(first.id), session_id=foreign_sid, token_version=first.token_version,
    )
    assert (await client.get("/api/v1/auth/me", headers={
        "Authorization": f"Bearer {cross_account}",
    })).status_code == 401

    first.token_version += 1
    await db_session.commit()
    assert (await client.get("/api/v1/auth/me", headers=first_headers)).status_code == 401


@pytest.mark.asyncio
async def test_expired_and_inconsistent_session_families_are_rejected(
    client: AsyncClient, create_user_helper, auth_headers_helper, db_session: AsyncSession,
):
    user = await create_user_helper(email="session-state@example.test")
    expired_headers = await auth_headers_helper(user)
    expired_sid = decode_access_token(_token(expired_headers))["sid"]
    expired_record = await db_session.scalar(select(RefreshTokenRecord).where(
        RefreshTokenRecord.user_id == user.id,
        RefreshTokenRecord.family_id == uuid.UUID(expired_sid),
    ))
    expired_record.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    await db_session.commit()
    assert (await client.get("/api/v1/auth/me", headers=expired_headers)).status_code == 401

    inconsistent_headers = await auth_headers_helper(user)
    inconsistent_sid = uuid.UUID(decode_access_token(_token(inconsistent_headers))["sid"])
    old_record = await db_session.scalar(select(RefreshTokenRecord).where(
        RefreshTokenRecord.user_id == user.id,
        RefreshTokenRecord.family_id == inconsistent_sid,
    ))
    old_record.is_revoked = True
    db_session.add(RefreshTokenRecord(
        user_id=user.id, family_id=inconsistent_sid,
        token_hash=hash_token(generate_random_token()),
        expires_at=datetime.now(timezone.utc) + timedelta(days=1),
    ))
    await db_session.commit()
    assert (await client.get("/api/v1/auth/me", headers=inconsistent_headers)).status_code == 401


@pytest.mark.asyncio
async def test_logout_all_counts_logical_sessions_and_invalidates_old_access(
    client: AsyncClient, create_user_helper, auth_headers_helper,
):
    user = await create_user_helper(email="logout-all@example.test")
    first = await auth_headers_helper(user)
    second = await auth_headers_helper(user)
    response = await client.post("/api/v1/auth/logout-all", headers=first)
    assert response.status_code == 200
    assert response.json()["sessions_revoked"] == 2
    assert (await client.get("/api/v1/auth/me", headers=first)).status_code == 401
    assert (await client.get("/api/v1/auth/me", headers=second)).status_code == 401


@pytest.mark.asyncio
async def test_password_change_is_atomic_and_requires_fresh_authentication(
    client: AsyncClient, create_user_helper, auth_headers_helper,
    fake_redis_async, monkeypatch, db_session: AsyncSession,
):
    monkeypatch.setattr(identity_service, "get_async_redis_client", lambda: fake_redis_async)
    user = await create_user_helper(email="change-password@example.test", password="CurrentPass123!")
    headers = await auth_headers_helper(user)
    old_hash = user.hashed_password

    changed = await client.post("/api/v1/auth/change-password", headers=headers, json={
        "current_password": "CurrentPass123!", "new_password": "NewPassword456!",
    })
    assert changed.status_code == 200
    persisted = await db_session.scalar(select(User).where(User.id == user.id))
    assert persisted.token_version == 2
    assert persisted.hashed_password != old_hash
    assert await db_session.scalar(select(RefreshTokenRecord.id).where(
        RefreshTokenRecord.user_id == user.id,
        RefreshTokenRecord.is_revoked.is_(False),
    )) is None
    assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 401


@pytest.mark.asyncio
async def test_incorrect_password_and_validation_errors_do_not_echo_or_revoke(
    client: AsyncClient, create_user_helper, auth_headers_helper,
    fake_redis_async, monkeypatch, db_session: AsyncSession,
):
    monkeypatch.setattr(identity_service, "get_async_redis_client", lambda: fake_redis_async)
    user = await create_user_helper(email="wrong-password@example.test", password="CurrentPass123!")
    headers = await auth_headers_helper(user)
    secret = "NeverEchoThisPassword123!"
    rejected = await client.post("/api/v1/auth/change-password", headers=headers, json={
        "current_password": secret, "new_password": "NewPassword456!",
    })
    assert rejected.status_code == 400
    assert rejected.json()["code"] == "INVALID_CURRENT_PASSWORD"
    assert secret not in rejected.text
    assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 200

    invalid = await client.post("/api/v1/auth/change-password", headers=headers, json={
        "current_password": "CurrentPass123!", "new_password": secret, "unexpected": "field",
    })
    assert invalid.status_code == 422
    assert secret not in invalid.text
    persisted = await db_session.scalar(select(User).where(User.id == user.id))
    assert persisted.token_version == 1


@pytest.mark.asyncio
async def test_unchanged_password_has_a_distinct_safe_error(
    client: AsyncClient, create_user_helper, auth_headers_helper,
    fake_redis_async, monkeypatch,
):
    monkeypatch.setattr(identity_service, "get_async_redis_client", lambda: fake_redis_async)
    user = await create_user_helper(email="unchanged-password@example.test", password="CurrentPass123!")
    response = await client.post("/api/v1/auth/change-password", headers=await auth_headers_helper(user), json={
        "current_password": "CurrentPass123!", "new_password": "CurrentPass123!",
    })
    assert response.status_code == 400
    assert response.json()["code"] == "PASSWORD_UNCHANGED"
    assert "CurrentPass123!" not in response.text


@pytest.mark.asyncio
async def test_password_change_preserves_exact_password_contents(
    client: AsyncClient, create_user_helper, auth_headers_helper,
    fake_redis_async, monkeypatch,
):
    monkeypatch.setattr(identity_service, "get_async_redis_client", lambda: fake_redis_async)
    old_password = "  OriginalPass123!  "
    new_password = "  NewPassword456!  "
    user = await create_user_helper(email="password-content@example.test", password=old_password)
    changed = await client.post("/api/v1/auth/change-password", headers=await auth_headers_helper(user), json={
        "current_password": old_password, "new_password": new_password,
    })
    assert changed.status_code == 200
    login = await client.post("/api/v1/auth/login", json={"email": user.email, "password": new_password})
    assert login.status_code == 200


@pytest.mark.asyncio
async def test_google_only_account_cannot_create_password_through_change_endpoint(
    client: AsyncClient, db_session: AsyncSession, auth_headers_helper,
):
    user = User(email=f"google-only-{uuid.uuid4()}@example.test", hashed_password=None, is_active=True, is_verified=True)
    db_session.add(user)
    await db_session.commit()
    headers = await auth_headers_helper(user)
    response = await client.post("/api/v1/auth/change-password", headers=headers, json={
        "current_password": "some-password", "new_password": "NewPassword456!",
    })
    assert response.status_code == 409
    assert response.json()["code"] == "PASSWORD_NOT_CONFIGURED"
    assert user.hashed_password is None


@pytest.mark.asyncio
async def test_password_change_attempt_reservation_is_atomic_and_bounded(
    fake_redis_server, monkeypatch,
):
    monkeypatch.setattr(
        identity_service, "get_async_redis_client",
        lambda: fakeredis.aioredis.FakeRedis(server=fake_redis_server, decode_responses=True),
    )
    account_id = uuid.uuid4()

    async def reserve():
        try:
            await identity_service.IdentityService._reserve_password_attempt(account_id)
            return "reserved"
        except AppException as error:
            return error.status_code

    results = await asyncio.gather(*(reserve() for _ in range(8)))
    assert results.count("reserved") == 5
    assert results.count(429) == 3


@pytest.mark.asyncio
async def test_password_change_attempt_reservation_fails_closed_without_redis(monkeypatch):
    def unavailable():
        raise OSError("redis unavailable")

    monkeypatch.setattr(identity_service, "get_async_redis_client", unavailable)
    with pytest.raises(AppException) as rejected:
        await identity_service.IdentityService._reserve_password_attempt(uuid.uuid4())
    assert rejected.value.status_code == 503
    assert rejected.value.code == "PASSWORD_CHANGE_UNAVAILABLE"


@pytest.mark.asyncio
async def test_password_change_rate_limit_returns_retry_after_header(
    client: AsyncClient, create_user_helper, auth_headers_helper,
    fake_redis_server, monkeypatch,
):
    monkeypatch.setattr(
        identity_service, "get_async_redis_client",
        lambda: fakeredis.aioredis.FakeRedis(server=fake_redis_server, decode_responses=True),
    )
    user = await create_user_helper(email="password-rate-limit@example.test", password="CurrentPass123!")
    headers = await auth_headers_helper(user)
    for _ in range(5):
        await identity_service.IdentityService._reserve_password_attempt(user.id)
    response = await client.post("/api/v1/auth/change-password", headers=headers, json={
        "current_password": "CurrentPass123!", "new_password": "NewPassword456!",
    })
    assert response.status_code == 429
    assert response.headers.get("Retry-After") == "900"
    assert response.json()["code"] == "PASSWORD_CHANGE_RATE_LIMITED"
