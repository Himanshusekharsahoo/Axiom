"""Tests for system health and readiness probes."""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from httpx import AsyncClient
from unittest.mock import AsyncMock, patch


@pytest.mark.asyncio
async def test_liveness_probe(client: AsyncClient):
    """Verify /health returns 200 with service metadata."""
    response = await client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["version"] == "0.3.0"
    assert "app" in data
    assert "env" in data


@pytest.mark.asyncio
async def test_readiness_probe_healthy(client: AsyncClient):
    """Verify /ready probe returns 200 when database connectivity is established."""
    response = await client.get("/ready")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ready"
    assert data["database"] == "connected"

@pytest.mark.asyncio
async def test_readiness_probe_database_failure(client: AsyncClient):
    """Verify /ready probe returns 503 when database connectivity fails."""
    with patch("app.main.get_engine") as mock_get_engine:
        mock_engine = MagicMock()
        mock_engine.connect.side_effect = ConnectionRefusedError(
            "Database unreachable"
        )
        mock_get_engine.return_value = mock_engine

        response = await client.get("/ready")

        assert response.status_code == 503
        data = response.json()
        assert data["status"] == "not_ready"
        assert "Database connectivity check failed" in data["error"]
