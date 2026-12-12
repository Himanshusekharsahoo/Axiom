"""Tests for scoped project CRUD operations within a workspace."""

import uuid
import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_project_crud_lifecycle(
    client: AsyncClient,
    create_user_helper,
    auth_headers_helper,
):
    """Test project creation, listing, retrieval, and 404 handling."""
    user = await create_user_helper(email="project_owner@example.com")
    headers = await auth_headers_helper(user)

    # 1. Create Workspace
    ws_res = await client.post(
        "/api/v1/workspaces",
        json={"name": "Project Workspace", "slug": "proj-ws"},
        headers=headers,
    )
    workspace_id = ws_res.json()["id"]

    # 2. Create Project
    create_res = await client.post(
        f"/api/v1/workspaces/{workspace_id}/projects",
        json={"name": "Transformer Attention Analysis", "description": "Analyzing multi-head attention"},
        headers=headers,
    )
    assert create_res.status_code == 201
    proj_data = create_res.json()
    assert proj_data["name"] == "Transformer Attention Analysis"
    assert proj_data["workspace_id"] == workspace_id
    project_id = proj_data["id"]

    # 3. Retrieve Project
    get_res = await client.get(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}",
        headers=headers,
    )
    assert get_res.status_code == 200
    assert get_res.json()["id"] == project_id

    # 4. List Projects
    list_res = await client.get(
        f"/api/v1/workspaces/{workspace_id}/projects",
        headers=headers,
    )
    assert list_res.status_code == 200
    projects = list_res.json()
    assert len(projects) == 1
    assert projects[0]["id"] == project_id

    # 5. Non-existent Project returns 404
    fake_proj_id = uuid.uuid4()
    not_found_res = await client.get(
        f"/api/v1/workspaces/{workspace_id}/projects/{fake_proj_id}",
        headers=headers,
    )
    assert not_found_res.status_code == 404
    assert "not found" in not_found_res.json()["detail"].lower()
