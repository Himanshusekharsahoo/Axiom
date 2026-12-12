"""PostgreSQL behavioral and concurrency regression tests for J-11C.3 notification APIs.

Target isolated PostgreSQL test databases upgraded through `0034`/`0035`/`0036`.
Skipped automatically unless STORM_* PostgreSQL test URLs are configured.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.core.security import generate_account_authorization_context

APP_URL = os.getenv("STORM_DEF01_APP_DATABASE_URL") or os.getenv("STORM_SECURITY_APP_DATABASE_URL")
ADMIN_URL = os.getenv("STORM_DEF01_ADMIN_DATABASE_URL") or os.getenv("STORM_SECURITY_ADMIN_DATABASE_URL")
HMAC_SECRET = os.getenv("STORM_DEF01_HMAC_SECRET", "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef")
KEY_ID = os.getenv("STORM_DEF01_KEY_ID", "v1")

pytestmark = pytest.mark.skipif(
    not (APP_URL and ADMIN_URL),
    reason="PostgreSQL J-11C.3 notification API test environment not configured",
)


async def _bind_account_ctx(conn, user_id: uuid.UUID, session_id: uuid.UUID, tv: int = 1) -> None:
    ctx = generate_account_authorization_context(
        user_id=user_id,
        session_id=session_id,
        token_version=tv,
        secret_hex=HMAC_SECRET,
        key_id=KEY_ID,
    )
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
            "uid": ctx["user_id"],
            "sid": ctx["session_id"],
            "tv": ctx["token_version"],
            "tok": ctx["token"],
            "exp": ctx["expiry"],
            "nonce": ctx["nonce"],
            "kid": ctx["key_id"],
        },
    )


async def _seed_two_users_with_notifications(admin_engine):
    u1, u2 = uuid.uuid4(), uuid.uuid4()
    s1, s2 = uuid.uuid4(), uuid.uuid4()
    ws1, ws2, ws_other = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    ae1, ae2, ae3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    n1, n2, n3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    now = datetime.now(timezone.utc)

    async with admin_engine.begin() as conn:
        db_name, is_super = (
            await conn.execute(text("SELECT current_database(), rolsuper FROM pg_roles WHERE rolname = current_user"))
        ).one()
        assert db_name == "storm_ai_test" and is_super

        for uid, sid, suffix in ((u1, s1, "a"), (u2, s2, "b")):
            await conn.execute(
                text(
                    "INSERT INTO public.users (id, email, hashed_password, is_active, is_verified, token_version) "
                    "VALUES (:uid, :email, 'unused', true, true, 1)"
                ),
                {"uid": uid, "email": f"notif-api-{suffix}-{uid.hex}@example.test"},
            )
            await conn.execute(
                text(
                    "INSERT INTO public.refresh_token_records (id, user_id, family_id, token_hash, expires_at, is_revoked) "
                    "VALUES (:rid, :uid, :fid, :th, :exp, false)"
                ),
                {"rid": uuid.uuid4(), "uid": uid, "fid": sid, "th": uuid.uuid4().hex * 2, "exp": now + timedelta(days=1)},
            )

        for wid, owner, name in ((ws1, u1, "WS One"), (ws2, u1, "WS Two"), (ws_other, u2, "WS Other")):
            await conn.execute(
                text("INSERT INTO public.workspaces (id, name, slug) VALUES (:wid, :name, :slug)"),
                {"wid": wid, "name": name, "slug": f"na-{wid.hex}"},
            )
            await conn.execute(
                text(
                    "INSERT INTO public.workspace_members (id, workspace_id, user_id, role, is_active) "
                    "VALUES (:mid, :wid, :uid, 'workspace_admin', true)"
                ),
                {"mid": uuid.uuid4(), "wid": wid, "uid": owner},
            )

        for aeid, wid, et, label in (
            (ae1, ws1, "research.completed", "First Job"),
            (ae2, ws2, "document.indexed", "Indexed Doc"),
            (ae3, ws_other, "research.failed", "Other User Job"),
        ):
            res_type = "document" if et.startswith("document.") else "research_job"
            cat = "documents" if et.startswith("document.") else "research"
            await conn.execute(
                text("""
                    INSERT INTO public.activity_events (
                        id, workspace_id, category, event_type, schema_version, occurred_at,
                        actor_type, resource_type, resource_id, resource_label, metadata, idempotency_key
                    ) VALUES (
                        :id, :wid, :cat, :et, 1, :ts, 'worker', :rtype, :rid, :lbl, '{}'::jsonb, :ikey
                    )
                """),
                {"id": aeid, "wid": wid, "cat": cat, "et": et, "ts": now, "rtype": res_type, "rid": uuid.uuid4(), "lbl": label, "ikey": uuid.uuid4()},
            )

        for nid, uid, aeid in ((n1, u1, ae1), (n2, u1, ae2), (n3, u2, ae3)):
            await conn.execute(
                text(
                    "INSERT INTO public.user_notifications (id, user_id, activity_event_id) "
                    "VALUES (:id, :uid, :aeid)"
                ),
                {"id": nid, "uid": uid, "aeid": aeid},
            )

    return {
        "u1": u1,
        "u2": u2,
        "s1": s1,
        "s2": s2,
        "ws1": ws1,
        "ws2": ws2,
        "ws_other": ws_other,
        "n1": n1,
        "n2": n2,
        "n3": n3,
    }


async def _cleanup(admin_engine, f: dict) -> None:
    async with admin_engine.begin() as conn:
        for wid in (f["ws1"], f["ws2"], f["ws_other"]):
            await conn.execute(text("DELETE FROM public.user_notifications WHERE activity_event_id IN (SELECT id FROM public.activity_events WHERE workspace_id = :wid)"), {"wid": wid})
            await conn.execute(text("DELETE FROM public.activity_events WHERE workspace_id = :wid"), {"wid": wid})
            await conn.execute(text("DELETE FROM public.workspace_members WHERE workspace_id = :wid"), {"wid": wid})
            await conn.execute(text("DELETE FROM public.workspaces WHERE id = :wid"), {"wid": wid})
        for uid in (f["u1"], f["u2"]):
            await conn.execute(text("DELETE FROM public.refresh_token_records WHERE user_id = :uid"), {"uid": uid})
            await conn.execute(text("DELETE FROM public.users WHERE id = :uid"), {"uid": uid})


@pytest.mark.asyncio
async def test_pg_account_rls_visibility_first_read_immutability_and_concurrent_mark_read():
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    f = await _seed_two_users_with_notifications(admin_engine)
    try:
        # 1. User 1 sees only own 2 notifications across ws1 and ws2; never sees u2's n3.
        async with app_engine.begin() as conn:
            await _bind_account_ctx(conn, f["u1"], f["s1"])
            assert await conn.scalar(text("SELECT public.current_authorized_user_id()")) == f["u1"]
            cnt = await conn.scalar(text("SELECT count(*) FROM public.user_notifications"))
            assert cnt == 2
            assert await conn.scalar(
                text("SELECT public.mark_notification_read(:nid)"), {"nid": f["n3"]}
            ) is None

        # 2. Pooled connection reuse without new account context leaks zero rows.
        async with app_engine.begin() as conn:
            assert await conn.scalar(text("SELECT public.current_authorized_user_id()")) is None
            assert await conn.scalar(text("SELECT count(*) FROM public.user_notifications")) == 0
            with pytest.raises(DBAPIError):
                await conn.execute(text("SELECT public.mark_notification_read(:nid)"), {"nid": f["n1"]})

        # 3. Concurrent mark_notification_read calls preserve exact single first read_at.
        barrier = asyncio.Barrier(2)

        async def _mark_concurrent():
            async with app_engine.begin() as conn:
                await _bind_account_ctx(conn, f["u1"], f["s1"])
                await barrier.wait()
                return await conn.scalar(text("SELECT public.mark_notification_read(:nid)"), {"nid": f["n1"]})

        r_a, r_b = await asyncio.gather(_mark_concurrent(), _mark_concurrent())
        assert r_a is not None and r_b is not None
        assert r_a == r_b

        # 4. Membership deactivation hides notification; mark_all touches only currently visible unread rows.
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("UPDATE public.workspace_members SET is_active = false WHERE workspace_id = :wid AND user_id = :uid"),
                {"wid": f["ws2"], "uid": f["u1"]},
            )
        async with app_engine.begin() as conn:
            await _bind_account_ctx(conn, f["u1"], f["s1"])
            assert await conn.scalar(text("SELECT count(*) FROM public.user_notifications WHERE read_at IS NULL")) == 0
            marked = await conn.scalar(text("SELECT public.mark_all_notifications_read()"))
            assert marked == 0
            assert await conn.scalar(text("SELECT public.mark_notification_read(:nid)"), {"nid": f["n2"]}) is None

        # 5. Restoring membership exposes n2 still unread; mark_all marks it cleanly.
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("UPDATE public.workspace_members SET is_active = true WHERE workspace_id = :wid AND user_id = :uid"),
                {"wid": f["ws2"], "uid": f["u1"]},
            )
        async with app_engine.begin() as conn:
            await _bind_account_ctx(conn, f["u1"], f["s1"])
            assert await conn.scalar(text("SELECT count(*) FROM public.user_notifications WHERE read_at IS NULL")) == 1
            assert await conn.scalar(text("SELECT public.mark_all_notifications_read()")) == 1
            assert await conn.scalar(text("SELECT count(*) FROM public.user_notifications WHERE read_at IS NULL")) == 0
    finally:
        await _cleanup(admin_engine, f)
        await app_engine.dispose()
        await admin_engine.dispose()
