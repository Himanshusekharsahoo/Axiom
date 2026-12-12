"""Storm AI API Dependencies, Authentication & Authorization hooks."""

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import AsyncGenerator, Callable, List, Optional, Tuple
from fastapi import Depends, Header, HTTPException, Path, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import case, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AuthenticationError, AuthorizationError, NotFoundError
from app.core.security import decode_token
from app.db.models.identity import RefreshTokenRecord, User
from app.db.models.workspaces import Workspace, WorkspaceMember
from app.db.session import get_db_session, get_session_factory, set_workspace_context

bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AuthenticatedSessionContext:
    user_id: uuid.UUID
    session_id: uuid.UUID
    token_version: int
    access_expires_at: datetime


async def validate_authenticated_session(context: AuthenticatedSessionContext) -> bool:
    """Revalidate an SSE principal using a fresh database transaction; failures deny access."""
    if datetime.now(timezone.utc) >= context.access_expires_at:
        return False
    try:
        async with get_session_factory()() as session:
            user = (await session.execute(select(User).where(
                User.id == context.user_id,
                User.deleted_at.is_(None),
                User.is_active.is_(True),
                User.token_version == context.token_version,
            ))).scalar_one_or_none()
            if user is None:
                return False
            now = datetime.now(timezone.utc)
            row = (await session.execute(select(
                func.count(RefreshTokenRecord.id),
                func.sum(case((RefreshTokenRecord.is_revoked.is_(True), 1), else_=0)),
                func.sum(case((RefreshTokenRecord.rotated_at.is_(None), 1), else_=0)),
                func.sum(case((RefreshTokenRecord.rotated_at.is_(None)
                               & RefreshTokenRecord.is_revoked.is_(False)
                               & (RefreshTokenRecord.expires_at > now), 1), else_=0)),
            ).where(
                RefreshTokenRecord.user_id == context.user_id,
                RefreshTokenRecord.family_id == context.session_id,
            ))).one()
            total, revoked, unrotated, heads = (int(value or 0) for value in row)
            return total > 0 and revoked == 0 and unrotated == 1 and heads == 1
    except Exception:
        return False


