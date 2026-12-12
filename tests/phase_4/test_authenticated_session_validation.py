"""Behavioral tests for fail-closed authoritative session validation."""

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from app.api import dependencies
from app.api.dependencies import AuthenticatedSessionContext
from app.core.security import create_access_token


class _Result:
    def __init__(self, user=None, family=(1, 0, 1, 1)):
        self.user = user
        self.family = family

    def scalar_one_or_none(self):
        return self.user

    def one(self):
        return self.family


class _Session:
    def __init__(self, user, family, fail_at=None):
        self.user = user
        self.family = family
        self.fail_at = fail_at
        self.calls = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def execute(self, _statement):
        self.calls += 1
        if self.fail_at == self.calls:
            raise OSError("database unavailable")
        return _Result(self.user, self.family)


def _context(expiry=None):
    return AuthenticatedSessionContext(
        user_id=uuid.uuid4(), session_id=uuid.uuid4(), token_version=3,
        access_expires_at=expiry or datetime.now(timezone.utc) + timedelta(minutes=5),
    )


@pytest.mark.asyncio
async def test_authoritative_session_validity_requires_account_and_one_live_family_head(monkeypatch):
    for family in ((1, 0, 1, 1), (1, 1, 1, 0), (1, 0, 1, 0), (2, 0, 2, 0)):
        session = _Session(user=object(), family=family)
        monkeypatch.setattr(dependencies, "get_session_factory", lambda: lambda: session)
        result = await dependencies.validate_authenticated_session(_context())
        assert result is (family == (1, 0, 1, 1))


@pytest.mark.asyncio
async def test_account_failure_access_expiry_and_database_errors_fail_closed(monkeypatch):
    no_user = _Session(user=None, family=(1, 0, 1, 1))
    monkeypatch.setattr(dependencies, "get_session_factory", lambda: lambda: no_user)
    assert await dependencies.validate_authenticated_session(_context()) is False

    expired = _Session(user=object(), family=(1, 0, 1, 1))
    monkeypatch.setattr(dependencies, "get_session_factory", lambda: lambda: expired)
    assert await dependencies.validate_authenticated_session(
        _context(datetime.now(timezone.utc) - timedelta(seconds=1))
    ) is False
    assert expired.calls == 0

    for fail_at in (1, 2):
        failing = _Session(user=object(), family=(1, 0, 1, 1), fail_at=fail_at)
        monkeypatch.setattr(dependencies, "get_session_factory", lambda: lambda: failing)
        assert await dependencies.validate_authenticated_session(_context()) is False


@pytest.mark.asyncio
async def test_authenticated_request_database_failures_never_authorize():
    class _FailingRequestSession:
        def __init__(self, fail_at):
            self.fail_at = fail_at
            self.calls = 0

        async def execute(self, _statement):
            self.calls += 1
            if self.calls == self.fail_at:
                raise OSError("database unavailable")
            return _Result(user=SimpleNamespace(id=user_id, is_active=True, token_version=1))

    user_id, family_id = uuid.uuid4(), uuid.uuid4()
    token = create_access_token(str(user_id), session_id=str(family_id), token_version=1)
    request = Request({"type": "http", "asgi": {"version": "3.0"}, "headers": []})
    for fail_at in (1, 2):
        session = _FailingRequestSession(fail_at)
        with pytest.raises(OSError):
            await dependencies.get_current_user(request, token, session)
