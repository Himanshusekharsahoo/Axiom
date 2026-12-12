"""Tests for security regressions, JWT validation, and workspace authorization boundaries."""

from datetime import datetime, timedelta, timezone
import uuid
import jwt
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import decode_access_token
from app.db.models.identity import User
from app.db.models.research import ResearchJob
from app.db.models.workspaces import Workspace, WorkspaceMember


@pytest.mark.asyncio
async def test_inactive_workspace_member_access_denied(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Test that deactivated workspace members are forbidden from accessing workspace endpoints."""
    user = await create_user_helper(email="inactive_member@example.com")
    ws, proj = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    # Deactivate membership
    stmt = (
        WorkspaceMember.__table__.update()
        .where(
            WorkspaceMember.workspace_id == ws.id,
            WorkspaceMember.user_id == user.id,
        )
        .values(is_active=False)
    )
    await db_session.execute(stmt)
    await db_session.commit()

    # Attempt to list projects
    res = await client.get(
        f"/api/v1/workspaces/{ws.id}/projects",
        headers=headers,
    )
    assert res.status_code == 403
    assert "inactive or revoked" in res.json()["detail"].lower()


@pytest.mark.asyncio
async def test_cross_workspace_job_cancellation_forbidden(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Test that User B cannot cancel a job belonging to Workspace A."""
    user_a = await create_user_helper(email="tenant_a_cancel@example.com")
    user_b = await create_user_helper(email="tenant_b_cancel@example.com")

    ws_a, proj_a = await create_workspace_and_project_helper(user_a)
    ws_b, proj_b = await create_workspace_and_project_helper(user_b)

    headers_b = await auth_headers_helper(user_b)

    job_a = ResearchJob(
        workspace_id=ws_a.id,
        project_id=proj_a.id,
        created_by_user_id=user_a.id,
        idempotency_key="cross-cancel-test-1",
        topic="Job A Topic",
        engine_type="storm",
        status="queued",
    )
    db_session.add(job_a)
    await db_session.commit()

    # User B tries to cancel Job A in Workspace A
    res = await client.post(
        f"/api/v1/workspaces/{ws_a.id}/research/{job_a.id}/cancel",
        headers=headers_b,
    )
    assert res.status_code == 403
    assert "not a member" in res.json()["detail"].lower()


def test_jwt_validation_strict_checks():
    """Verify that JWT decoder enforces issuer, audience, expiration, and algorithm."""
    now = datetime.now(timezone.utc)

    # 1. Valid token
    valid_payload = {
        "sub": str(uuid.uuid4()),
        "sid": str(uuid.uuid4()),
        "tv": 1,
        "type": "access",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=15)).timestamp()),
        "nbf": int(now.timestamp()),
        "iss": "storm-ai-platform",
        "aud": "storm-ai-api",
    }
    valid_token = jwt.encode(valid_payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
    decoded = decode_access_token(valid_token)
    assert decoded["iss"] == "storm-ai-platform"
    assert decoded["aud"] == "storm-ai-api"

    # 2. Wrong issuer -> rejected
    bad_iss_payload = dict(valid_payload, iss="untrusted-issuer")
    bad_iss_token = jwt.encode(bad_iss_payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
    with pytest.raises(Exception):
        decode_access_token(bad_iss_token)

    # 3. Wrong audience -> rejected
    bad_aud_payload = dict(valid_payload, aud="wrong-audience")
    bad_aud_token = jwt.encode(bad_aud_payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
    with pytest.raises(Exception):
        decode_access_token(bad_aud_token)

    # 4. Expired token -> rejected
    expired_payload = dict(valid_payload, exp=int((now - timedelta(minutes=5)).timestamp()))
    expired_token = jwt.encode(expired_payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
    with pytest.raises(Exception):
        decode_access_token(expired_token)

    # Session-bound access tokens have no legacy sid/tv compatibility path.
    for omitted in ("sid", "tv"):
        legacy = dict(valid_payload)
        legacy.pop(omitted)
        with pytest.raises(Exception):
            decode_access_token(jwt.encode(legacy, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM))
    for invalid_version in (True, 0, "1", 1.0):
        malformed = dict(valid_payload, tv=invalid_version)
        with pytest.raises(Exception):
            decode_access_token(jwt.encode(malformed, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM))
    malformed_sid = dict(valid_payload, sid="not-a-uuid")
    with pytest.raises(Exception):
        decode_access_token(jwt.encode(malformed_sid, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM))
