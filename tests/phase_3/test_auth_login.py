"""Tests for user authentication, login, and profile lookup."""

import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_login_success(client: AsyncClient, create_user_helper):
    """Test successful user login returning valid JWT and refresh token."""
    user = await create_user_helper(email="login_user@example.com", password="SecretPassword123!")

    payload = {
        "email": "login_user@example.com",
        "password": "SecretPassword123!",
    }
    response = await client.post("/api/v1/auth/login", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert "access_token" in data
    assert "refresh_token" in data
    assert data["token_type"] == "bearer"
    assert data["expires_in"] > 0

    # Test /auth/me with access token
    headers = {"Authorization": f"Bearer {data['access_token']}"}
    me_res = await client.get("/api/v1/auth/me", headers=headers)
    assert me_res.status_code == 200
    me_data = me_res.json()
    assert me_data["email"] == "login_user@example.com"


@pytest.mark.asyncio
async def test_login_invalid_password(client: AsyncClient, create_user_helper):
    """Test login with wrong password returns 401."""
    await create_user_helper(email="wrongpass@example.com", password="CorrectPassword123!")

    payload = {
        "email": "wrongpass@example.com",
        "password": "WrongPassword456!",
    }
    response = await client.post("/api/v1/auth/login", json=payload)
    assert response.status_code == 401
    assert "Invalid email or password" in response.json()["detail"]


@pytest.mark.asyncio
async def test_login_nonexistent_user(client: AsyncClient):
    """Test login with non-existent user returns 401."""
    payload = {
        "email": "nobody@example.com",
        "password": "SomePassword123!",
    }
    response = await client.post("/api/v1/auth/login", json=payload)
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_login_inactive_user(client: AsyncClient, create_user_helper):
    """Test login with inactive user returns 401."""
    await create_user_helper(email="inactive@example.com", password="ValidPassword123!", is_active=False)

    payload = {
        "email": "inactive@example.com",
        "password": "ValidPassword123!",
    }
    response = await client.post("/api/v1/auth/login", json=payload)
    assert response.status_code == 401
    assert "inactive" in response.json()["detail"].lower()


@pytest.mark.asyncio
async def test_auth_me_unauthorized(client: AsyncClient):
    """Test /auth/me without authorization header returns 401."""
    response = await client.get("/api/v1/auth/me")
    assert response.status_code == 401
