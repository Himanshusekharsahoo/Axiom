"""Focused workspace Settings contract and mutation regression source."""

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.activity import ActivityEvent
from app.db.models.identity import RefreshTokenRecord
from app.db.models.workspaces import Workspace


async def _create_workspace(client: AsyncClient, headers, name="Settings Workspace"):
    response = await client.post("/api/v1/workspaces", headers=headers,
                                 json={"name": name, "slug": f"settings-{uuid.uuid4().hex[:10]}"})
    assert response.status_code == 201
    return response.json()


@pytest.mark.asyncio
async def test_settings_contract_returns_authoritative_member_role_and_permissions(
    client: AsyncClient, create_user_helper, auth_headers_helper,
):
    admin = await create_user_helper(email="workspace-settings-admin@example.test")
    researcher = await create_user_helper(email="workspace-settings-researcher@example.test")
    outsider = await create_user_helper(email="workspace-settings-outsider@example.test")
    admin_headers = await auth_headers_helper(admin)
    researcher_headers = await auth_headers_helper(researcher)
    outsider_headers = await auth_headers_helper(outsider)
    workspace = await _create_workspace(client, admin_headers)
    workspace_id = workspace["id"]
    await client.patch(f"/api/v1/workspaces/{workspace_id}", headers=admin_headers,
                       json={"name": workspace["name"], "description": "Private workspace details"})
    await client.post(f"/api/v1/workspaces/{workspace_id}/members", headers=admin_headers,
                      json={"user_id": str(researcher.id), "role": "researcher"})

    admin_response = await client.get(f"/api/v1/workspaces/{workspace_id}/settings", headers=admin_headers)
    member_response = await client.get(f"/api/v1/workspaces/{workspace_id}/settings", headers=researcher_headers)
    assert admin_response.status_code == member_response.status_code == 200
    admin_data, member_data = admin_response.json(), member_response.json()
    assert admin_data["id"] == workspace_id
    assert admin_data["name"] == workspace["name"]
    assert admin_data["description"] == "Private workspace details"
    assert admin_data["created_at"] == workspace["created_at"]
    assert admin_data["current_user_role"] == "workspace_admin"
    assert admin_data["can_update_settings"] is True
    assert admin_data["can_delete_workspace"] is True
    assert member_data["current_user_role"] == "researcher"
    assert member_data["can_update_settings"] is False
    assert member_data["can_delete_workspace"] is False
    assert "members" not in admin_data and "user_id" not in admin_data
    assert (await client.get(f"/api/v1/workspaces/{workspace_id}/settings", headers=outsider_headers)).status_code == 403


@pytest.mark.asyncio
async def test_workspace_description_patch_preserves_omitted_value_and_clears_explicit_null(
    client: AsyncClient, create_user_helper, auth_headers_helper,
):
    user = await create_user_helper(email="workspace-description-settings@example.test")
    headers = await auth_headers_helper(user)
    workspace = await _create_workspace(client, headers)
    path = f"/api/v1/workspaces/{workspace['id']}"
    set_description = await client.patch(path, headers=headers,
                                         json={"name": workspace["name"], "description": "Keep until cleared"})
    omitted_description = await client.patch(path, headers=headers, json={"name": workspace["name"]})
    cleared_description = await client.patch(path, headers=headers,
                                             json={"name": workspace["name"], "description": None})
    assert set_description.status_code == omitted_description.status_code == cleared_description.status_code == 200
    assert omitted_description.json()["description"] == "Keep until cleared"
    assert cleared_description.json()["description"] is None


@pytest.mark.asyncio
async def test_rename_activity_is_recorded_only_for_actual_name_change(
    client: AsyncClient, db_session: AsyncSession, create_user_helper, auth_headers_helper,
):
    user = await create_user_helper(email="workspace-settings-activity@example.test")
    headers = await auth_headers_helper(user)
    workspace = await _create_workspace(client, headers)
    path = f"/api/v1/workspaces/{workspace['id']}"
    await client.patch(path, headers=headers, json={"name": workspace["name"], "description": "description only"})
    await client.patch(path, headers=headers, json={"name": workspace["name"]})
    before_rename = await db_session.scalar(select(func.count()).select_from(ActivityEvent).where(
        ActivityEvent.workspace_id == uuid.UUID(workspace["id"]),
        ActivityEvent.event_type == "workspace.renamed",
    ))
    renamed = await client.patch(path, headers=headers, json={"name": "Actual rename"})
    after_rename = await db_session.scalar(select(func.count()).select_from(ActivityEvent).where(
        ActivityEvent.workspace_id == uuid.UUID(workspace["id"]),
        ActivityEvent.event_type == "workspace.renamed",
    ))
    assert renamed.status_code == 200
    assert before_rename == 0
    assert after_rename == 1


@pytest.mark.asyncio
async def test_settings_endpoint_rejects_deleted_and_revoked_workspace_access(
    client: AsyncClient, db_session: AsyncSession, create_user_helper, auth_headers_helper,
):
    user = await create_user_helper(email="workspace-settings-deleted@example.test")
    headers = await auth_headers_helper(user)
    workspace = await _create_workspace(client, headers)
    workspace_id = workspace["id"]
    await client.delete(f"/api/v1/workspaces/{workspace_id}", headers=headers)
    deleted_access = await client.get(f"/api/v1/workspaces/{workspace_id}/settings", headers=headers)
    assert deleted_access.status_code in (403, 404)

    another = await _create_workspace(client, headers, name="Revoked Session Workspace")
    await db_session.execute(
        RefreshTokenRecord.__table__.update().where(RefreshTokenRecord.user_id == user.id)
        .values(is_revoked=True)
    )
    await db_session.commit()
    revoked_access = await client.get(f"/api/v1/workspaces/{another['id']}/settings", headers=headers)
    assert revoked_access.status_code == 401
