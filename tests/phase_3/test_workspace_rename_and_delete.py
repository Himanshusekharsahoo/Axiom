"""Tests for Workspace Rename (PATCH) and Workspace Soft Delete (DELETE) APIs.

Verifies:
1. Rename Workspace:
   - Authorized workspace_admin / owner can rename.
   - Slug, ID, organization_id, and relationships remain unchanged.
   - Researcher, viewer, and outsider roles are rejected (403 Forbidden).
   - Unauthenticated requests are rejected (401 Unauthorized).
   - Non-existent workspaces return 404 Not Found.
   - Empty, whitespace-only, and excessively long (>255) names are rejected (422).
   - Leading/trailing whitespace is trimmed.
   - Protected fields (id, slug, organization_id, etc.) cannot be injected (422).
   - Updated name appears in subsequent GET list and detail requests.

2. Delete Workspace:
   - Authorized workspace_admin / owner can delete.
   - Soft-delete: sets deleted_at timestamp, preserves workspace row in DB.
   - Associated memberships are transactionally deactivated (is_active = False).
   - Excluded from active workspace listings (GET /workspaces).
   - Cannot be retrieved or modified after deletion (returns 404).
   - Historical documents, projects, and research records are preserved in DB.
   - Repeated deletion requests return 404.
   - Researcher, viewer, and outsider roles are rejected (403 Forbidden).
   - Unauthenticated requests are rejected (401 Unauthorized).
"""

import uuid
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import app.db.models as models


# ==============================================================================
# 1. RENAME WORKSPACE TESTS (PATCH /api/v1/workspaces/{id})
# ==============================================================================

@pytest.mark.asyncio
async def test_rename_workspace_by_owner_success(
    client: AsyncClient,
    create_user_helper,
    auth_headers_helper,
    db_session: AsyncSession,
):
    """Workspace owner/admin can rename workspace; slug and ID remain intact."""
    owner = await create_user_helper(email="owner_rename@example.com")
    headers = await auth_headers_helper(owner)

    # 1. Create workspace
    create_res = await client.post(
        "/api/v1/workspaces",
        json={"name": "Original Name", "slug": "original-slug"},
        headers=headers,
    )
    assert create_res.status_code == 201
    ws_data = create_res.json()
    ws_id = ws_data["id"]
    original_slug = ws_data["slug"]

    # 2. Rename workspace
    rename_res = await client.patch(
        f"/api/v1/workspaces/{ws_id}",
        json={"name": "Renamed Neural Labs", "description": "Updated research scope"},
        headers=headers,
    )
    assert rename_res.status_code == 200
    updated_data = rename_res.json()
    assert updated_data["id"] == ws_id
    assert updated_data["name"] == "Renamed Neural Labs"
    assert updated_data["description"] == "Updated research scope"
    assert updated_data["slug"] == original_slug  # Slug must remain invariant

    # 3. Verify in subsequent detail GET
    get_res = await client.get(f"/api/v1/workspaces/{ws_id}", headers=headers)
    assert get_res.status_code == 200
    assert get_res.json()["name"] == "Renamed Neural Labs"

    # 4. Verify in workspace list GET
    list_res = await client.get("/api/v1/workspaces", headers=headers)
    assert list_res.status_code == 200
    listed_ws = [w for w in list_res.json() if w["id"] == ws_id]
    assert len(listed_ws) == 1
    assert listed_ws[0]["name"] == "Renamed Neural Labs"


@pytest.mark.asyncio
async def test_rename_workspace_by_admin_member_success(
    client: AsyncClient,
    create_user_helper,
    auth_headers_helper,
):
    """An added workspace_admin member can rename the workspace."""
    owner = await create_user_helper(email="ws_owner@example.com")
    co_admin = await create_user_helper(email="ws_coadmin@example.com")
    owner_headers = await auth_headers_helper(owner)
    co_admin_headers = await auth_headers_helper(co_admin)

    # Create workspace
    ws_res = await client.post(
        "/api/v1/workspaces",
        json={"name": "CoAdmin Workspace", "slug": "coadmin-ws"},
        headers=owner_headers,
    )
    ws_id = ws_res.json()["id"]

    # Add co-admin
    await client.post(
        f"/api/v1/workspaces/{ws_id}/members",
        json={"user_id": str(co_admin.id), "role": "workspace_admin"},
        headers=owner_headers,
    )

    # Co-admin renames workspace
    rename_res = await client.patch(
        f"/api/v1/workspaces/{ws_id}",
        json={"name": "CoAdmin Modified Name"},
        headers=co_admin_headers,
    )
    assert rename_res.status_code == 200
    assert rename_res.json()["name"] == "CoAdmin Modified Name"


