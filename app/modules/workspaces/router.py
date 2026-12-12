"""Workspaces API Router."""

import uuid
from typing import List, Tuple
from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import (
    get_current_active_user,
    get_db_session,
    require_workspace_admin,
    require_workspace_member,
)
from app.db.models.identity import User
from app.db.models.workspaces import Workspace, WorkspaceMember
from app.modules.workspaces.schemas import (
    WorkspaceCreate,
    WorkspaceDeleteResponse,
    WorkspaceMemberAddRequest,
    WorkspaceMemberResponse,
    WorkspaceResponse,
    WorkspaceSettingsResponse,
    WorkspaceUpdate,
)
from app.modules.workspaces.service import WorkspaceService

router = APIRouter(prefix="/workspaces", tags=["Workspaces & RBAC"])


@router.post(
    "",
    response_model=WorkspaceResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new workspace",
)
async def create_workspace(
    data: WorkspaceCreate,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> WorkspaceResponse:
    """Create a new workspace; caller becomes workspace_admin."""
    ws = await WorkspaceService.create_workspace(session, current_user, data)
    return WorkspaceResponse.model_validate(ws)


@router.get(
    "",
    response_model=List[WorkspaceResponse],
    status_code=status.HTTP_200_OK,
    summary="List workspaces for the current user",
)
async def list_workspaces(
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> List[WorkspaceResponse]:
    """Retrieve all workspaces where the caller has active membership."""
    workspaces = await WorkspaceService.list_user_workspaces(session, current_user)
    return [WorkspaceResponse.model_validate(ws) for ws in workspaces]


@router.get(
    "/{workspace_id}",
    response_model=WorkspaceResponse,
    status_code=status.HTTP_200_OK,
    summary="Get workspace details",
)
async def get_workspace(
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_workspace_member),
) -> WorkspaceResponse:
    """Get details of a specific workspace (requires membership)."""
    workspace, _ = context
    return WorkspaceResponse.model_validate(workspace)


@router.get(
    "/{workspace_id}/settings",
    response_model=WorkspaceSettingsResponse,
    status_code=status.HTTP_200_OK,
    summary="Get workspace settings and current member permissions",
)
async def get_workspace_settings(
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_workspace_member),
) -> WorkspaceSettingsResponse:
    """Return workspace Settings data and permissions from the verified membership role."""
    workspace, member = context
    is_admin = member.role == "workspace_admin"
    return WorkspaceSettingsResponse(
        id=workspace.id,
        name=workspace.name,
        description=workspace.description,
        created_at=workspace.created_at,
        current_user_role=member.role,
        can_update_settings=is_admin,
        can_delete_workspace=is_admin,
    )


@router.post(
    "/{workspace_id}/members",
    response_model=WorkspaceMemberResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Add a member to workspace (workspace_admin required)",
)
async def add_workspace_member(
    data: WorkspaceMemberAddRequest,
    workspace_id: uuid.UUID,
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_workspace_admin),
    session: AsyncSession = Depends(get_db_session),
) -> WorkspaceMemberResponse:
    """Add a new member to the workspace with specified role."""
    member = await WorkspaceService.add_workspace_member(session, workspace_id, data)
    return WorkspaceMemberResponse.model_validate(member)


@router.get(
    "/{workspace_id}/members",
    response_model=List[WorkspaceMemberResponse],
    status_code=status.HTTP_200_OK,
    summary="List workspace members (requires membership)",
)
async def list_workspace_members(
    workspace_id: uuid.UUID,
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_workspace_member),
    session: AsyncSession = Depends(get_db_session),
) -> List[WorkspaceMemberResponse]:
    """List all members belonging to this workspace."""
    members = await WorkspaceService.list_workspace_members(session, workspace_id)
    return [WorkspaceMemberResponse.model_validate(m) for m in members]


@router.patch(
    "/{workspace_id}",
    response_model=WorkspaceResponse,
    status_code=status.HTTP_200_OK,
    summary="Rename a workspace (workspace_admin required)",
)
async def rename_workspace(
    data: WorkspaceUpdate,
    workspace_id: uuid.UUID,
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_workspace_admin),
    session: AsyncSession = Depends(get_db_session),
) -> WorkspaceResponse:
    """Rename a workspace; caller must be a workspace_admin."""
    ws = await WorkspaceService.update_workspace(
        session, workspace_id, data, actor_user_id=context[1].user_id
    )
    return WorkspaceResponse.model_validate(ws)


@router.delete(
    "/{workspace_id}",
    response_model=WorkspaceDeleteResponse,
    status_code=status.HTTP_200_OK,
    summary="Delete a workspace via soft-delete (workspace_admin required)",
)
async def delete_workspace(
    workspace_id: uuid.UUID,
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_workspace_admin),
    session: AsyncSession = Depends(get_db_session),
) -> WorkspaceDeleteResponse:
    """Soft-delete a workspace and deactivate all memberships; caller must be a workspace_admin."""
    await WorkspaceService.delete_workspace(session, workspace_id)
    return WorkspaceDeleteResponse(
        message="Workspace deleted successfully",
        id=workspace_id,
    )
