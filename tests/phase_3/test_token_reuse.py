"""Tests for refresh token reuse/theft detection and family revocation."""

from datetime import datetime, timedelta, timezone
import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_token
from app.db.models.identity import RefreshTokenRecord


@pytest.mark.asyncio
async def test_token_reuse_outside_grace_window_revokes_family(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
):
    """Test that presenting a rotated refresh token outside the grace window revokes the whole family."""
    user = await create_user_helper(email="theft_victim@example.com", password="Password123!")

    # 1. Login to get initial token
    login_res = await client.post(
        "/api/v1/auth/login",
        json={"email": "theft_victim@example.com", "password": "Password123!"},
    )
    assert login_res.status_code == 200
    token_1 = login_res.json()["refresh_token"]

    # 2. Rotate T1 -> T2
    rotate_res = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": token_1},
    )
    assert rotate_res.status_code == 200
    token_2 = rotate_res.json()["refresh_token"]

    # 3. Simulate passage of time outside the 15-second grace window (e.g. 30 seconds ago)
    hash_1 = hash_token(token_1)
    twenty_sec_ago = datetime.now(timezone.utc) - timedelta(seconds=30)
    await db_session.execute(
        update(RefreshTokenRecord)
        .where(RefreshTokenRecord.token_hash == hash_1)
        .values(rotated_at=twenty_sec_ago)
    )
    await db_session.commit()

    # 4. An attacker attempts to reuse T1 outside the grace window
    theft_res = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": token_1},
    )
    assert theft_res.status_code == 401
    theft_data = theft_res.json()
    assert theft_data["code"] == "TOKEN_REUSE_DETECTED"
    assert "reuse detected" in theft_data["detail"].lower()

    # 5. Verify that the entire family was invalidated
    hash_2 = hash_token(token_2)
    stmt = select(RefreshTokenRecord).where(RefreshTokenRecord.token_hash == hash_2)
    res = await db_session.execute(stmt)
    rec_2 = res.scalar_one()
    assert rec_2.is_revoked is True

    # 6. Legitimate client presenting T2 is now also denied access
    client_res = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": token_2},
    )
    assert client_res.status_code == 401
    assert client_res.json()["code"] == "TOKEN_REUSE_DETECTED"
