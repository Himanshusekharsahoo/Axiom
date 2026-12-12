"""Pytest configuration and shared fixtures for Phase 4 test suite."""

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import AsyncGenerator, Dict, Tuple
import fakeredis
import fakeredis.aioredis
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

os.environ["ENVIRONMENT"] = "testing"
os.environ["JWT_SECRET_KEY"] = "test_jwt_secret_key_minimum_32_characters_long!"
os.environ["TOKEN_PAIR_ENCRYPTION_KEY"] = "test_symmetric_encryption_key_32_bytes!"
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"
os.environ["CELERY_BROKER_URL"] = "memory://"
os.environ["RESEARCH_WORKING_DIR"] = "./runtime/test_jobs"

from app.core.config import settings
from app.core.security import create_access_token, generate_random_token, hash_password, hash_token
from app.db.base import Base
import app.db.models as models
from app.db.session import get_db_session
from app.main import app

# In-memory test SQLite async engine
test_engine = create_async_engine(
    "sqlite+aiosqlite:///:memory:",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = async_sessionmaker(
    bind=test_engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


@pytest.fixture(scope="session")
def event_loop():
    loop = asyncio.get_event_loop_policy().new_event_loop()
    yield loop
    loop.close()


@pytest_asyncio.fixture(scope="function")
async def db_session() -> AsyncGenerator[AsyncSession, None]:
    """Provide an isolated, clean in-memory database session per test function."""
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)

    async with TestingSessionLocal() as session:
        yield session
        await session.rollback()

    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


@pytest_asyncio.fixture(scope="function")
async def client(db_session: AsyncSession) -> AsyncGenerator[AsyncClient, None]:
    """Provide an HTTPX AsyncClient with database session overridden."""
    async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
        yield db_session

    app.dependency_overrides[get_db_session] = override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


@pytest.fixture
def fake_redis_server():
    """Shared FakeServer so sync and async FakeRedis clients share state."""
    return fakeredis.FakeServer()


@pytest.fixture
def fake_redis_sync(fake_redis_server):
    """Provide an in-memory synchronous Redis instance supporting Redis Streams."""
    return fakeredis.FakeRedis(server=fake_redis_server, decode_responses=True)


@pytest.fixture
def fake_redis_async(fake_redis_server):
    """Provide an in-memory asynchronous Redis instance supporting Redis Streams."""
    return fakeredis.aioredis.FakeRedis(server=fake_redis_server, decode_responses=True)


@pytest.fixture(autouse=True)
def patch_redis_clients(fake_redis_sync, fake_redis_async, monkeypatch):
    """Automatically patch Redis client getters to use in-memory FakeRedis during tests."""
    monkeypatch.setattr("app.services.event_stream.get_sync_redis_client", lambda: fake_redis_sync)
    monkeypatch.setattr("app.services.event_stream.get_async_redis_client", lambda: fake_redis_async)
    monkeypatch.setattr("app.worker.tasks.get_sync_redis_client", lambda: fake_redis_sync)
    monkeypatch.setattr("app.worker.tasks.get_async_redis_client", lambda: fake_redis_async)
    monkeypatch.setattr("app.services.recovery.get_async_redis_client", lambda: fake_redis_async)
    monkeypatch.setattr(
        "app.modules.research.router.get_async_redis_client",
        lambda **_kwargs: fake_redis_async,
    )


@pytest.fixture(autouse=True)
def patch_db_session_factory(monkeypatch):
    """Ensure background tasks and services use the shared in-memory test database."""
    monkeypatch.setattr("app.db.session.get_session_factory", lambda: TestingSessionLocal)
    monkeypatch.setattr("app.worker.tasks.get_session_factory", lambda: TestingSessionLocal)
    monkeypatch.setattr("app.worker.tasks.get_worker_session_factory", lambda: TestingSessionLocal)


@pytest_asyncio.fixture
async def create_user_helper(db_session: AsyncSession):
    """Factory fixture for test users."""
    async def _create(
        email: str,
        password: str = "SecurePass123!",
        full_name: str = "Test User",
        is_active: bool = True,
    ) -> models.User:
        user = models.User(
            email=email.lower().strip(),
            hashed_password=hash_password(password),
            full_name=full_name,
            is_active=is_active,
            is_verified=True,
        )
        db_session.add(user)
        await db_session.commit()
        await db_session.refresh(user)
        return user
    return _create


@pytest_asyncio.fixture
async def auth_headers_helper(db_session: AsyncSession):
    """Factory fixture for JWT Authorization headers."""
    async def _headers(user: models.User, user_agent: str | None = None) -> Dict[str, str]:
        family_id = uuid.uuid4()
        raw_refresh = generate_random_token()
        db_session.add(models.RefreshTokenRecord(
            user_id=user.id, family_id=family_id, token_hash=hash_token(raw_refresh),
            expires_at=datetime.now(timezone.utc) + timedelta(days=7),
            user_agent=user_agent,
        ))
        await db_session.commit()
        token = create_access_token(
            subject=str(user.id), session_id=str(family_id), token_version=user.token_version
        )
        return {"Authorization": f"Bearer {token}"}
    return _headers


@pytest_asyncio.fixture
async def create_workspace_and_project_helper(db_session: AsyncSession):
    """Factory fixture creating a workspace, membership, and project."""
    async def _create(user: models.User, role: str = "workspace_admin") -> Tuple[models.Workspace, models.Project]:
        ws = models.Workspace(
            name=f"Workspace {uuid.uuid4().hex[:6]}",
            slug=f"ws-{uuid.uuid4().hex[:8]}",
        )
        db_session.add(ws)
        await db_session.flush()

        member = models.WorkspaceMember(
            workspace_id=ws.id,
            user_id=user.id,
            role=role,
            is_active=True,
        )
        db_session.add(member)

        project = models.Project(
            workspace_id=ws.id,
            name="Research Project Alpha",
            description="Testing background execution",
        )
        db_session.add(project)
        await db_session.commit()
        await db_session.refresh(ws)
        await db_session.refresh(project)
        return ws, project
    return _create
