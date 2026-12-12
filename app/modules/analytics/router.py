"""Workspace-scoped read-only Analytics API."""

import uuid
from typing import Tuple

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_db_session, require_workspace_member
from app.db.models.workspaces import Workspace, WorkspaceMember
from app.modules.analytics.schemas import AnalyticsRequest, AnalyticsResponse
from app.modules.analytics.service import AnalyticsService


router = APIRouter(prefix="/workspaces/{workspace_id}/analytics", tags=["Workspace Analytics"])


@router.post(
    "/summary",
    response_model=AnalyticsResponse,
    status_code=status.HTTP_200_OK,
    summary="Get workspace Analytics summary",
)
async def get_workspace_analytics_summary(
    workspace_id: uuid.UUID,
    request: AnalyticsRequest,
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_workspace_member),
    session: AsyncSession = Depends(get_db_session),
) -> AnalyticsResponse:
    """Return one authorized tab's aggregate metrics without exposing source records."""
    return await AnalyticsService.summarize(session, workspace_id, request)
