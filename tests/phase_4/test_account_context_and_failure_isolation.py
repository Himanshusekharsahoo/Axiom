"""Focused regression tests for J-11E.4.8 startup validation and failure isolation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import AuthenticatedSessionContext
from app.core import lifecycle
from app.core.exceptions import AuthenticationError
from app.core.security import create_access_token, generate_random_token, hash_password, hash_token
from app.db.models.identity import RefreshTokenRecord, User
from app.modules.notifications.service import (
    NotificationContextUnavailableError,
    NotificationService,
    _establish_verified_account_context,
)


class _ScalarResult:
    def __init__(self, row=None):
        self._row = row

    def first(self):
        return self._row


class _FakeStartupSession:
    """Minimal AsyncSession double for PostgreSQL startup validation checks."""

    def __init__(
        self,
        *,
        session_user: str = "storm_app",
        ws_verifier_exists: bool = True,
        ws_parity_ok: bool = True,
        notifications_deployed: bool = True,
        user_verifier_row: tuple[bool, bool] | None = (True, True),
        core_verifier_row: tuple[bool] | None = (True,),
    ) -> None:
        self.session_user = session_user
        self.ws_verifier_exists = ws_verifier_exists
        self.ws_parity_ok = ws_parity_ok
        self.notifications_deployed = notifications_deployed
        self.user_verifier_row = user_verifier_row
        self.core_verifier_row = core_verifier_row
        self.last_probe_ws: uuid.UUID | None = None
        self.rolled_back = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def scalar(self, stmt, params=None):
        sql = str(stmt)
        if "SELECT session_user" in sql:
            return self.session_user
        if "proname = 'current_authorized_workspace_id'" in sql:
            return self.ws_verifier_exists
        if "SELECT public.current_authorized_workspace_id()" in sql:
            return self.last_probe_ws if self.ws_parity_ok else uuid.uuid4()
        if "to_regclass('public.user_notifications')" in sql:
            return self.notifications_deployed
        raise AssertionError(f"Unexpected scalar SQL: {sql}")

    async def execute(self, stmt, params=None):
        sql = str(stmt)
        if "app.current_workspace_id" in sql and params:
            self.last_probe_ws = uuid.UUID(params["ws"])
            return _ScalarResult()
        if "proname = 'current_authorized_user_id'" in sql:
            return _ScalarResult(self.user_verifier_row)
        if "proname = 'verified_account_context'" in sql:
            return _ScalarResult(self.core_verifier_row)
        raise AssertionError(f"Unexpected execute SQL: {sql}")

    async def rollback(self) -> None:
        self.rolled_back = True


class _FakeRejectionSession:
    """Minimal AsyncSession double simulating PostgreSQL account-context rejection cases."""

    def __init__(
        self,
        *,
        session_user: str = "storm_app",
        user_verifier_row: tuple[bool, bool] | None = (True, True),
        core_verifier_row: tuple[bool] | None = (True,),
        ws_parity_ok: bool = True,
        user_ok: bool = True,
        family_row: tuple[int, int, int, int] = (1, 0, 1, 1),
        verifier_exc: Exception | None = None,
        set_config_exc: Exception | None = None,
    ) -> None:
        self.session_user = session_user
        self.user_verifier_row = user_verifier_row
        self.core_verifier_row = core_verifier_row
        self.ws_parity_ok = ws_parity_ok
        self.user_ok = user_ok
        self.family_row = family_row
        self.verifier_exc = verifier_exc
        self.set_config_exc = set_config_exc
        self.last_probe_ws: uuid.UUID | None = None
        self.sql_log: list[str] = []
        self.rolled_back = False

    async def scalar(self, stmt, params=None):
        sql = str(stmt)
        self.sql_log.append(sql)
        if "SELECT public.current_authorized_user_id()" in sql:
            if self.verifier_exc is not None:
                raise self.verifier_exc
            return None
        if "SELECT session_user" in sql:
            return self.session_user
        if "SELECT public.current_authorized_workspace_id()" in sql:
            return self.last_probe_ws if self.ws_parity_ok else uuid.uuid4()
        if "FROM users" in sql or "users.id" in sql:
            return uuid.uuid4() if self.user_ok else None
        raise AssertionError(f"Unexpected scalar SQL: {sql}")

    async def execute(self, stmt, params=None):
        sql = str(stmt)
        self.sql_log.append(sql)
        if "app.current_user_id" in sql:
            if self.set_config_exc is not None:
                raise self.set_config_exc
            return _ScalarResult()
        if "app.current_workspace_id" in sql and params:
            self.last_probe_ws = uuid.UUID(params["ws"])
            return _ScalarResult()
        if "proname = 'current_authorized_user_id'" in sql:
            return _ScalarResult(self.user_verifier_row)
        if "proname = 'verified_account_context'" in sql:
            return _ScalarResult(self.core_verifier_row)
        if "refresh_token_records" in sql:
            return SimpleNamespace(one=lambda: self.family_row)
        raise AssertionError(f"Unexpected execute SQL: {sql}")

    async def rollback(self) -> None:
        self.rolled_back = True


@pytest.mark.asyncio
async def test_startup_validation_passes_for_storm_app_and_verifiers(monkeypatch):
    fake_session = _FakeStartupSession(session_user="storm_app")
    monkeypatch.setattr(lifecycle, "get_session_factory", lambda: (lambda: fake_session))
    monkeypatch.setattr(lifecycle.settings, "WORKER_REQUIRE_JOB_CAPABILITY", False)
    monkeypatch.setattr(
        lifecycle.settings,
        "DATABASE_RLS_HMAC_SECRET",
        "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789",
    )
    monkeypatch.setattr(lifecycle.settings, "DATABASE_RLS_KEY_ID", "v1")

    await lifecycle._validate_postgres_startup_security()
    assert fake_session.rolled_back is True


@pytest.mark.asyncio
async def test_startup_validation_rejects_incorrect_database_identity(monkeypatch):
    fake_session = _FakeStartupSession(session_user="postgres")
    monkeypatch.setattr(lifecycle, "get_session_factory", lambda: (lambda: fake_session))
    monkeypatch.setattr(lifecycle.settings, "WORKER_REQUIRE_JOB_CAPABILITY", False)
    monkeypatch.setattr(
        lifecycle.settings,
        "DATABASE_RLS_HMAC_SECRET",
        "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789",
    )

    with pytest.raises(lifecycle.StartupValidationError, match="storm_app"):
        await lifecycle._validate_postgres_startup_security()


@pytest.mark.asyncio
async def test_startup_validation_rejects_signing_config_and_missing_verifiers(monkeypatch):
    monkeypatch.setattr(lifecycle.settings, "WORKER_REQUIRE_JOB_CAPABILITY", False)
    monkeypatch.setattr(lifecycle.settings, "DATABASE_RLS_HMAC_SECRET", "short-invalid")

    with pytest.raises(lifecycle.StartupValidationError, match="account-context signing configuration"):
        await lifecycle._validate_postgres_startup_security()

    monkeypatch.setattr(
        lifecycle.settings,
        "DATABASE_RLS_HMAC_SECRET",
        "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789",
    )
    missing_exec_session = _FakeStartupSession(user_verifier_row=(True, False))
    monkeypatch.setattr(lifecycle, "get_session_factory", lambda: (lambda: missing_exec_session))

    with pytest.raises(lifecycle.StartupValidationError, match="current_authorized_user_id"):
        await lifecycle._validate_postgres_startup_security()


@pytest.mark.asyncio
async def test_detectable_account_context_infra_failures_return_503(monkeypatch):
    auth_session = AuthenticatedSessionContext(
        user_id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        token_version=1,
        access_expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
    )

    # 1. Missing/invalid signing secret before PG call -> 503 NOTIFICATION_CONTEXT_UNAVAILABLE
    monkeypatch.setattr("app.db.session.settings.DATABASE_RLS_HMAC_SECRET", None)
    with pytest.raises(NotificationContextUnavailableError) as exc_info:
        await _establish_verified_account_context(_FakeRejectionSession(), auth_session, "postgresql")
    assert exc_info.value.status_code == 503
    assert exc_info.value.error_code == "NOTIFICATION_CONTEXT_UNAVAILABLE"

    # 2. Wrong database identity (session_user != storm_app) -> 503 NOTIFICATION_CONTEXT_UNAVAILABLE
    monkeypatch.setattr(
        "app.db.session.settings.DATABASE_RLS_HMAC_SECRET",
        "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789",
    )
    wrong_role = _FakeRejectionSession(session_user="postgres")
    with pytest.raises(NotificationContextUnavailableError) as exc_role:
        await _establish_verified_account_context(wrong_role, auth_session, "postgresql")
    assert exc_role.value.status_code == 503
    assert exc_role.value.error_code == "NOTIFICATION_CONTEXT_UNAVAILABLE"

    # 3. Verifier missing / DB unavailable error -> 503 NOTIFICATION_CONTEXT_UNAVAILABLE
    db_err = OperationalError("SELECT public.current_authorized_user_id()", {}, RuntimeError("db down"))
    unavailable_session = _FakeRejectionSession(verifier_exc=db_err)
    with pytest.raises(NotificationContextUnavailableError) as exc_db:
        await _establish_verified_account_context(unavailable_session, auth_session, "postgresql")
    assert exc_db.value.error_code == "NOTIFICATION_CONTEXT_UNAVAILABLE"

    # 4. Infrastructure SQLAlchemyError during set_config() -> 503 with zero subsequent SQL + caller rollback
    set_config_err = OperationalError("SELECT pg_catalog.set_config(...)", {}, RuntimeError("connection lost"))
    set_config_session = _FakeRejectionSession(set_config_exc=set_config_err)
    set_config_session.bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
    with pytest.raises(NotificationContextUnavailableError) as exc_set:
        await NotificationService.get_notification_state(set_config_session, auth_session)
    assert exc_set.value.status_code == 503
    assert exc_set.value.error_code == "NOTIFICATION_CONTEXT_UNAVAILABLE"
    assert len(set_config_session.sql_log) == 1
    assert set_config_session.rolled_back is True

    # 5. Non-infrastructure SQLAlchemyError during set_config() is not broadened into 503
    non_infra_session = _FakeRejectionSession(set_config_exc=SQLAlchemyError("generic orm error"))
    with pytest.raises(SQLAlchemyError):
        await _establish_verified_account_context(non_infra_session, auth_session, "postgresql")
    assert len(non_infra_session.sql_log) == 1


@pytest.mark.asyncio
async def test_ambiguous_null_verifier_rejection_stays_fail_closed_401(monkeypatch):
    monkeypatch.setattr(
        "app.db.session.settings.DATABASE_RLS_HMAC_SECRET",
        "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789",
    )
    auth_session = AuthenticatedSessionContext(
        user_id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        token_version=1,
        access_expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
    )
    ambiguous_session = _FakeRejectionSession(
        session_user="storm_app",
        user_verifier_row=(True, True),
        core_verifier_row=(True,),
        ws_parity_ok=True,
        user_ok=True,
        family_row=(1, 0, 1, 1),
    )

    with pytest.raises(AuthenticationError) as exc_info:
        await _establish_verified_account_context(ambiguous_session, auth_session, "postgresql")
    assert exc_info.value.status_code == 401
    assert exc_info.value.error_code == "AUTHENTICATION_FAILED"


@pytest.mark.asyncio
async def test_notification_requests_succeed_and_genuine_auth_failures_stay_401(
    client: AsyncClient,
    db_session: AsyncSession,
):
    user = User(
        email=f"notif-iso-{uuid.uuid4().hex[:8]}@example.com",
        hashed_password=hash_password("ValidPass#123"),
        is_active=True,
        is_verified=True,
        token_version=1,
    )
    db_session.add(user)
    await db_session.flush()

    family_id = uuid.uuid4()
    db_session.add(
        RefreshTokenRecord(
            user_id=user.id,
            family_id=family_id,
            token_hash=hash_token(generate_random_token()),
            is_revoked=False,
            expires_at=datetime.now(timezone.utc) + timedelta(days=7),
        )
    )
    await db_session.commit()

    token = create_access_token(str(user.id), session_id=str(family_id), token_version=1)
    headers = {"Authorization": f"Bearer {token}"}

    ok_res = await client.get("/api/v1/notifications/state", headers=headers)
    assert ok_res.status_code == 200

    # Genuine token_version mismatch / revocation continues returning 401.
    user.token_version = 2
    await db_session.commit()
    revoked_res = await client.get("/api/v1/notifications/state", headers=headers)
    assert revoked_res.status_code == 401
