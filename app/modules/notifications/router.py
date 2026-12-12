"""Account-wide personal notification API router."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import AuthenticatedSessionContext, get_current_active_user, get_db_session
from app.core.exceptions import AuthenticationError
from app.db.models.identity import User
from app.modules.notifications.schemas import (
    NotificationListingRequest,
    NotificationListingResponse,
    NotificationMarkAllReadResponse,
    NotificationMarkReadResponse,
    NotificationStateResponse,
    NotificationUnreadCountResponse,
)
from app.modules.notifications.service import NotificationService

router = APIRouter(prefix="/notifications", tags=["Notifications"])


def _require_auth_session(request: Request, current_user: User) -> AuthenticatedSessionContext:
    context = getattr(request.state, "auth_session", None)
    if not isinstance(context, AuthenticatedSessionContext) or context.user_id != current_user.id:
        raise AuthenticationError("A validated authenticated session is required")
    return context


def _apply_private_cache_headers(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Pragma"] = "no-cache"


@router.post(
    "/listing",
    response_model=NotificationListingResponse,
    status_code=status.HTTP_200_OK,
    summary="List visible personal notifications across accessible workspaces",
)
async def list_notifications(
    filters: NotificationListingRequest,
    request: Request,
    response: Response,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> NotificationListingResponse:
    auth_session = _require_auth_session(request, current_user)
    _apply_private_cache_headers(response)
    return await NotificationService.list_notifications(session, auth_session, filters)


@router.get(
    "/unread-count",
    response_model=NotificationUnreadCountResponse,
    status_code=status.HTTP_200_OK,
    summary="Get exact visible unread notification count",
)
async def get_unread_count(
    request: Request,
    response: Response,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> NotificationUnreadCountResponse:
    auth_session = _require_auth_session(request, current_user)
    _apply_private_cache_headers(response)
    return await NotificationService.get_unread_count(session, auth_session)


@router.get(
    "/state",
    response_model=NotificationStateResponse,
    status_code=status.HTTP_200_OK,
    summary="Get lightweight account notification polling and change-detection state",
)
async def get_notification_state(
    request: Request,
    response: Response,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> NotificationStateResponse:
    auth_session = _require_auth_session(request, current_user)
    _apply_private_cache_headers(response)
    return await NotificationService.get_notification_state(session, auth_session)


@router.post(
    "/read-all",
    response_model=NotificationMarkAllReadResponse,
    status_code=status.HTTP_200_OK,
    summary="Mark all visible unread notifications for the authenticated account as read",
)
async def mark_all_notifications_read(
    request: Request,
    response: Response,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> NotificationMarkAllReadResponse:
    auth_session = _require_auth_session(request, current_user)
    _apply_private_cache_headers(response)
    return await NotificationService.mark_all_notifications_read(session, auth_session)


@router.post(
    "/{notification_id}/read",
    response_model=NotificationMarkReadResponse,
    status_code=status.HTTP_200_OK,
    summary="Mark one visible account notification as read",
)
async def mark_notification_read(
    notification_id: uuid.UUID,
    request: Request,
    response: Response,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> NotificationMarkReadResponse:
    auth_session = _require_auth_session(request, current_user)
    _apply_private_cache_headers(response)
    return await NotificationService.mark_notification_read(
        session, auth_session, notification_id
    )
