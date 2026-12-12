"""Read-only workspace Activity listing endpoint."""

import uuid
from typing import Tuple

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_db_session, require_workspace_member
from app.db.models.workspaces import Workspace, WorkspaceMember
from app.modules.activity.schemas import ActivityListingRequest, ActivityListingResponse
from app.modules.activity.service import ActivityService

router = APIRouter(prefix="/workspaces/{workspace_id}/activity", tags=["Workspace Activity"])


@router.post(
    "/listing",
    response_model=ActivityListingResponse,
    status_code=status.HTTP_200_OK,
    summary="List workspace Activity history",
)
async def list_workspace_activity(
    workspace_id: uuid.UUID,
    filters: ActivityListingRequest,
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_workspace_member),
    session: AsyncSession = Depends(get_db_session),
) -> ActivityListingResponse:
    """Return a read-only page within authenticated workspace and RLS context."""
    return await ActivityService.list_workspace_activity(session, workspace_id, filters)
