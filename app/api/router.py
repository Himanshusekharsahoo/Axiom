"""Root API v1 Router aggregator."""

from fastapi import APIRouter

from app.modules.documents.router import router as documents_router
from app.modules.activity.router import router as activity_router
from app.modules.analytics.router import router as analytics_router
from app.modules.identity.router import router as identity_router
from app.modules.notifications.router import router as notifications_router
from app.modules.projects.router import router as projects_router
from app.modules.research.router import direct_jobs_router, router as research_router
from app.modules.workspaces.router import router as workspaces_router

api_v1_router = APIRouter(prefix="/api/v1")

# Mount sub-routers
api_v1_router.include_router(identity_router)
api_v1_router.include_router(workspaces_router)
api_v1_router.include_router(projects_router)
api_v1_router.include_router(research_router)
api_v1_router.include_router(direct_jobs_router)
api_v1_router.include_router(documents_router)
api_v1_router.include_router(activity_router)
api_v1_router.include_router(analytics_router)
api_v1_router.include_router(notifications_router)