@pytest.mark.asyncio
async def test_rename_workspace_by_researcher_forbidden(
    client: AsyncClient,
    create_user_helper,
    auth_headers_helper,
):
    """A member with 'researcher' role cannot rename the workspace (403 Forbidden)."""
    owner = await create_user_helper(email="owner_r@example.com")
    researcher = await create_user_helper(email="researcher_r@example.com")
    owner_headers = await auth_headers_helper(owner)
    researcher_headers = await auth_headers_helper(researcher)

    ws_res = await client.post(
        "/api/v1/workspaces",
        json={"name": "Researcher Prohibited WS", "slug": "researcher-prohibited-ws"},
        headers=owner_headers,
    )
    ws_id = ws_res.json()["id"]

    await client.post(
        f"/api/v1/workspaces/{ws_id}/members",
        json={"user_id": str(researcher.id), "role": "researcher"},
        headers=owner_headers,
    )

    rename_res = await client.patch(
        f"/api/v1/workspaces/{ws_id}",
        json={"name": "Researcher Hijack"},
        headers=researcher_headers,
    )
    assert rename_res.status_code == 403
    assert "Insufficient workspace permissions" in rename_res.json()["detail"]


@pytest.mark.asyncio
async def test_rename_workspace_by_viewer_forbidden(
    client: AsyncClient,
    create_user_helper,
    auth_headers_helper,
):
    """A member with 'viewer' role cannot rename the workspace (403 Forbidden)."""
    owner = await create_user_helper(email="owner_v@example.com")
    viewer = await create_user_helper(email="viewer_v@example.com")
    owner_headers = await auth_headers_helper(owner)
    viewer_headers = await auth_headers_helper(viewer)

    ws_res = await client.post(
        "/api/v1/workspaces",
        json={"name": "Viewer Prohibited WS", "slug": "viewer-prohibited-ws"},
        headers=owner_headers,
    )
    ws_id = ws_res.json()["id"]

    await client.post(
        f"/api/v1/workspaces/{ws_id}/members",
        json={"user_id": str(viewer.id), "role": "viewer"},
        headers=owner_headers,
    )

    rename_res = await client.patch(
        f"/api/v1/workspaces/{ws_id}",
        json={"name": "Viewer Hijack"},
        headers=viewer_headers,
    )
    assert rename_res.status_code == 403


@pytest.mark.asyncio
async def test_rename_workspace_by_unauthenticated_unauthorized(
    client: AsyncClient,
):
    """Unauthenticated rename requests are rejected with 401 Unauthorized."""
    random_id = uuid.uuid4()
    res = await client.patch(
        f"/api/v1/workspaces/{random_id}",
        json={"name": "Anonymous Rename"},
    )
    assert res.status_code == 401


@pytest.mark.asyncio
async def test_rename_workspace_by_outsider_forbidden(
    client: AsyncClient,
    create_user_helper,
    auth_headers_helper,
):
    """A non-member user attempting to rename another's workspace is rejected with 403 Forbidden."""
    owner = await create_user_helper(email="owner_iso@example.com")
    outsider = await create_user_helper(email="outsider_iso@example.com")
    owner_headers = await auth_headers_helper(owner)
    outsider_headers = await auth_headers_helper(outsider)

    ws_res = await client.post(
        "/api/v1/workspaces",
        json={"name": "Isolated WS", "slug": "isolated-ws"},
        headers=owner_headers,
    )
    ws_id = ws_res.json()["id"]

    res = await client.patch(
        f"/api/v1/workspaces/{ws_id}",
        json={"name": "Outsider Takeover"},
        headers=outsider_headers,
    )
    assert res.status_code == 403
    assert "not a member" in res.json()["detail"].lower()


