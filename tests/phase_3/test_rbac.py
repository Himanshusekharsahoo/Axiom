"""Tests for Workspace Role-Based Access Control (RBAC)."""

import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_rbac_role_enforcement(
    client: AsyncClient,
    create_user_helper,
    auth_headers_helper,
):
    """Verify permissions for workspace_admin, researcher, and viewer roles."""
    admin = await create_user_helper(email="rbac_admin@example.com")
    researcher = await create_user_helper(email="rbac_researcher@example.com")
    viewer = await create_user_helper(email="rbac_viewer@example.com")
    outsider = await create_user_helper(email="rbac_outsider@example.com")

    admin_headers = await auth_headers_helper(admin)
    researcher_headers = await auth_headers_helper(researcher)
    viewer_headers = await auth_headers_helper(viewer)
    outsider_headers = await auth_headers_helper(outsider)

    # 1. Admin creates workspace
    ws_res = await client.post(
        "/api/v1/workspaces",
        json={"name": "RBAC Test Workspace", "slug": "rbac-test"},
        headers=admin_headers,
    )
    workspace_id = ws_res.json()["id"]

    # 2. Admin adds researcher and viewer
    await client.post(
        f"/api/v1/workspaces/{workspace_id}/members",
        json={"user_id": str(researcher.id), "role": "researcher"},
        headers=admin_headers,
    )
    await client.post(
        f"/api/v1/workspaces/{workspace_id}/members",
        json={"user_id": str(viewer.id), "role": "viewer"},
        headers=admin_headers,
    )

    # 3. Researcher attempts to add member -> Must fail (403 Forbidden)
    add_by_researcher = await client.post(
        f"/api/v1/workspaces/{workspace_id}/members",
        json={"user_id": str(outsider.id), "role": "viewer"},
        headers=researcher_headers,
    )
    assert add_by_researcher.status_code == 403
    assert "Insufficient workspace permissions" in add_by_researcher.json()["detail"]

    # 4. Researcher creates a project -> Succeeds (201 Created)
    proj_res = await client.post(
        f"/api/v1/workspaces/{workspace_id}/projects",
        json={"name": "GenAI Architectures"},
        headers=researcher_headers,
    )
    assert proj_res.status_code == 201
    project_id = proj_res.json()["id"]

    # 5. Viewer attempts to create a project -> Must fail (403 Forbidden)
    viewer_create_proj = await client.post(
        f"/api/v1/workspaces/{workspace_id}/projects",
        json={"name": "Viewer Prohibited Project"},
        headers=viewer_headers,
    )
    assert viewer_create_proj.status_code == 403

    # 6. Viewer views the project created by researcher -> Succeeds (200 OK)
    viewer_get_proj = await client.get(
        f"/api/v1/workspaces/{workspace_id}/projects/{project_id}",
        headers=viewer_headers,
    )
    assert viewer_get_proj.status_code == 200

    # 7. Viewer attempts to submit a research job -> Must fail (403 Forbidden)
    viewer_submit_job = await client.post(
        f"/api/v1/workspaces/{workspace_id}/research",
        json={"project_id": project_id, "topic": "Quantum Computing"},
        headers=viewer_headers,
    )
    assert viewer_submit_job.status_code == 403

    # 8. Researcher submits a research job -> Succeeds (201 Created)
    researcher_submit_job = await client.post(
        f"/api/v1/workspaces/{workspace_id}/research",
        json={"project_id": project_id, "topic": "Quantum Computing"},
        headers=researcher_headers,
    )
    assert researcher_submit_job.status_code == 201