async def get_token_from_header(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> str:
    """Extract and validate bearer token from Authorization header."""
    if credentials is None or not credentials.credentials:
        raise AuthenticationError("Missing or invalid Authorization header")
    return credentials.credentials


async def get_current_user(
    request: Request,
    token: str = Depends(get_token_from_header),
    session: AsyncSession = Depends(get_db_session),
) -> User:
    """Validate JWT access token and return the authenticated user."""
    payload = decode_token(token)
    token_type = payload.get("type")
    if token_type != "access":
        raise AuthenticationError("Invalid token type; access token required")

    sub, sid, token_version = payload.get("sub"), payload.get("sid"), payload.get("tv")
    if not isinstance(sub, str) or not sub:
        raise AuthenticationError("Invalid token payload: missing sub")

    try:
        user_id = uuid.UUID(sub)
    except (ValueError, TypeError):
        raise AuthenticationError("Invalid user ID in token")

    try:
        session_id = uuid.UUID(sid) if isinstance(sid, str) else None
    except (ValueError, TypeError):
        session_id = None
    if session_id is None or isinstance(token_version, bool) or not isinstance(token_version, int) or token_version < 1:
        raise AuthenticationError("Invalid access-token session claims")

    query = select(User).where(User.id == user_id, User.deleted_at.is_(None))
    result = await session.execute(query)
    user = result.scalar_one_or_none()

    if user is None:
        raise AuthenticationError("User not found")

    if not user.is_active or user.token_version != token_version:
        raise AuthenticationError("Access token is no longer valid")

    family_rows = (await session.execute(
        select(
            func.count(RefreshTokenRecord.id),
            func.sum(case((RefreshTokenRecord.is_revoked.is_(True), 1), else_=0)),
            func.sum(case((RefreshTokenRecord.rotated_at.is_(None), 1), else_=0)),
            func.sum(case((
                (RefreshTokenRecord.rotated_at.is_(None))
                & RefreshTokenRecord.is_revoked.is_(False)
                & (RefreshTokenRecord.expires_at > datetime.now(timezone.utc)), 1
            ), else_=0)),
        ).where(
            RefreshTokenRecord.user_id == user_id,
            RefreshTokenRecord.family_id == session_id,
        )
    )).one()
    total, revoked, unrotated, valid_heads = (int(value or 0) for value in family_rows)
    if total < 1 or revoked != 0 or unrotated != 1 or valid_heads != 1:
        raise AuthenticationError("Access token session is no longer valid")

    exp = payload.get("exp")
    if isinstance(exp, bool) or not isinstance(exp, (int, float)):
        raise AuthenticationError("Invalid access token expiration")
    request.state.auth_session = AuthenticatedSessionContext(
        user_id=user_id,
        session_id=session_id,
        token_version=token_version,
        access_expires_at=datetime.fromtimestamp(exp, timezone.utc),
    )

    return user


async def get_current_active_user(
    current_user: User = Depends(get_current_user),
) -> User:
    """Ensure that the authenticated user is currently active."""
    if not current_user.is_active:
        raise AuthorizationError("User account is inactive or disabled")
    return current_user


class WorkspaceAccessVerifier:
    """Dependency for validating workspace membership, applying RLS context, and enforcing RBAC."""

    def __init__(self, allowed_roles: Optional[List[str]] = None) -> None:
        self.allowed_roles = allowed_roles

    async def __call__(
        self,
        workspace_id: uuid.UUID = Path(..., description="Target Workspace UUID"),
        current_user: User = Depends(get_current_active_user),
        session: AsyncSession = Depends(get_db_session),
    ) -> Tuple[Workspace, WorkspaceMember]:
        bind = session.bind
        dialect_name = bind.dialect.name if bind else "postgresql"

        # 1. VERIFY MEMBERSHIP BEFORE MINTING CAPABILITY
        if dialect_name == "postgresql":
            stmt = text("SELECT role, is_active FROM public.verify_workspace_membership(:uid, :wid)")
            res = await session.execute(stmt, {"uid": current_user.id, "wid": workspace_id})
            row = res.first()

            if row is None:
                raise AuthorizationError("Access denied: You are not a member of this workspace")

            if not row.is_active:
                raise AuthorizationError("Access denied: Workspace membership is inactive or revoked")

            if self.allowed_roles and row.role not in self.allowed_roles:
                raise AuthorizationError(
                    f"Insufficient workspace permissions: requires one of {self.allowed_roles}"
                )
            member_role = row.role
            member_active = row.is_active
        else:
            member_query = select(WorkspaceMember).where(
                WorkspaceMember.workspace_id == workspace_id,
                WorkspaceMember.user_id == current_user.id,
            )
            result = await session.execute(member_query)
            member = result.scalar_one_or_none()

            if member is None:
                raise AuthorizationError("Access denied: You are not a member of this workspace")

            if not member.is_active:
                raise AuthorizationError("Access denied: Workspace membership is inactive or revoked")

            if self.allowed_roles and member.role not in self.allowed_roles:
                raise AuthorizationError(
                    f"Insufficient workspace permissions: requires one of {self.allowed_roles}"
                )
            member_role = member.role
            member_active = member.is_active

        # 2. ONLY NOW ESTABLISH CAPABILITY CONTEXT
        await set_workspace_context(session, workspace_id)

        # 3. Fetch workspace details under active capability
        ws_query = select(Workspace).where(Workspace.id == workspace_id)
        ws_result = await session.execute(ws_query)
        workspace = ws_result.scalar_one_or_none()

        if workspace is None or workspace.deleted_at is not None:
            raise NotFoundError("Workspace not found")

        member = WorkspaceMember(
            workspace_id=workspace_id,
            user_id=current_user.id,
            role=member_role,
            is_active=member_active,
        )
        return workspace, member


# Convenience dependencies
require_workspace_member = WorkspaceAccessVerifier()
require_researcher_or_admin = WorkspaceAccessVerifier(allowed_roles=["workspace_admin", "researcher"])
require_workspace_admin = WorkspaceAccessVerifier(allowed_roles=["workspace_admin"])