@pytest.mark.asyncio
async def test_rename_workspace_not_found(
    client: AsyncClient,
    create_user_helper,
    auth_headers_helper,
):
    """Non-existent workspace returns 404 or 403 (membership check fails first)."""
    user = await create_user_helper(email="user_nf@example.com")
    headers = await auth_headers_helper(user)

    non_existent_id = uuid.uuid4()
    res = await client.patch(
        f"/api/v1/workspaces/{non_existent_id}",
        json={"name": "Does Not Matter"},
        headers=headers,
    )
    # Since the user is not a member of a non-existent workspace, 403 is returned
    assert res.status_code in (403, 404)


@pytest.mark.asyncio
async def test_rename_workspace_validation(
    client: AsyncClient,
    create_user_helper,
    auth_headers_helper,
):
    """Validation: empty, whitespace-only, and excessively long names are rejected (422)."""
    owner = await create_user_helper(email="owner_val@example.com")
    headers = await auth_headers_helper(owner)

    ws_res = await client.post(
        "/api/v1/workspaces",
        json={"name": "Validation WS", "slug": "validation-ws"},
        headers=headers,
    )
    ws_id = ws_res.json()["id"]

    # 1. Empty string
    empty_res = await client.patch(
        f"/api/v1/workspaces/{ws_id}",
        json={"name": ""},
        headers=headers,
    )
    assert empty_res.status_code == 422

    # 2. Whitespace only
    ws_only_res = await client.patch(
        f"/api/v1/workspaces/{ws_id}",
        json={"name": "    \t   "},
        headers=headers,
    )
    assert ws_only_res.status_code == 422

    # 3. Excessively long (> 255 chars)
    too_long_name = "X" * 256
    long_res = await client.patch(
        f"/api/v1/workspaces/{ws_id}",
        json={"name": too_long_name},
        headers=headers,
    )
    assert long_res.status_code == 422

    # 4. Trimming: Leading and trailing whitespace should be cleaned
    padded_res = await client.patch(
        f"/api/v1/workspaces/{ws_id}",
        json={"name": "   Trimmed Workspace Name   "},
        headers=headers,
    )
    assert padded_res.status_code == 200
    assert padded_res.json()["name"] == "Trimmed Workspace Name"


@pytest.mark.asyncio
async def test_rename_workspace_rejects_extra_protected_fields(
    client: AsyncClient,
    create_user_helper,
    auth_headers_helper,
):
    """Extra forbidden fields (e.g. attempting to alter slug or id) are rejected with 422."""
    owner = await create_user_helper(email="owner_extra@example.com")
    headers = await auth_headers_helper(owner)

    ws_res = await client.post(
        "/api/v1/workspaces",
        json={"name": "Extra Fields WS", "slug": "extra-fields-ws"},
        headers=headers,
    )
    ws_id = ws_res.json()["id"]

    res = await client.patch(
        f"/api/v1/workspaces/{ws_id}",
        json={"name": "New Name", "slug": "malicious-new-slug"},
        headers=headers,
    )
    assert res.status_code == 422


# ==============================================================================
# 2. DELETE WORKSPACE TESTS (DELETE /api/v1/workspaces/{id})
# ==============================================================================

