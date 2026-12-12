"""Workspace Domain Service."""

from datetime import datetime, timezone
import logging
import uuid
from typing import List, Optional
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import AuthorizationError, ConflictError, NotFoundError
from app.core.security import generate_bootstrap_assertion
from app.db.models.identity import User
from app.db.models.workspaces import Workspace, WorkspaceMember
from app.db.session import set_workspace_context
from app.modules.workspaces.schemas import (
    WorkspaceCreate,
    WorkspaceMemberAddRequest,
    WorkspaceUpdate,
    slugify,
)
from app.modules.activity import (
    ActivityActorType, ActivityCategory, ActivityEventInput, ActivityEventType,
    ActivityResourceType, append_activity_event,
)

logger = logging.getLogger("storm_ai.workspaces")


class WorkspaceService:
    """Service handling multi-tenant workspaces and member roles."""

    @staticmethod
    async def create_workspace(
        session: AsyncSession,
        user: User,
        data: WorkspaceCreate,
    ) -> Workspace:
        """Create a workspace and automatically assign the creator as workspace_admin."""
        base_slug = data.slug or slugify(data.name)
        if not base_slug:
            base_slug = "workspace"

        bind = session.bind
        dialect_name = bind.dialect.name if bind else "postgresql"

        if dialect_name == "postgresql":
            max_retries = 10
            created_ws_id: Optional[uuid.UUID] = None

            for attempt in range(max_retries):
                if attempt == 0:
                    candidate_slug = base_slug
                else:
                    candidate_slug = f"{base_slug}-{attempt + 1}"

                candidate_ws_id = uuid.uuid4()
                token, expiry_epoch, nonce = generate_bootstrap_assertion(
                    owner_user_id=user.id,
                    workspace_id=candidate_ws_id,
                    name=data.name,
                    slug=candidate_slug,
                    organization_id=data.organization_id,
                    description=getattr(data, "description", None),
                    secret_hex=settings.DATABASE_RLS_HMAC_SECRET,
                    key_id=settings.DATABASE_RLS_KEY_ID,
                    ttl_seconds=settings.DATABASE_RLS_BOOTSTRAP_TTL_SECONDS,
                )

                try:
                    stmt = text("""
                        SELECT public.bootstrap_workspace_with_owner(
                            :ws_id, :name, :slug, :org_id, :description,
                            :owner_id, :expiry, :nonce, :key_id, :token
                        )
                    """)
                    res = await session.execute(
                        stmt,
                        {
                            "ws_id": candidate_ws_id,
                            "name": data.name,
                            "slug": candidate_slug,
                            "org_id": data.organization_id,
                            "description": getattr(data, "description", None),
                            "owner_id": user.id,
                            "expiry": expiry_epoch,
                            "nonce": nonce,
                            "key_id": settings.DATABASE_RLS_KEY_ID,
                            "token": token,
                        },
                    )
                    created_ws_id = res.scalar_one()
                    await set_workspace_context(session, created_ws_id)
                    workspace = await session.scalar(
                        select(Workspace).where(Workspace.id == created_ws_id)
                    )
                    if workspace is None:
                        raise NotFoundError("Workspace bootstrap did not expose its created workspace")
                    await append_activity_event(session, ActivityEventInput(
                        workspace_id=created_ws_id,
                        category=ActivityCategory.WORKSPACE,
                        event_type=ActivityEventType.WORKSPACE_CREATED,
                        occurred_at=workspace.created_at or datetime.now(timezone.utc),
                        actor_type=ActivityActorType.USER,
                        actor_user_id=user.id,
                        resource_type=ActivityResourceType.WORKSPACE,
                        resource_id=created_ws_id,
                        resource_label=workspace.name,
                        idempotency_key=uuid.uuid4(),
                    ))
                    await session.commit()
                    break
                except DBAPIError as exc:
                    await session.rollback()
                    orig = getattr(exc, "orig", None)
                    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
                    err_msg = str(exc).lower()

                    if sqlstate == "23505" or "unique_violation" in err_msg or "workspaces_slug_key" in err_msg:
                        if attempt == max_retries - 1:
                            raise ConflictError(
                                f"Workspace slug collision for '{base_slug}'; retry limit reached"
                            )
                        continue
                    elif sqlstate == "42501" or "unauthorized_organization" in err_msg:
                        raise AuthorizationError(
                            "Unauthorized: You must be an active member of the specified organization"
                        )
                    elif sqlstate == "23503" or "owner_user_not_found" in err_msg:
                        raise AuthorizationError("Owner user is invalid or inactive")
                    elif "bootstrap_assertion" in err_msg or "invalid_bootstrap" in err_msg:
                        raise AuthorizationError(f"Bootstrap assertion rejected: {exc}")
                    else:
                        raise

            if created_ws_id is None:
                raise ConflictError("Failed to bootstrap workspace: exhausted retry attempts")

            # Establish normal workspace capability context for subsequent queries
            await set_workspace_context(session, created_ws_id)
            ws_stmt = select(Workspace).where(Workspace.id == created_ws_id)
            ws_res = await session.execute(ws_stmt)
            workspace = ws_res.scalar_one_or_none()
            if workspace is None:
                raise NotFoundError("Workspace created successfully but not accessible under capability")
            return workspace
        else:
            # Fallback for SQLite in-memory test mode
            ws_id = uuid.uuid4()
            await set_workspace_context(session, ws_id)

            slug = base_slug
            counter = 1
            while True:
                stmt = select(Workspace).where(Workspace.slug == slug)
                res = await session.execute(stmt)
                if res.scalar_one_or_none() is None:
                    break
                slug = f"{base_slug}-{counter}"
                counter += 1

            workspace = Workspace(
                id=ws_id,
                name=data.name,
                slug=slug,
                organization_id=data.organization_id,
            )
            session.add(workspace)
            await session.flush()

            member = WorkspaceMember(
                workspace_id=workspace.id,
                user_id=user.id,
                role="workspace_admin",
            )
            session.add(member)
            await session.flush()
            await append_activity_event(session, ActivityEventInput(
                workspace_id=workspace.id,
                category=ActivityCategory.WORKSPACE,
                event_type=ActivityEventType.WORKSPACE_CREATED,
                occurred_at=workspace.created_at or datetime.now(timezone.utc),
                actor_type=ActivityActorType.USER,
                actor_user_id=user.id,
                resource_type=ActivityResourceType.WORKSPACE,
                resource_id=workspace.id,
                resource_label=workspace.name,
                idempotency_key=uuid.uuid4(),
            ))
            await session.commit()
            await set_workspace_context(session, workspace.id)
            await session.refresh(workspace)
            return workspace

    @staticmethod
    async def list_user_workspaces(
        session: AsyncSession,
        user: User,
    ) -> List[Workspace]:
        """List all workspaces that the user belongs to."""
        bind = session.bind
        dialect_name = bind.dialect.name if bind else "postgresql"

        if dialect_name == "postgresql":
            stmt = text("""
                SELECT id, name, slug, organization_id, description, created_at, updated_at, deleted_at
                  FROM public.list_user_workspaces(:uid)
                 WHERE deleted_at IS NULL
            """)
            res = await session.execute(stmt, {"uid": user.id})
            return [
                Workspace(
                    id=row["id"],
                    name=row["name"],
                    slug=row["slug"],
                    organization_id=row["organization_id"],
                    description=row["description"],
                    created_at=row["created_at"],
                    updated_at=row["updated_at"],
                    deleted_at=row.get("deleted_at"),
                )
                for row in res.mappings()
            ]
        else:
            stmt = (
                select(Workspace)
                .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
                .where(
                    WorkspaceMember.user_id == user.id,
                    WorkspaceMember.is_active.is_(True),
                    Workspace.deleted_at.is_(None),
                )
                .order_by(Workspace.created_at.desc())
            )
            res = await session.execute(stmt)
            return list(res.scalars().all())

    @staticmethod
    async def update_workspace(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        data: WorkspaceUpdate,
        *,
        actor_user_id: uuid.UUID,
    ) -> Workspace:
        """Update workspace name and description preserving slug, id, and tenancy."""
        await set_workspace_context(session, workspace_id)
        stmt = select(Workspace).where(
            Workspace.id == workspace_id,
            Workspace.deleted_at.is_(None),
        )
        res = await session.execute(stmt)
        workspace = res.scalar_one_or_none()
        if workspace is None:
            raise NotFoundError(f"Workspace '{workspace_id}' not found")

        previous_name = workspace.name
        workspace.name = data.name
        if "description" in data.model_fields_set:
            workspace.description = data.description

        now = datetime.now(timezone.utc)
        workspace.updated_at = now
        session.add(workspace)
        if workspace.name != previous_name:
            await append_activity_event(session, ActivityEventInput(
                workspace_id=workspace_id,
                category=ActivityCategory.WORKSPACE,
                event_type=ActivityEventType.WORKSPACE_RENAMED,
                occurred_at=now,
                actor_type=ActivityActorType.USER,
                actor_user_id=actor_user_id,
                resource_type=ActivityResourceType.WORKSPACE,
                resource_id=workspace_id,
                resource_label=workspace.name,
                metadata={"previous_name": previous_name, "new_name": workspace.name},
                idempotency_key=uuid.uuid4(),
            ))
        await session.commit()
        await set_workspace_context(session, workspace_id)
        await session.refresh(workspace)
        return workspace

    @staticmethod
    async def delete_workspace(
        session: AsyncSession,
        workspace_id: uuid.UUID,
    ) -> Workspace:
        """Safely soft-delete a workspace and transactionally deactivate all active memberships."""
        await set_workspace_context(session, workspace_id)
        stmt = select(Workspace).where(
            Workspace.id == workspace_id,
            Workspace.deleted_at.is_(None),
        )
        res = await session.execute(stmt)
        workspace = res.scalar_one_or_none()
        if workspace is None:
            raise NotFoundError(f"Workspace '{workspace_id}' not found")

        now = datetime.now(timezone.utc)
        timestamp_suffix = int(now.timestamp())
        unique_suffix = uuid.uuid4().hex[:8]
        archival_suffix = f"__deleted_{timestamp_suffix}_{unique_suffix}"

        # Retire slug to release original slug for reuse while maintaining <= 100 char limit
        max_base_len = 100 - len(archival_suffix)
        workspace.slug = f"{workspace.slug[:max_base_len]}{archival_suffix}"
        workspace.deleted_at = now
        workspace.updated_at = now
        session.add(workspace)

        # Transactionally deactivate all associated memberships
        members_stmt = select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.is_active.is_(True),
        )
        members_res = await session.execute(members_stmt)
        active_members = members_res.scalars().all()
        for member in active_members:
            member.is_active = False
            member.updated_at = now
            session.add(member)

        await session.commit()
        return workspace

    @staticmethod
    async def add_workspace_member(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        data: WorkspaceMemberAddRequest,
    ) -> WorkspaceMember:
        """Add a new member to the workspace with specified role."""
        # Check user exists
        user_stmt = select(User).where(User.id == data.user_id)
        u_res = await session.execute(user_stmt)
        if u_res.scalar_one_or_none() is None:
            raise NotFoundError("User to be added was not found")

        # Check existing membership
        existing_stmt = select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == data.user_id,
        )
        res = await session.execute(existing_stmt)
        if res.scalar_one_or_none() is not None:
            raise ConflictError("User is already a member of this workspace")

        member = WorkspaceMember(
            workspace_id=workspace_id,
            user_id=data.user_id,
            role=data.role,
        )
        session.add(member)
        await session.commit()
        await set_workspace_context(session, workspace_id)
        await session.refresh(member)
        return member

    @staticmethod
    async def list_workspace_members(
        session: AsyncSession,
        workspace_id: uuid.UUID,
    ) -> List[WorkspaceMember]:
        """List all members of a workspace."""
        stmt = (
            select(WorkspaceMember)
            .where(WorkspaceMember.workspace_id == workspace_id)
            .order_by(WorkspaceMember.created_at.asc())
        )
        res = await session.execute(stmt)
        return list(res.scalars().all())
