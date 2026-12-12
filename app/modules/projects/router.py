"""Projects API Router."""

import uuid
from typing import List, Tuple
from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import (
    get_db_session,
    require_researcher_or_admin,
    require_workspace_admin,
    require_workspace_member,
)
from app.db.models.workspaces import Workspace, WorkspaceMember
from app.modules.projects.schemas import (
    ProjectCreate,
    ProjectDeleteResponse,
    ProjectResponse,
    ProjectUpdate,
)
from app.modules.projects.service import ProjectService
from app.modules.documents.schemas import (
    AttachDocumentsRequest,
    AttachDocumentsResponse,
    DocumentAssociationResponse,
    DocumentListResponse,
    DocumentResponse,
)
from app.modules.documents.service import DocumentService

router = APIRouter(prefix="/workspaces/{workspace_id}/projects", tags=["Projects"])


@router.get(
    "/{project_id}/documents",
    response_model=DocumentListResponse,
    status_code=status.HTTP_200_OK,
    summary="List documents available to a project",
)
async def list_project_documents(
    workspace_id: uuid.UUID,
    project_id: uuid.UUID,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_workspace_member),
    session: AsyncSession = Depends(get_db_session),
) -> DocumentListResponse:
    docs, total = await DocumentService.list_documents(
        session, workspace_id, project_id=project_id, skip=skip, limit=limit
    )
    metadata = await DocumentService.association_metadata(
        session, workspace_id, [doc.id for doc in docs], project_id
    )
    items = [DocumentResponse.model_validate(doc) for doc in docs]
    for item in items:
        for key, value in metadata.get(item.id, {}).items():
            setattr(item, key, value)
    return DocumentListResponse(items=items, total=total, skip=skip, limit=limit)


@router.post(
    "/{project_id}/documents/attach",
    response_model=AttachDocumentsResponse,
    status_code=status.HTTP_200_OK,
    summary="Attach existing workspace documents to a project",
)
async def attach_project_documents(
    workspace_id: uuid.UUID,
    project_id: uuid.UUID,
    data: AttachDocumentsRequest,
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_researcher_or_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AttachDocumentsResponse:
    attached, already_attached = await DocumentService.attach_documents(
        session, workspace_id, project_id, data.document_ids, actor_user_id=context[1].user_id
    )
    return AttachDocumentsResponse(
        attached_document_ids=attached,
        already_attached_document_ids=already_attached,
    )


@router.delete(
    "/{project_id}/documents/{document_id}",
    response_model=DocumentAssociationResponse,
    status_code=status.HTTP_200_OK,
    summary="Remove a document from a project without deleting it",
)
async def detach_project_document(
    workspace_id: uuid.UUID,
    project_id: uuid.UUID,
    document_id: uuid.UUID,
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_researcher_or_admin),
    session: AsyncSession = Depends(get_db_session),
) -> DocumentAssociationResponse:
    detached = await DocumentService.detach_document(
        session, workspace_id, project_id, document_id, actor_user_id=context[1].user_id
    )
    return DocumentAssociationResponse(
        message="Document removed from project" if detached else "Document was not associated with this project",
        document_id=document_id,
        project_id=project_id,
        detached=detached,
    )


@router.post(
    "",
    response_model=ProjectResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new project in workspace (researcher or admin required)",
)
async def create_project(
    workspace_id: uuid.UUID,
    data: ProjectCreate,
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_researcher_or_admin),
    session: AsyncSession = Depends(get_db_session),
) -> ProjectResponse:
    """Create a new project scoped to the workspace."""
    project = await ProjectService.create_project(
        session, workspace_id, data, actor_user_id=context[1].user_id
    )
    return ProjectResponse.model_validate(project)


@router.get(
    "",
    response_model=List[ProjectResponse],
    status_code=status.HTTP_200_OK,
    summary="List projects in workspace",
)
async def list_projects(
    workspace_id: uuid.UUID,
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_workspace_member),
    session: AsyncSession = Depends(get_db_session),
) -> List[ProjectResponse]:
    """Retrieve all projects belonging to the specified workspace."""
    projects = await ProjectService.list_projects(session, workspace_id)
    return [ProjectResponse.model_validate(p) for p in projects]


@router.get(
    "/{project_id}",
    response_model=ProjectResponse,
    status_code=status.HTTP_200_OK,
    summary="Get project details",
)
async def get_project(
    workspace_id: uuid.UUID,
    project_id: uuid.UUID,
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_workspace_member),
    session: AsyncSession = Depends(get_db_session),
) -> ProjectResponse:
    """Get project details scoped to the workspace."""
    project = await ProjectService.get_project(session, workspace_id, project_id)
    return ProjectResponse.model_validate(project)


@router.patch(
    "/{project_id}",
    response_model=ProjectResponse,
    status_code=status.HTTP_200_OK,
    summary="Update a project (researcher or admin required)",
)
async def update_project(
    workspace_id: uuid.UUID,
    project_id: uuid.UUID,
    data: ProjectUpdate,
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_researcher_or_admin),
    session: AsyncSession = Depends(get_db_session),
) -> ProjectResponse:
    """Partially update project name and/or description scoped to the workspace."""
    project = await ProjectService.update_project(
        session, workspace_id, project_id, data, actor_user_id=context[1].user_id
    )
    return ProjectResponse.model_validate(project)


@router.delete(
    "/{project_id}",
    response_model=ProjectDeleteResponse,
    status_code=status.HTTP_200_OK,
    summary="Soft-delete a project (workspace_admin required)",
)
async def delete_project(
    workspace_id: uuid.UUID,
    project_id: uuid.UUID,
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_workspace_admin),
    session: AsyncSession = Depends(get_db_session),
) -> ProjectDeleteResponse:
    """Soft-delete a project while preserving historical research jobs and provenance."""
    await ProjectService.delete_project(
        session, workspace_id, project_id, actor_user_id=context[1].user_id
    )
    return ProjectDeleteResponse(
        message="Project deleted successfully",
        id=project_id,
    )