@pytest.mark.asyncio
async def test_delete_workspace_by_owner_soft_delete(
    client: AsyncClient,
    create_user_helper,
    auth_headers_helper,
    db_session: AsyncSession,
):
    """Workspace owner can soft-delete workspace: deleted_at is set, memberships deactivated."""
    owner = await create_user_helper(email="owner_del@example.com")
    headers = await auth_headers_helper(owner)

    # 1. Create workspace
    create_res = await client.post(
        "/api/v1/workspaces",
        json={"name": "Workspace To Delete", "slug": "ws-to-delete"},
        headers=headers,
    )
    assert create_res.status_code == 201
    ws_id = create_res.json()["id"]

    # 2. Delete workspace
    del_res = await client.delete(f"/api/v1/workspaces/{ws_id}", headers=headers)
    assert del_res.status_code == 200
    del_data = del_res.json()
    assert del_data["message"] == "Workspace deleted successfully"
    assert del_data["id"] == ws_id

    # 3. Verify in database: row still exists, deleted_at is set, slug is retired
    ws_uuid = uuid.UUID(ws_id)
    ws_query = select(models.Workspace).where(models.Workspace.id == ws_uuid)
    ws_db = (await db_session.execute(ws_query)).scalar_one_or_none()
    assert ws_db is not None
    assert ws_db.deleted_at is not None
    assert "__deleted_" in ws_db.slug
    assert ws_db.slug.startswith("ws-to-delete__deleted_")
    assert len(ws_db.slug) <= 100
    assert ws_db.name == "Workspace To Delete"
    assert ws_db.id == ws_uuid

    # 4. Verify in database: memberships are deactivated (is_active = False)
    mem_query = select(models.WorkspaceMember).where(models.WorkspaceMember.workspace_id == ws_uuid)
    memberships = (await db_session.execute(mem_query)).scalars().all()
    assert len(memberships) >= 1
    for m in memberships:
        assert m.is_active is False

    # 5. Verify excluded from active workspace listings
    list_res = await client.get("/api/v1/workspaces", headers=headers)
    assert list_res.status_code == 200
    active_ids = [w["id"] for w in list_res.json()]
    assert ws_id not in active_ids

    # 6. Verify cannot be retrieved as active workspace (GET returns 404)
    get_res = await client.get(f"/api/v1/workspaces/{ws_id}", headers=headers)
    assert get_res.status_code in (403, 404)

    # 7. Repeated deletion returns 404 (or 403 because membership is inactive)
    repeat_res = await client.delete(f"/api/v1/workspaces/{ws_id}", headers=headers)
    assert repeat_res.status_code in (403, 404)


@pytest.mark.asyncio
async def test_delete_workspace_by_researcher_forbidden(
    client: AsyncClient,
    create_user_helper,
    auth_headers_helper,
):
    """Researcher cannot delete a workspace (403 Forbidden)."""
    owner = await create_user_helper(email="owner_del_r@example.com")
    researcher = await create_user_helper(email="researcher_del_r@example.com")
    owner_headers = await auth_headers_helper(owner)
    researcher_headers = await auth_headers_helper(researcher)

    ws_res = await client.post(
        "/api/v1/workspaces",
        json={"name": "Protected From Researcher", "slug": "protected-del-r"},
        headers=owner_headers,
    )
    ws_id = ws_res.json()["id"]

    await client.post(
        f"/api/v1/workspaces/{ws_id}/members",
        json={"user_id": str(researcher.id), "role": "researcher"},
        headers=owner_headers,
    )

    del_res = await client.delete(f"/api/v1/workspaces/{ws_id}", headers=researcher_headers)
    assert del_res.status_code == 403
    assert "Insufficient workspace permissions" in del_res.json()["detail"]


@pytest.mark.asyncio
async def test_delete_workspace_by_viewer_forbidden(
    client: AsyncClient,
    create_user_helper,
    auth_headers_helper,
):
    """Viewer cannot delete a workspace (403 Forbidden)."""
    owner = await create_user_helper(email="owner_del_v@example.com")
    viewer = await create_user_helper(email="viewer_del_v@example.com")
    owner_headers = await auth_headers_helper(owner)
    viewer_headers = await auth_headers_helper(viewer)

    ws_res = await client.post(
        "/api/v1/workspaces",
        json={"name": "Protected From Viewer", "slug": "protected-del-v"},
        headers=owner_headers,
    )
    ws_id = ws_res.json()["id"]

    await client.post(
        f"/api/v1/workspaces/{ws_id}/members",
        json={"user_id": str(viewer.id), "role": "viewer"},
        headers=owner_headers,
    )

    del_res = await client.delete(f"/api/v1/workspaces/{ws_id}", headers=viewer_headers)
    assert del_res.status_code == 403


@pytest.mark.asyncio
async def test_delete_workspace_by_unauthenticated(
    client: AsyncClient,
):
    """Unauthenticated delete requests are rejected with 401."""
    random_id = uuid.uuid4()
    res = await client.delete(f"/api/v1/workspaces/{random_id}")
    assert res.status_code == 401


