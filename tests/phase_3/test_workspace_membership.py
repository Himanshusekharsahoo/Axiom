"""Tests for workspace creation, membership assignment, and member management."""

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession


@pytest.mark.asyncio
async def test_workspace_creation_and_membership(
    client: AsyncClient,
    create_user_helper,
    auth_headers_helper,
):
    """Test workspace creation and automatic assignment of creator as workspace_admin."""
    user = await create_user_helper(email="owner@example.com")
    headers = await auth_headers_helper(user)

    payload = {"name": "Deep Learning Labs", "slug": "deep-learning-labs"}
    response = await client.post("/api/v1/workspaces", json=payload, headers=headers)
    assert response.status_code == 201
    ws_data = response.json()
    assert ws_data["name"] == "Deep Learning Labs"
    assert ws_data["slug"] == "deep-learning-labs"
    workspace_id = ws_data["id"]

    # Verify listing workspaces
    list_res = await client.get("/api/v1/workspaces", headers=headers)
    assert list_res.status_code == 200
    workspaces = list_res.json()
    assert len(workspaces) == 1
    assert workspaces[0]["id"] == workspace_id

    # Verify members list has the owner as workspace_admin
    members_res = await client.get(f"/api/v1/workspaces/{workspace_id}/members", headers=headers)
    assert members_res.status_code == 200
    members = members_res.json()
    assert len(members) == 1
    assert members[0]["user_id"] == str(user.id)
    assert members[0]["role"] == "workspace_admin"


@pytest.mark.asyncio
async def test_add_workspace_member(
    client: AsyncClient,
    create_user_helper,
    auth_headers_helper,
):
    """Test workspace_admin adding a researcher member to the workspace."""
    admin_user = await create_user_helper(email="admin_user@example.com")
    researcher_user = await create_user_helper(email="researcher_user@example.com")
    admin_headers = await auth_headers_helper(admin_user)

    # Admin creates workspace
    ws_res = await client.post(
        "/api/v1/workspaces",
        json={"name": "Quantum Research", "slug": "quantum-research"},
        headers=admin_headers,
    )
    workspace_id = ws_res.json()["id"]

    # Admin adds researcher
    add_payload = {
        "user_id": str(researcher_user.id),
        "role": "researcher",
    }
    add_res = await client.post(
        f"/api/v1/workspaces/{workspace_id}/members",
        json=add_payload,
        headers=admin_headers,
    )
    assert add_res.status_code == 201
    member_data = add_res.json()
    assert member_data["user_id"] == str(researcher_user.id)
    assert member_data["role"] == "researcher"

    # Adding the same user again yields 409 Conflict
    dup_res = await client.post(
        f"/api/v1/workspaces/{workspace_id}/members",
        json=add_payload,
        headers=admin_headers,
    )
    assert dup_res.status_code == 409
