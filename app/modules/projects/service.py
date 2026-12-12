"""Projects Domain Service."""

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, NotFoundError
from app.db.models.documents import Document, DocumentProjectAssociation
from app.db.models.projects import Project
from app.db.models.research import ResearchJob
from app.db.session import set_workspace_context
from app.modules.projects.schemas import ProjectCreate, ProjectUpdate
from app.modules.activity import (
    ActivityActorType, ActivityCategory, ActivityEventInput, ActivityEventType,
    ActivityResourceType, append_activity_event,
)

logger = logging.getLogger("storm_ai.projects")

_ACTIVE_JOB_STATUSES = ("queued", "dispatching", "running", "cancel_requested")
_ACTIVE_DOC_STATUSES = ("pending", "processing")


class ProjectService:
    """Service handling multi-tenant projects within a workspace."""

    @staticmethod
    def _is_postgres(session: AsyncSession) -> bool:
        return session.bind is not None and session.bind.dialect.name == "postgresql"

    @staticmethod
    async def create_project(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        data: ProjectCreate,
        *,
        actor_user_id: uuid.UUID,
    ) -> Project:
        """Create a new project scoped to the workspace."""
        project = Project(
            workspace_id=workspace_id,
            name=data.name,
            description=data.description,
        )
        session.add(project)
        await session.flush()
        occurred_at = project.created_at or datetime.now(timezone.utc)
        await append_activity_event(session, ActivityEventInput(
            workspace_id=workspace_id,
            category=ActivityCategory.PROJECTS,
            event_type=ActivityEventType.PROJECT_CREATED,
            occurred_at=occurred_at,
            actor_type=ActivityActorType.USER,
            actor_user_id=actor_user_id,
            resource_type=ActivityResourceType.PROJECT,
            resource_id=project.id,
            resource_label=project.name,
            idempotency_key=uuid.uuid4(),
        ))
        await session.commit()
        await set_workspace_context(session, workspace_id)
        await session.refresh(project)
        return project

    @staticmethod
    async def list_projects(
        session: AsyncSession,
        workspace_id: uuid.UUID,
    ) -> List[Project]:
        """List all non-deleted projects in the workspace."""
        stmt = (
            select(Project)
            .where(
                Project.workspace_id == workspace_id,
                Project.deleted_at.is_(None),
            )
            .order_by(Project.created_at.desc())
        )
        res = await session.execute(stmt)
        return list(res.scalars().all())

    @staticmethod
    async def get_project(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        project_id: uuid.UUID,
    ) -> Project:
        """Get an active project by ID ensuring it belongs to the workspace."""
        stmt = select(Project).where(
            Project.id == project_id,
            Project.workspace_id == workspace_id,
            Project.deleted_at.is_(None),
        )
        res = await session.execute(stmt)
        project = res.scalar_one_or_none()
        if project is None:
            raise NotFoundError(f"Project '{project_id}' not found in workspace")
        return project

    @staticmethod
    async def update_project(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        project_id: uuid.UUID,
        data: ProjectUpdate,
        *,
        actor_user_id: uuid.UUID,
    ) -> Project:
        """Partially update an active project scoped to the workspace."""
        stmt = select(Project).where(
            Project.id == project_id,
            Project.workspace_id == workspace_id,
            Project.deleted_at.is_(None),
        )
        if ProjectService._is_postgres(session):
            stmt = stmt.with_for_update()

        project = (await session.execute(stmt)).scalar_one_or_none()
        if project is None:
            raise NotFoundError(f"Project '{project_id}' not found in workspace")

        previous_name = project.name
        previous_description = project.description
        now = datetime.now(timezone.utc)
        update_values: Dict[str, Any] = {"updated_at": now}
        if "name" in data.model_fields_set and data.name is not None:
            update_values["name"] = data.name
        if "description" in data.model_fields_set:
            update_values["description"] = data.description

        upd_res = await session.execute(
            update(Project)
            .where(
                Project.id == project_id,
                Project.workspace_id == workspace_id,
                Project.deleted_at.is_(None),
            )
            .values(**update_values)
        )
        if upd_res.rowcount == 0:
            await session.rollback()
            raise NotFoundError(f"Project '{project_id}' not found in workspace")

        changed_name = "name" in update_values and update_values["name"] != previous_name
        changed_description = (
            "description" in update_values
            and update_values["description"] != previous_description
        )
        if changed_name:
            await append_activity_event(session, ActivityEventInput(
                workspace_id=workspace_id,
                category=ActivityCategory.PROJECTS,
                event_type=ActivityEventType.PROJECT_RENAMED,
                occurred_at=now,
                actor_type=ActivityActorType.USER,
                actor_user_id=actor_user_id,
                resource_type=ActivityResourceType.PROJECT,
                resource_id=project_id,
                resource_label=update_values["name"],
                metadata={"previous_name": previous_name, "new_name": update_values["name"]},
                idempotency_key=uuid.uuid4(),
            ))
        if changed_description:
            await append_activity_event(session, ActivityEventInput(
                workspace_id=workspace_id,
                category=ActivityCategory.PROJECTS,
                event_type=ActivityEventType.PROJECT_DESCRIPTION_UPDATED,
                occurred_at=now,
                actor_type=ActivityActorType.USER,
                actor_user_id=actor_user_id,
                resource_type=ActivityResourceType.PROJECT,
                resource_id=project_id,
                resource_label=update_values.get("name", previous_name),
                idempotency_key=uuid.uuid4(),
            ))

        await session.commit()
        await set_workspace_context(session, workspace_id)
        updated = (
            await session.execute(
                select(Project).where(
                    Project.id == project_id,
                    Project.workspace_id == workspace_id,
                    Project.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if updated is None:
            raise NotFoundError(f"Project '{project_id}' not found in workspace")
        return updated

    @staticmethod
    async def _ensure_no_active_operations(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        project_id: uuid.UUID,
    ) -> None:
        active_job = (
            await session.execute(
                select(ResearchJob.id)
                .where(
                    ResearchJob.workspace_id == workspace_id,
                    ResearchJob.project_id == project_id,
                    ResearchJob.status.in_(_ACTIVE_JOB_STATUSES),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if active_job is not None:
            raise ConflictError(
                "Cannot delete project while active research jobs exist"
            )

        active_doc = (
            await session.execute(
                select(Document.id)
                .join(
                    DocumentProjectAssociation,
                    (DocumentProjectAssociation.workspace_id == Document.workspace_id)
                    & (DocumentProjectAssociation.document_id == Document.id),
                ).where(
                    Document.workspace_id == workspace_id,
                    DocumentProjectAssociation.project_id == project_id,
                    DocumentProjectAssociation.deleted_at.is_(None),
                    Document.deleted_at.is_(None),
                    Document.parsing_status.in_(_ACTIVE_DOC_STATUSES),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if active_doc is not None:
            raise ConflictError(
                "Cannot delete project while documents are pending or actively processing"
            )

    @staticmethod
    async def delete_project(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        project_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID,
    ) -> Project:
        """Soft-delete a project while preserving historical research records and cleaning active documents."""
        stmt = select(Project).where(
            Project.id == project_id,
            Project.workspace_id == workspace_id,
            Project.deleted_at.is_(None),
        )
        if ProjectService._is_postgres(session):
            stmt = stmt.with_for_update()

        project = (await session.execute(stmt)).scalar_one_or_none()
        if project is None:
            raise NotFoundError(f"Project '{project_id}' not found in workspace")

        # Fast-fail before acquiring project soft-delete write lock
        await ProjectService._ensure_no_active_operations(session, workspace_id, project_id)

        now = datetime.now(timezone.utc)
        soft_del_res = await session.execute(
            update(Project)
            .where(
                Project.id == project_id,
                Project.workspace_id == workspace_id,
                Project.deleted_at.is_(None),
            )
            .values(deleted_at=now, updated_at=now)
        )
        if soft_del_res.rowcount == 0:
            await session.rollback()
            raise NotFoundError(f"Project '{project_id}' not found in workspace")

        await append_activity_event(session, ActivityEventInput(
            workspace_id=workspace_id,
            category=ActivityCategory.PROJECTS,
            event_type=ActivityEventType.PROJECT_SOFT_DELETED,
            occurred_at=now,
            actor_type=ActivityActorType.USER,
            actor_user_id=actor_user_id,
            resource_type=ActivityResourceType.PROJECT,
            resource_id=project_id,
            resource_label=project.name,
            idempotency_key=uuid.uuid4(),
        ))

        # Post-lock check serializes against concurrent job/document creation on SQLite and PostgreSQL
        try:
            await ProjectService._ensure_no_active_operations(session, workspace_id, project_id)
        except ConflictError:
            await session.rollback()
            raise

        # Project deletion removes availability links, never workspace-owned source data.
        await session.execute(
            delete(DocumentProjectAssociation).where(
                DocumentProjectAssociation.workspace_id == workspace_id,
                DocumentProjectAssociation.project_id == project_id,
            )
        )

        await session.commit()
        await set_workspace_context(session, workspace_id)
        await session.refresh(project)

        logger.info("Soft-deleted project %s (workspace=%s); preserved workspace documents", project_id, workspace_id)
        return project