@pytest.mark.asyncio
async def test_delete_workspace_preserves_historical_data(
    client: AsyncClient,
    create_user_helper,
    auth_headers_helper,
    db_session: AsyncSession,
):
    """Deleting a workspace preserves documents, projects, and related entities in the database."""
    owner = await create_user_helper(email="owner_history@example.com")
    headers = await auth_headers_helper(owner)

    # 1. Create workspace
    ws_res = await client.post(
        "/api/v1/workspaces",
        json={"name": "Historical WS", "slug": "historical-ws"},
        headers=headers,
    )
    ws_id = ws_res.json()["id"]
    ws_uuid = uuid.UUID(ws_id)

    # 2. Create a project in workspace
    proj_res = await client.post(
        f"/api/v1/workspaces/{ws_id}/projects",
        json={"name": "Durable Project"},
        headers=headers,
    )
    assert proj_res.status_code == 201
    proj_id = proj_res.json()["id"]

    # 3. Add a document directly in DB scoped to this workspace
    doc = models.Document(
        id=uuid.uuid4(),
        workspace_id=ws_uuid,
        project_id=uuid.UUID(proj_id),
        title="Critical Historical Spec",
        original_filename="spec.pdf",
        file_type="pdf",
        file_size_bytes=1024,
        s3_key="durable/spec.pdf",
        sha256_checksum="hash-123456",
        parsing_status="completed",
    )
    db_session.add(doc)
    await db_session.commit()

    # 4. Delete workspace
    del_res = await client.delete(f"/api/v1/workspaces/{ws_id}", headers=headers)
    assert del_res.status_code == 200

    # 5. Verify the project row still exists in DB
    proj_query = select(models.Project).where(models.Project.id == uuid.UUID(proj_id))
    proj_db = (await db_session.execute(proj_query)).scalar_one_or_none()
    assert proj_db is not None
    assert proj_db.name == "Durable Project"

    # 6. Verify the document row still exists in DB
    doc_query = select(models.Document).where(models.Document.id == doc.id)
    doc_db = (await db_session.execute(doc_query)).scalar_one_or_none()
    assert doc_db is not None
    assert doc_db.title == "Critical Historical Spec"


# ==============================================================================
# 3. SLUG RETIREMENT & REUSE VERIFICATION TESTS
# ==============================================================================

@pytest.mark.asyncio
async def test_soft_delete_retires_slug_within_100_chars_and_preserves_identity(
    client: AsyncClient,
    create_user_helper,
    auth_headers_helper,
    db_session: AsyncSession,
):
    """Soft-deleting a workspace with a maximum length (100 char) slug retires it cleanly within 100 chars."""
    owner = await create_user_helper(email="owner_max_slug@example.com")
    headers = await auth_headers_helper(owner)

    # 100-character slug: 10 repetitions of "0123456789"
    max_slug = "s" * 100
    create_res = await client.post(
        "/api/v1/workspaces",
        json={"name": "Max Slug Workspace", "slug": max_slug},
        headers=headers,
    )
    assert create_res.status_code == 201
    ws_id = create_res.json()["id"]
    ws_uuid = uuid.UUID(ws_id)

    # Delete workspace
    del_res = await client.delete(f"/api/v1/workspaces/{ws_id}", headers=headers)
    assert del_res.status_code == 200

    # Verify retired slug
    ws_query = select(models.Workspace).where(models.Workspace.id == ws_uuid)
    ws_db = (await db_session.execute(ws_query)).scalar_one_or_none()
    assert ws_db is not None
    assert ws_db.name == "Max Slug Workspace"  # Name preserved
    assert ws_db.id == ws_uuid  # UUID preserved
    assert ws_db.deleted_at is not None
    assert len(ws_db.slug) <= 100  # Strictly within 100 char limit
    assert "__deleted_" in ws_db.slug
    # Ensure archival uniqueness suffix is intact at the end
    parts = ws_db.slug.split("__deleted_")
    assert len(parts) == 2
    suffix = parts[1]
    # Suffix format: <timestamp>_<8-char-hex>
    timestamp_str, hex_suffix = suffix.split("_")
    assert timestamp_str.isdigit()
    assert len(hex_suffix) == 8


