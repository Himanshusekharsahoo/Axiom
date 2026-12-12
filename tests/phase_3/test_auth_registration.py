"""Tests for user account registration and validation."""

import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_user_registration_success(client: AsyncClient):
    """Test successful registration with valid email and password."""
    payload = {
        "email": "alice@example.com",
        "password": "ValidPassword123!",
        "full_name": "Alice Researcher",
    }
    response = await client.post("/api/v1/auth/register", json=payload)
    assert response.status_code == 201
    data = response.json()
    assert data["email"] == "alice@example.com"
    assert data["full_name"] == "Alice Researcher"
    assert data["is_active"] is True
    assert "id" in data
    assert "hashed_password" not in data


@pytest.mark.asyncio
async def test_user_registration_duplicate_email(client: AsyncClient):
    """Test that registering an existing email yields 409 Conflict."""
    payload = {
        "email": "duplicate@example.com",
        "password": "ValidPassword123!",
        "full_name": "First User",
    }
    res1 = await client.post("/api/v1/auth/register", json=payload)
    assert res1.status_code == 201

    # Second attempt with same email
    res2 = await client.post("/api/v1/auth/register", json=payload)
    assert res2.status_code == 409
    data = res2.json()
    assert data["code"] == "CONFLICT"
    assert "already exists" in data["detail"].lower()


@pytest.mark.asyncio
async def test_user_registration_short_password(client: AsyncClient):
    """Test that password with less than 8 characters fails with 422."""
    payload = {
        "email": "shortpw@example.com",
        "password": "short",
        "full_name": "Short PW",
    }
    response = await client.post("/api/v1/auth/register", json=payload)
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_user_registration_invalid_email(client: AsyncClient):
    """Test that invalid email format fails with 422."""
    payload = {
        "email": "not-an-email",
        "password": "ValidPassword123!",
    }
    response = await client.post("/api/v1/auth/register", json=payload)
    assert response.status_code == 422
