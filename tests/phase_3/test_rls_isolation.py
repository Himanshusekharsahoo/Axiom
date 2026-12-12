"""Tests for multi-tenant Row-Level Security isolation across workspaces."""

import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_cross_workspace_isolation(
    client: AsyncClient,
    create_user_helper,
    auth_headers_helper,
):
    """Test strict tenant isolation: users from Workspace A cannot access Workspace B entities."""
    user_a = await create_user_helper(email="tenant_a@example.com")
    user_b = await create_user_helper(email="tenant_b@example.com")

    headers_a = await auth_headers_helper(user_a)
    headers_b = await auth_headers_helper(user_b)

    # 1. User A creates Workspace A
    res_a = await client.post(
        "/api/v1/workspaces",
        json={"name": "Workspace Alpha", "slug": "ws-alpha"},
        headers=headers_a,
    )
    assert res_a.status_code == 201
    ws_a_id = res_a.json()["id"]

    # 2. User B creates Workspace B
    res_b = await client.post(
        "/api/v1/workspaces",
        json={"name": "Workspace Beta", "slug": "ws-beta"},
        headers=headers_b,
    )
    assert res_b.status_code == 201
    ws_b_id = res_b.json()["id"]

    # 3. User B creates a project in Workspace B
    proj_b_res = await client.post(
        f"/api/v1/workspaces/{ws_b_id}/projects",
        json={"name": "Project Beta Secret"},
        headers=headers_b,
    )
    assert proj_b_res.status_code == 201
    proj_b_id = proj_b_res.json()["id"]

    # 4. User A attempts to access Workspace B details -> 403 Forbidden
    cross_ws_res = await client.get(
        f"/api/v1/workspaces/{ws_b_id}",
        headers=headers_a,
    )
    assert cross_ws_res.status_code == 403
    assert "not a member" in cross_ws_res.json()["detail"].lower()

    # 5. User A attempts to list projects in Workspace B -> 403 Forbidden
    cross_list_res = await client.get(
        f"/api/v1/workspaces/{ws_b_id}/projects",
        headers=headers_a,
    )
    assert cross_list_res.status_code == 403

    # 6. User A attempts to submit a research job in Workspace B -> 403 Forbidden
    cross_submit_res = await client.post(
        f"/api/v1/workspaces/{ws_b_id}/research",
        json={"project_id": proj_b_id, "topic": "Espionage"},
        headers=headers_a,
    )
    assert cross_submit_res.status_code == 403

    # 7. Verify Workspace lists are strictly isolated
    list_a = await client.get("/api/v1/workspaces", headers=headers_a)
    assert len(list_a.json()) == 1
    assert list_a.json()[0]["id"] == ws_a_id

    list_b = await client.get("/api/v1/workspaces", headers=headers_b)
    assert len(list_b.json()) == 1
    assert list_b.json()[0]["id"] == ws_b_id