@pytest.mark.asyncio
async def test_workspace_creation_slug_reuse_after_soft_delete(
    client: AsyncClient,
    create_user_helper,
    auth_headers_helper,
    db_session: AsyncSession,
):
    """A new workspace can immediately reuse the original slug after the old one was soft-deleted."""
    owner = await create_user_helper(email="owner_reuse@example.com")
    headers = await auth_headers_helper(owner)

    target_name = "Neural Synthesis Labs"
    target_slug = "neural-synthesis-labs"

    # 1. Create first workspace with name/slug
    res1 = await client.post(
        "/api/v1/workspaces",
        json={"name": target_name, "slug": target_slug},
        headers=headers,
    )
    assert res1.status_code == 201
    ws1_id = res1.json()["id"]
    assert res1.json()["slug"] == target_slug

    # 2. Soft-delete the first workspace
    del_res = await client.delete(f"/api/v1/workspaces/{ws1_id}", headers=headers)
    assert del_res.status_code == 200

    # Verify first workspace slug was retired in DB
    ws1_uuid = uuid.UUID(ws1_id)
    ws1_db = (await db_session.execute(
        select(models.Workspace).where(models.Workspace.id == ws1_uuid)
    )).scalar_one_or_none()
    assert ws1_db is not None
    assert ws1_db.deleted_at is not None
    assert ws1_db.slug.startswith(f"{target_slug}__deleted_")
    assert ws1_db.name == target_name

    # 3. Create a second workspace with the EXACT SAME name and slug
    res2 = await client.post(
        "/api/v1/workspaces",
        json={"name": target_name, "slug": target_slug},
        headers=headers,
    )
    assert res2.status_code == 201
    ws2_id = res2.json()["id"]
    assert ws2_id != ws1_id  # Distinct workspace entity
    assert res2.json()["slug"] == target_slug  # Reused original clean slug
    assert res2.json()["name"] == target_name

    # 4. Verify both exist in DB: one active with target_slug, one deleted with retired slug
    ws2_uuid = uuid.UUID(ws2_id)
    ws2_db = (await db_session.execute(
        select(models.Workspace).where(models.Workspace.id == ws2_uuid)
    )).scalar_one_or_none()
    assert ws2_db is not None
    assert ws2_db.deleted_at is None
    assert ws2_db.slug == target_slug

    # 5. Verify workspace listing returns only the newly created active workspace
    list_res = await client.get("/api/v1/workspaces", headers=headers)
    assert list_res.status_code == 200
    active_ids = [w["id"] for w in list_res.json()]
    assert ws2_id in active_ids
    assert ws1_id not in active_ids


@pytest.mark.asyncio
async def test_soft_delete_transaction_rollback_on_failure(
    create_user_helper,
    db_session: AsyncSession,
):
    """If an unhandled database exception occurs during delete, slug and memberships remain unmodified."""
    from unittest.mock import patch
    from app.modules.workspaces.service import WorkspaceService

    user = await create_user_helper(email="owner_rollback@example.com")

    # Manually create a workspace and active member in DB
    ws_id = uuid.uuid4()
    ws = models.Workspace(
        id=ws_id,
        name="Rollback Workspace",
        slug="rollback-workspace",
    )
    db_session.add(ws)
    member = models.WorkspaceMember(
        id=uuid.uuid4(),
        workspace_id=ws_id,
        user_id=user.id,
        role="workspace_admin",
        is_active=True,
    )
    db_session.add(member)
    await db_session.commit()

    # Simulate a failure during session.commit in delete_workspace
    with patch.object(db_session, "commit", side_effect=RuntimeError("Simulated DB commit error")):
        with pytest.raises(RuntimeError, match="Simulated DB commit error"):
            await WorkspaceService.delete_workspace(db_session, ws_id)

    # Roll back the test session so it can be queried cleanly
    await db_session.rollback()

    # Verify that the workspace slug was NOT changed and deleted_at was NOT committed
    reloaded_ws = (await db_session.execute(
        select(models.Workspace).where(models.Workspace.id == ws_id)
    )).scalar_one_or_none()
    assert reloaded_ws is not None
    assert reloaded_ws.slug == "rollback-workspace"
    assert reloaded_ws.deleted_at is None

    # Verify member is still active
    reloaded_member = (await db_session.execute(
        select(models.WorkspaceMember).where(models.WorkspaceMember.workspace_id == ws_id)
    )).scalar_one_or_none()
    assert reloaded_member is not None
    assert reloaded_member.is_active is True

