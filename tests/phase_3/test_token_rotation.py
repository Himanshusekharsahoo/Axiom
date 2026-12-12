"""Tests for rotating refresh tokens and the 15-second concurrency grace window."""

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_token
from app.db.models.identity import RefreshTokenRecord


@pytest.mark.asyncio
async def test_token_rotation_and_grace_window(client: AsyncClient, db_session: AsyncSession, create_user_helper):
    """Verify refresh token rotation and 15-second grace window replaying successor pair."""
    user = await create_user_helper(email="rotator@example.com", password="Password123!")

    # 1. Login to get initial token family
    login_res = await client.post(
        "/api/v1/auth/login",
        json={"email": "rotator@example.com", "password": "Password123!"},
    )
    assert login_res.status_code == 200
    token_data_1 = login_res.json()
    refresh_1 = token_data_1["refresh_token"]

    # 2. First rotation (T1 -> T2)
    refresh_res_1 = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": refresh_1},
    )
    assert refresh_res_1.status_code == 200
    token_data_2 = refresh_res_1.json()
    refresh_2 = token_data_2["refresh_token"]
    access_2 = token_data_2["access_token"]
    assert refresh_2 != refresh_1

    # Verify database state of T1
    hash_1 = hash_token(refresh_1)
    stmt_1 = select(RefreshTokenRecord).where(RefreshTokenRecord.token_hash == hash_1)
    res_1 = await db_session.execute(stmt_1)
    rec_1 = res_1.scalar_one()
    assert rec_1.rotated_at is not None
    assert rec_1.successor_encrypted_pair is not None
    assert rec_1.is_revoked is False

    # 3. Present T1 AGAIN immediately (within 15s grace window simulating concurrent network race)
    replay_res = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": refresh_1},
    )
    assert replay_res.status_code == 200
    replayed_data = replay_res.json()
    # Replay returns the exact successor tokens issued previously
    assert replayed_data["access_token"] == access_2
    assert replayed_data["refresh_token"] == refresh_2

    # 4. Proceed normally with T2 -> T3
    refresh_res_2 = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": refresh_2},
    )
    assert refresh_res_2.status_code == 200
    token_data_3 = refresh_res_2.json()
    assert token_data_3["refresh_token"] != refresh_2
