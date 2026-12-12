"""Focused PostgreSQL regression coverage for migration 0037.

Run only against an isolated PostgreSQL test database migrated through 0037.
This source is intentionally not executed as part of the remediation batch.
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.core.security import generate_account_authorization_context

APP_URL = os.getenv("STORM_DEF01_APP_DATABASE_URL") or os.getenv("STORM_SECURITY_APP_DATABASE_URL")
ADMIN_URL = os.getenv("STORM_DEF01_ADMIN_DATABASE_URL") or os.getenv("STORM_SECURITY_ADMIN_DATABASE_URL")
HMAC_SECRET = os.getenv(
    "STORM_DEF01_HMAC_SECRET",
    "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
)
KEY_ID = os.getenv("STORM_DEF01_KEY_ID", "v1")

pytestmark = pytest.mark.skipif(
    not (APP_URL and ADMIN_URL),
    reason="Isolated PostgreSQL account-context test environment not configured",
)


async def _set_context(conn, context: dict[str, str], *, token: str | None = None) -> None:
    await conn.execute(
        text("""
            SELECT pg_catalog.set_config('app.current_user_id', :uid, true),
                   pg_catalog.set_config('app.current_session_id', :sid, true),
                   pg_catalog.set_config('app.current_token_version', :tv, true),
                   pg_catalog.set_config('app.account_context_token', :tok, true),
                   pg_catalog.set_config('app.account_context_expiry', :exp, true),
                   pg_catalog.set_config('app.account_context_nonce', :nonce, true),
                   pg_catalog.set_config('app.account_context_key_id', :kid, true)
        """),
        {
            "uid": context["user_id"],
            "sid": context["session_id"],
            "tv": context["token_version"],
            "tok": token if token is not None else context["token"],
            "exp": context["expiry"],
            "nonce": context["nonce"],
            "kid": context["key_id"],
        },
    )


@pytest.mark.asyncio
async def test_0037_verifier_accepts_valid_context_with_rotated_history_and_rejects_bad_signature():
    """Exercise the fixed aggregate using the real signer and storm_app role."""
    from app.db.models.identity import User

    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    user_id, family_id = uuid.uuid4(), uuid.uuid4()
    now = datetime.now(timezone.utc)
    try:
        async with admin_engine.begin() as conn:
            await conn.execute(User.__table__.insert().values(
                id=user_id,
                email=f"verifier-{user_id.hex}@example.test",
                hashed_password="unused",
                is_active=True,
                is_verified=True,
                token_version=1,
            ))
            await conn.execute(text("""
                INSERT INTO public.refresh_token_records
                    (id, user_id, family_id, token_hash, is_revoked,
                     expires_at, rotated_at, created_at, updated_at)
                VALUES
                    (:old_id, :uid, :family, :old_hash, false,
                     :old_expiry, :rotated, :now, :now),
                    (:head_id, :uid, :family, :head_hash, false,
                     :head_expiry, NULL, :now, :now)
            """), {
                "old_id": uuid.uuid4(), "head_id": uuid.uuid4(), "uid": user_id,
                "family": family_id, "old_hash": uuid.uuid4().hex * 2,
                "head_hash": uuid.uuid4().hex * 2,
                "old_expiry": now + timedelta(days=1), "head_expiry": now + timedelta(days=1),
                "rotated": now - timedelta(minutes=1), "now": now,
            })

        context = generate_account_authorization_context(
            user_id=user_id,
            session_id=family_id,
            token_version=1,
            secret_hex=HMAC_SECRET,
            key_id=KEY_ID,
        )
        async with app_engine.begin() as conn:
            assert await conn.scalar(text("SELECT session_user")) == "storm_app"
            await _set_context(conn, context)
            assert await conn.scalar(text("SELECT public.current_authorized_user_id()")) == user_id

            await _set_context(conn, context, token="0" * 64)
            assert await conn.scalar(text("SELECT public.current_authorized_user_id()")) is None
    finally:
        async with admin_engine.begin() as conn:
            await conn.execute(text(
                "DELETE FROM public.users WHERE id = :uid"
            ), {"uid": user_id})
        await app_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_0037_preserves_verifier_security_attributes_and_narrow_execute_grants():
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    try:
        async with admin_engine.connect() as conn:
            attrs = (await conn.execute(text("""
                SELECT p.prosecdef, p.provolatile, pg_catalog.pg_get_userbyid(p.proowner) AS owner,
                       p.proconfig, has_function_privilege('storm_app', p.oid, 'EXECUTE') AS app_exec,
                       has_function_privilege('storm_worker', p.oid, 'EXECUTE') AS worker_exec,
                       has_function_privilege('storm_dispatcher', p.oid, 'EXECUTE') AS dispatcher_exec,
                       NOT EXISTS (
                           SELECT 1
                             FROM pg_catalog.aclexplode(
                                 COALESCE(p.proacl, pg_catalog.acldefault('f', p.proowner))
                             ) acl
                            WHERE acl.grantee = 0 AND acl.privilege_type = 'EXECUTE'
                       ) AS public_exec_revoked,
                       p.prosrc
                  FROM pg_catalog.pg_proc p
                  JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
                 WHERE n.nspname = 'private_security'
                   AND p.proname = 'verified_account_context'
                   AND p.pronargs = 0
            """)).one())
            assert attrs.prosecdef is True
            assert attrs.provolatile == "s"
            assert attrs.owner == "storm_schema_owner"
            assert "search_path=pg_catalog, public, private_security, pg_temp" in attrs.proconfig
            assert attrs.app_exec is False
            assert attrs.worker_exec is False
            assert attrs.dispatcher_exec is False
            assert attrs.public_exec_revoked is True
            assert attrs.prosrc.count("COALESCE(") == 3
            assert "pg_catalog.coalesce" not in attrs.prosrc.lower()
    finally:
        await admin_engine.dispose()
