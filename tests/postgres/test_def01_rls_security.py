"""STORM AI — DEF-01 PostgreSQL Row-Level Security Verification Test Suite.

Verifies:
1. Capability and Tenant Isolation:
   - GUC tampering without capability returns 0 rows (the original DEF-01 exploit fails).
   - Missing, invalid, expired, or forged capability tokens yield 0 rows.
   - Cross-binding (Token A + Workspace B) yields 0 rows.
   - Setting arbitrary session GUCs never grants access to another tenant.
   - Beta tenant rows remain strictly invisible to Alpha under valid capability.
2. Atomic Workspace Bootstrap:
   - Valid signed assertion creates workspace and initial workspace_admin membership.
   - Direct INSERT into workspaces or workspace_members by storm_app is denied by RLS.
   - Forged, altered (owner, ws_id, slug, name, description, org_id), or expired assertions are rejected.
   - Replayed assertions are rejected by consumed nonces table.
   - Failed bootstrap transaction rolls back workspace, membership, and nonce consumption.
   - Inactive owner or unauthorized organization association is rejected.
   - Newly bootstrapped workspace is immediately accessible under standard capability.
3. RLS Coverage on all 11 Tenant Tables:
   - All 11 tables have relrowsecurity=true and relforcerowsecurity=true.
   - research_sessions is explicitly verified to be under RLS enforcement.
4. Global Listing:
   - public.list_user_workspaces() returns only workspaces with active membership for the user.
"""

import os
import secrets
import uuid
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.core.security import (
    generate_workspace_capability,
    generate_bootstrap_assertion,
    to_base64url,
)

APP_URL = os.getenv("STORM_DEF01_APP_DATABASE_URL") or os.getenv("STORM_SECURITY_APP_DATABASE_URL")
ADMIN_URL = os.getenv("STORM_DEF01_ADMIN_DATABASE_URL") or os.getenv("STORM_SECURITY_ADMIN_DATABASE_URL")
HMAC_SECRET = os.getenv("STORM_DEF01_HMAC_SECRET", "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef")
KEY_ID = os.getenv("STORM_DEF01_KEY_ID", "v1")

REQUIRED = (APP_URL, ADMIN_URL)
pytestmark = pytest.mark.skipif(
    not all(REQUIRED),
    reason="PostgreSQL DEF-01 test environment not configured (set STORM_DEF01_APP_DATABASE_URL and STORM_DEF01_ADMIN_DATABASE_URL)",
)

TENANT_TABLES = [
    "workspaces",
    "workspace_members",
    "projects",
    "research_jobs",
    "research_sessions",
    "outbox_events",
    "citations",
    "research_artifacts",
    "documents",
    "document_chunks",
    "usage_records",
]


async def _apply_capability_gucs(conn, workspace_id: uuid.UUID, secret_hex: str = HMAC_SECRET, key_id: str = KEY_ID):
    token, expiry_str, nonce, kid = generate_workspace_capability(
        workspace_id=workspace_id,
        secret_hex=secret_hex,
        key_id=key_id,
        ttl_seconds=300,
    )
    await conn.execute(
        text("""
            SELECT pg_catalog.set_config('app.current_workspace_id', :ws, true),
                   pg_catalog.set_config('app.workspace_capability_token', :token, true),
                   pg_catalog.set_config('app.workspace_token_expiry', :exp, true),
                   pg_catalog.set_config('app.workspace_token_nonce', :nonce, true),
                   pg_catalog.set_config('app.workspace_key_id', :kid, true)
        """),
        {"ws": str(workspace_id).lower(), "token": token, "exp": expiry_str, "nonce": nonce, "kid": kid},
    )
    return token, expiry_str, nonce, kid


# -----------------------------------------------------------------------------
# 1. Tenant Table Coverage and RLS Configuration
# -----------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_all_11_tenant_tables_have_forced_rls():
    """Verify that all 11 tenant tables have ENABLE and FORCE ROW LEVEL SECURITY enabled."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    try:
        async with admin_engine.connect() as conn:
            for table in TENANT_TABLES:
                res = await conn.execute(
                    text("""
                        SELECT relrowsecurity, relforcerowsecurity
                          FROM pg_class
                         WHERE relname = :table
                           AND relnamespace = (SELECT oid FROM pg_namespace WHERE nspname = 'public')
                    """),
                    {"table": table},
                )
                row = res.one_or_none()
                assert row is not None, f"Table public.{table} not found in pg_class"
                assert row[0] is True, f"Table public.{table} does not have ROW LEVEL SECURITY enabled"
                assert row[1] is True, f"Table public.{table} does not have FORCE ROW LEVEL SECURITY enabled"
    finally:
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_secret_and_nonce_tables_inaccessible_to_storm_app():
    """Verify that storm_app has REVOKE ALL on private_security tables."""
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    try:
        for tbl in ("tenant_hmac_secrets", "consumed_bootstrap_nonces"):
            async with app_engine.connect() as conn:
                with pytest.raises(DBAPIError) as exc:
                    await conn.execute(text(f"SELECT * FROM private_security.{tbl}"))
                assert getattr(exc.value.orig, "sqlstate", None) == "42501", f"Expected 42501 for private_security.{tbl}"
    finally:
        await app_engine.dispose()


# -----------------------------------------------------------------------------
# 2. Capability and GUC Tampering Tests (The Core DEF-01 Vulnerability Fix)
# -----------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_guc_tampering_without_capability_returns_zero_rows():
    """Reproduce the original DEF-01 exploit: setting app.current_workspace_id alone MUST return 0 rows."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    ws_victim = uuid.uuid4()
    proj_victim = uuid.uuid4()
    job_victim = uuid.uuid4()
    sess_victim = uuid.uuid4()

    try:
        # Seed victim tenant data via admin
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("INSERT INTO public.workspaces (id, name, slug) VALUES (:id, 'Victim WS', :slug)"),
                {"id": ws_victim, "slug": f"victim-{ws_victim.hex[:8]}"},
            )
            await conn.execute(
                text("INSERT INTO public.projects (id, workspace_id, name) VALUES (:id, :ws, 'Victim Proj')"),
                {"id": proj_victim, "ws": ws_victim},
            )
            await conn.execute(
                text("""
                    INSERT INTO public.research_jobs (id, project_id, workspace_id, idempotency_key, topic, engine_type)
                    VALUES (:id, :proj, :ws, :key, 'Victim Topic', 'storm')
                """),
                {"id": job_victim, "proj": proj_victim, "ws": ws_victim, "key": f"key-{job_victim.hex[:8]}"},
            )
            await conn.execute(
                text("INSERT INTO public.research_sessions (id, research_job_id, workspace_id) VALUES (:id, :job, :ws)"),
                {"id": sess_victim, "job": job_victim, "ws": ws_victim},
            )

        # Attacker connects as storm_app and attempts legacy GUC tampering
        async with app_engine.connect() as conn:
            # 1. Unilateral GUC setting (the former exploit)
            await conn.execute(
                text("SELECT pg_catalog.set_config('app.current_workspace_id', :ws, true)"),
                {"ws": str(ws_victim)},
            )

            # Resolver function must return NULL
            res = await conn.execute(text("SELECT public.current_authorized_workspace_id()"))
            assert res.scalar_one_or_none() is None, "current_authorized_workspace_id must return NULL without capability"

            # All tenant tables must return 0 rows
            for tbl, row_id in [
                ("workspaces", ws_victim),
                ("projects", proj_victim),
                ("research_jobs", job_victim),
                ("research_sessions", sess_victim),
            ]:
                count = await conn.scalar(
                    text(f"SELECT count(*) FROM public.{tbl} WHERE id = :id"),
                    {"id": row_id},
                )
                assert count == 0, f"Vulnerability detected: table {tbl} leaked rows via GUC tampering!"
    finally:
        # Clean up
        async with admin_engine.begin() as conn:
            await conn.execute(text("DELETE FROM public.workspaces WHERE id = :id"), {"id": ws_victim})
        await admin_engine.dispose()
        await app_engine.dispose()


@pytest.mark.asyncio
async def test_forged_or_invalid_capabilities_return_zero_rows():
    """Verify that forged, expired, malformed, or cross-bound capabilities are rejected."""
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    ws_a = uuid.uuid4()
    ws_b = uuid.uuid4()

    try:
        async with app_engine.connect() as conn:
            # Case 1: Forged 64-char hex token
            await conn.execute(
                text("""
                    SELECT pg_catalog.set_config('app.current_workspace_id', :ws, true),
                           pg_catalog.set_config('app.workspace_capability_token', :token, true),
                           pg_catalog.set_config('app.workspace_token_expiry', '2000000000', true),
                           pg_catalog.set_config('app.workspace_token_nonce', '0123456789abcdef', true),
                           pg_catalog.set_config('app.workspace_key_id', 'v1', true)
                """),
                {"ws": str(ws_a), "token": "0" * 64},
            )
            assert await conn.scalar(text("SELECT public.current_authorized_workspace_id()")) is None

            # Case 2: Expired token
            token, _, nonce, kid = generate_workspace_capability(ws_a, HMAC_SECRET, KEY_ID, ttl_seconds=-10)
            await conn.execute(
                text("""
                    SELECT pg_catalog.set_config('app.current_workspace_id', :ws, true),
                           pg_catalog.set_config('app.workspace_capability_token', :token, true),
                           pg_catalog.set_config('app.workspace_token_expiry', '1000000000', true),
                           pg_catalog.set_config('app.workspace_token_nonce', :nonce, true),
                           pg_catalog.set_config('app.workspace_key_id', :kid, true)
                """),
                {"ws": str(ws_a), "token": token, "nonce": nonce, "kid": kid},
            )
            assert await conn.scalar(text("SELECT public.current_authorized_workspace_id()")) is None

            # Case 3: Cross-bound token: Token signed for ws_a, but GUC set to ws_b
            token_a, exp_a, nonce_a, kid_a = generate_workspace_capability(ws_a, HMAC_SECRET, KEY_ID, ttl_seconds=300)
            await conn.execute(
                text("""
                    SELECT pg_catalog.set_config('app.current_workspace_id', :ws, true),
                           pg_catalog.set_config('app.workspace_capability_token', :token, true),
                           pg_catalog.set_config('app.workspace_token_expiry', :exp, true),
                           pg_catalog.set_config('app.workspace_token_nonce', :nonce, true),
                           pg_catalog.set_config('app.workspace_key_id', :kid, true)
                """),
                {"ws": str(ws_b), "token": token_a, "exp": exp_a, "nonce": nonce_a, "kid": kid_a},
            )
            assert await conn.scalar(text("SELECT public.current_authorized_workspace_id()")) is None

            # Case 4: Missing or invalid key_id
            await conn.execute(
                text("""
                    SELECT pg_catalog.set_config('app.current_workspace_id', :ws, true),
                           pg_catalog.set_config('app.workspace_capability_token', :token, true),
                           pg_catalog.set_config('app.workspace_token_expiry', :exp, true),
                           pg_catalog.set_config('app.workspace_token_nonce', :nonce, true),
                           pg_catalog.set_config('app.workspace_key_id', 'v_nonexistent', true)
                """),
                {"ws": str(ws_a), "token": token_a, "exp": exp_a, "nonce": nonce_a},
            )
            assert await conn.scalar(text("SELECT public.current_authorized_workspace_id()")) is None

            # Case 5: Non-UUID workspace string (must fail closed without SQL exception)
            await conn.execute(
                text("""
                    SELECT pg_catalog.set_config('app.current_workspace_id', 'not-a-valid-uuid', true),
                           pg_catalog.set_config('app.workspace_capability_token', :token, true),
                           pg_catalog.set_config('app.workspace_token_expiry', :exp, true),
                           pg_catalog.set_config('app.workspace_token_nonce', :nonce, true),
                           pg_catalog.set_config('app.workspace_key_id', 'v1', true)
                """),
                {"token": token_a, "exp": exp_a, "nonce": nonce_a},
            )
            assert await conn.scalar(text("SELECT public.current_authorized_workspace_id()")) is None
    finally:
        await app_engine.dispose()


@pytest.mark.asyncio
async def test_cross_workspace_isolation_under_valid_capabilities():
    """Verify Alpha and Beta tenant data isolation using authentic capabilities."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)

    ws_alpha, ws_beta = uuid.uuid4(), uuid.uuid4()
    proj_alpha, proj_beta = uuid.uuid4(), uuid.uuid4()
    job_alpha, job_beta = uuid.uuid4(), uuid.uuid4()

    try:
        # Seed both tenants via admin
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("INSERT INTO public.workspaces (id, name, slug) VALUES (:a, 'Alpha', :sa), (:b, 'Beta', :sb)"),
                {"a": ws_alpha, "sa": f"alpha-{ws_alpha.hex[:8]}", "b": ws_beta, "sb": f"beta-{ws_beta.hex[:8]}"},
            )
            await conn.execute(
                text("INSERT INTO public.projects (id, workspace_id, name) VALUES (:pa, :wa, 'PA'), (:pb, :wb, 'PB')"),
                {"pa": proj_alpha, "wa": ws_alpha, "pb": proj_beta, "wb": ws_beta},
            )
            await conn.execute(
                text("""
                    INSERT INTO public.research_jobs (id, project_id, workspace_id, idempotency_key, topic, engine_type)
                    VALUES (:ja, :pa, :wa, :ka, 'Topic A', 'storm'),
                           (:jb, :pb, :wb, :kb, 'Topic B', 'storm')
                """),
                {
                    "ja": job_alpha, "pa": proj_alpha, "wa": ws_alpha, "ka": f"ka-{job_alpha.hex[:8]}",
                    "jb": job_beta, "pb": proj_beta, "wb": ws_beta, "kb": f"kb-{job_beta.hex[:8]}",
                },
            )

        # 1. Connect as storm_app with Alpha capability
        async with app_engine.connect() as conn:
            await _apply_capability_gucs(conn, ws_alpha)
            assert await conn.scalar(text("SELECT public.current_authorized_workspace_id()")) == ws_alpha

            # Alpha sees only Alpha's project and job
            projects = (await conn.execute(text("SELECT id FROM public.projects"))).scalars().all()
            jobs = (await conn.execute(text("SELECT id FROM public.research_jobs"))).scalars().all()
            assert projects == [proj_alpha]
            assert jobs == [job_alpha]

        # 2. Connect as storm_app with Beta capability
        async with app_engine.connect() as conn:
            await _apply_capability_gucs(conn, ws_beta)
            assert await conn.scalar(text("SELECT public.current_authorized_workspace_id()")) == ws_beta

            # Beta sees only Beta's project and job
            projects = (await conn.execute(text("SELECT id FROM public.projects"))).scalars().all()
            jobs = (await conn.execute(text("SELECT id FROM public.research_jobs"))).scalars().all()
            assert projects == [proj_beta]
            assert jobs == [job_beta]
    finally:
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM public.workspaces WHERE id IN (:a, :b)"),
                {"a": ws_alpha, "b": ws_beta},
            )
        await admin_engine.dispose()
        await app_engine.dispose()


# -----------------------------------------------------------------------------
# 3. Direct DML Denial to storm_app
# -----------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_direct_storm_app_insert_on_workspaces_and_members_rejected():
    """Verify that storm_app cannot directly insert into workspaces or workspace_members without valid capability."""
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    new_ws = uuid.uuid4()
    new_member = uuid.uuid4()
    dummy_user = uuid.uuid4()

    try:
        # Case 1: Direct INSERT workspaces without capability
        async with app_engine.connect() as conn:
            with pytest.raises(DBAPIError) as exc:
                await conn.execute(
                    text("INSERT INTO public.workspaces (id, name, slug) VALUES (:id, 'Hacked', 'hacked')"),
                    {"id": new_ws},
                )
            assert getattr(exc.value.orig, "sqlstate", None) == "42501"

        # Case 2: Direct INSERT workspace_members without capability
        async with app_engine.connect() as conn:
            with pytest.raises(DBAPIError) as exc:
                await conn.execute(
                    text("INSERT INTO public.workspace_members (id, workspace_id, user_id, role) VALUES (:id, :ws, :u, 'workspace_admin')"),
                    {"id": new_member, "ws": new_ws, "u": dummy_user},
                )
            assert getattr(exc.value.orig, "sqlstate", None) == "42501"
    finally:
        await app_engine.dispose()


# -----------------------------------------------------------------------------
# 4. Atomic Workspace Bootstrap Function Verification
# -----------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_valid_bootstrap_creates_workspace_and_owner_membership():
    """Verify that a valid signed bootstrap assertion creates both workspace and owner atomically."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    user_owner = uuid.uuid4()
    new_ws = uuid.uuid4()
    ws_slug = f"boot-{new_ws.hex[:8]}"
    ws_name = "Bootstrap Lab"
    ws_desc = "Testing atomic bootstrap"

    try:
        # Seed owner user
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("INSERT INTO public.users (id, email, hashed_password, is_active) VALUES (:u, :e, 'unused', true)"),
                {"u": user_owner, "e": f"owner-{user_owner.hex[:8]}@test.example"},
            )

        # Generate valid bootstrap assertion
        token, expiry_epoch, nonce = generate_bootstrap_assertion(
            owner_user_id=user_owner,
            workspace_id=new_ws,
            name=ws_name,
            slug=ws_slug,
            organization_id=None,
            description=ws_desc,
            secret_hex=HMAC_SECRET,
            key_id=KEY_ID,
            ttl_seconds=60,
        )

        # Execute bootstrap via storm_app connection
        async with app_engine.begin() as conn:
            stmt = text("""
                SELECT public.bootstrap_workspace_with_owner(
                    :ws_id, :name, :slug, :org_id, :description,
                    :owner_id, :expiry, :nonce, :key_id, :token
                )
            """)
            result = await conn.execute(
                stmt,
                {
                    "ws_id": new_ws,
                    "name": ws_name,
                    "slug": ws_slug,
                    "org_id": None,
                    "description": ws_desc,
                    "owner_id": user_owner,
                    "expiry": expiry_epoch,
                    "nonce": nonce,
                    "key_id": KEY_ID,
                    "token": token,
                },
            )
            assert result.scalar_one() == new_ws

        # Verify admin database sees both workspace and owner membership
        async with admin_engine.connect() as conn:
            ws_row = (await conn.execute(text("SELECT id, name, slug, description FROM public.workspaces WHERE id = :id"), {"id": new_ws})).one()
            assert ws_row.id == new_ws
            assert ws_row.name == ws_name
            assert ws_row.slug == ws_slug
            assert ws_row.description == ws_desc

            member_row = (await conn.execute(
                text("SELECT user_id, role, is_active FROM public.workspace_members WHERE workspace_id = :id"),
                {"id": new_ws},
            )).one()
            assert member_row.user_id == user_owner
            assert member_row.role == "workspace_admin"
            assert member_row.is_active is True

        # Verify storm_app can immediately use capability for this newly created workspace
        async with app_engine.connect() as conn:
            await _apply_capability_gucs(conn, new_ws)
            ws_res = await conn.execute(text("SELECT id, name FROM public.workspaces WHERE id = :id"), {"id": new_ws})
            assert ws_res.scalar_one() == new_ws
    finally:
        async with admin_engine.begin() as conn:
            await conn.execute(text("DELETE FROM public.workspaces WHERE id = :id"), {"id": new_ws})
            await conn.execute(text("DELETE FROM public.users WHERE id = :id"), {"id": user_owner})
        await admin_engine.dispose()
        await app_engine.dispose()


@pytest.mark.asyncio
async def test_bootstrap_replay_rejection():
    """Verify that replaying a consumed assertion nonce is rejected by PostgreSQL."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    user_owner = uuid.uuid4()
    ws_1 = uuid.uuid4()
    ws_slug = f"replay-{ws_1.hex[:8]}"

    try:
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("INSERT INTO public.users (id, email, hashed_password, is_active) VALUES (:u, :e, 'unused', true)"),
                {"u": user_owner, "e": f"replay-{user_owner.hex[:8]}@test.example"},
            )

        token, expiry_epoch, nonce = generate_bootstrap_assertion(
            owner_user_id=user_owner,
            workspace_id=ws_1,
            name="Replay Test",
            slug=ws_slug,
            organization_id=None,
            description=None,
            secret_hex=HMAC_SECRET,
            key_id=KEY_ID,
            ttl_seconds=60,
        )

        params = {
            "ws_id": ws_1,
            "name": "Replay Test",
            "slug": ws_slug,
            "org_id": None,
            "description": None,
            "owner_id": user_owner,
            "expiry": expiry_epoch,
            "nonce": nonce,
            "key_id": KEY_ID,
            "token": token,
        }

        # First bootstrap succeeds
        async with app_engine.begin() as conn:
            stmt = text("""
                SELECT public.bootstrap_workspace_with_owner(
                    :ws_id, :name, :slug, :org_id, :description,
                    :owner_id, :expiry, :nonce, :key_id, :token
                )
            """)
            res = await conn.execute(stmt, params)
            assert res.scalar_one() == ws_1

        # Replay attempt with same nonce and assertion MUST fail with 23505 (unique_violation)
        async with app_engine.connect() as conn:
            with pytest.raises(DBAPIError) as exc:
                await conn.execute(stmt, params)
            orig = getattr(exc.value.orig, "sqlstate", None) or getattr(exc.value.orig, "pgcode", None)
            assert orig == "23505", "Replay assertion must trigger unique_violation on consumed nonce"
    finally:
        async with admin_engine.begin() as conn:
            await conn.execute(text("DELETE FROM public.workspaces WHERE id = :id"), {"id": ws_1})
            await conn.execute(text("DELETE FROM public.users WHERE id = :id"), {"id": user_owner})
        await admin_engine.dispose()
        await app_engine.dispose()


@pytest.mark.asyncio
async def test_bootstrap_tampering_rejections():
    """Verify that tampering with any assertion field (owner, ws_id, slug, name, desc, org) causes rejection."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    user_owner = uuid.uuid4()
    victim_user = uuid.uuid4()
    ws_id = uuid.uuid4()
    slug = f"tamper-{ws_id.hex[:8]}"

    try:
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("INSERT INTO public.users (id, email, hashed_password, is_active) VALUES (:u1, :e1, 'unused', true), (:u2, :e2, 'unused', true)"),
                {"u1": user_owner, "e1": f"u1-{user_owner.hex[:8]}@test.example", "u2": victim_user, "e2": f"u2-{victim_user.hex[:8]}@test.example"},
            )

        token, expiry_epoch, nonce = generate_bootstrap_assertion(
            owner_user_id=user_owner,
            workspace_id=ws_id,
            name="Original Name",
            slug=slug,
            organization_id=None,
            description="Original Desc",
            secret_hex=HMAC_SECRET,
            key_id=KEY_ID,
            ttl_seconds=60,
        )

        base_params = {
            "ws_id": ws_id,
            "name": "Original Name",
            "slug": slug,
            "org_id": None,
            "description": "Original Desc",
            "owner_id": user_owner,
            "expiry": expiry_epoch,
            "nonce": nonce,
            "key_id": KEY_ID,
            "token": token,
        }

        stmt = text("""
            SELECT public.bootstrap_workspace_with_owner(
                :ws_id, :name, :slug, :org_id, :description,
                :owner_id, :expiry, :nonce, :key_id, :token
            )
        """)

        # 1. Altered owner ID
        tampered_owner = dict(base_params, owner_id=victim_user)
        async with app_engine.connect() as conn:
            with pytest.raises(DBAPIError) as exc:
                await conn.execute(stmt, tampered_owner)
            assert getattr(exc.value.orig, "sqlstate", None) == "28000"

        # 2. Altered workspace ID
        tampered_ws = dict(base_params, ws_id=uuid.uuid4())
        async with app_engine.connect() as conn:
            with pytest.raises(DBAPIError) as exc:
                await conn.execute(stmt, tampered_ws)
            assert getattr(exc.value.orig, "sqlstate", None) == "28000"

        # 3. Altered slug
        tampered_slug = dict(base_params, slug="tampered-slug")
        async with app_engine.connect() as conn:
            with pytest.raises(DBAPIError) as exc:
                await conn.execute(stmt, tampered_slug)
            assert getattr(exc.value.orig, "sqlstate", None) == "28000"

        # 4. Altered name
        tampered_name = dict(base_params, name="Tampered Name")
        async with app_engine.connect() as conn:
            with pytest.raises(DBAPIError) as exc:
                await conn.execute(stmt, tampered_name)
            assert getattr(exc.value.orig, "sqlstate", None) == "28000"

        # 5. Altered description
        tampered_desc = dict(base_params, description="Tampered Desc")
        async with app_engine.connect() as conn:
            with pytest.raises(DBAPIError) as exc:
                await conn.execute(stmt, tampered_desc)
            assert getattr(exc.value.orig, "sqlstate", None) == "28000"

        # 6. Altered organization ID
        tampered_org = dict(base_params, org_id=uuid.uuid4())
        async with app_engine.connect() as conn:
            with pytest.raises(DBAPIError) as exc:
                await conn.execute(stmt, tampered_org)
            assert getattr(exc.value.orig, "sqlstate", None) == "28000"

        # 7. Expired assertion
        token_exp, exp_past, nonce_exp = generate_bootstrap_assertion(
            owner_user_id=user_owner,
            workspace_id=uuid.uuid4(),
            name="Expired Test",
            slug="expired-slug",
            organization_id=None,
            description=None,
            secret_hex=HMAC_SECRET,
            key_id=KEY_ID,
            ttl_seconds=-10,
        )
        expired_params = dict(base_params, expiry=exp_past, token=token_exp, nonce=nonce_exp)
        async with app_engine.connect() as conn:
            with pytest.raises(DBAPIError) as exc:
                await conn.execute(stmt, expired_params)
            assert getattr(exc.value.orig, "sqlstate", None) == "22023"
    finally:
        async with admin_engine.begin() as conn:
            await conn.execute(text("DELETE FROM public.users WHERE id IN (:u1, :u2)"), {"u1": user_owner, "u2": victim_user})
        await admin_engine.dispose()
        await app_engine.dispose()


@pytest.mark.asyncio
async def test_bootstrap_unauthorized_organization_rejected():
    """Verify that a user cannot bootstrap a workspace for an organization they do not belong to."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    user_owner = uuid.uuid4()
    org_id = uuid.uuid4()
    ws_id = uuid.uuid4()
    slug = f"org-unauth-{ws_id.hex[:8]}"

    try:
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("INSERT INTO public.users (id, email, hashed_password, is_active) VALUES (:u, :e, 'unused', true)"),
                {"u": user_owner, "e": f"unauth-{user_owner.hex[:8]}@test.example"},
            )
            await conn.execute(
                text("INSERT INTO public.organizations (id, name, slug) VALUES (:o, 'Org Test', :oslug)"),
                {"o": org_id, "oslug": f"org-{org_id.hex[:8]}"},
            )
            # Notice: user_owner is NOT added to organization_members!

        token, expiry_epoch, nonce = generate_bootstrap_assertion(
            owner_user_id=user_owner,
            workspace_id=ws_id,
            name="Org Workspace",
            slug=slug,
            organization_id=org_id,
            description=None,
            secret_hex=HMAC_SECRET,
            key_id=KEY_ID,
            ttl_seconds=60,
        )

        async with app_engine.connect() as conn:
            with pytest.raises(DBAPIError) as exc:
                await conn.execute(
                    text("""
                        SELECT public.bootstrap_workspace_with_owner(
                            :ws_id, :name, :slug, :org_id, :description,
                            :owner_id, :expiry, :nonce, :key_id, :token
                        )
                    """),
                    {
                        "ws_id": ws_id,
                        "name": "Org Workspace",
                        "slug": slug,
                        "org_id": org_id,
                        "description": None,
                        "owner_id": user_owner,
                        "expiry": expiry_epoch,
                        "nonce": nonce,
                        "key_id": KEY_ID,
                        "token": token,
                    },
                )
            assert getattr(exc.value.orig, "sqlstate", None) == "42501", "Unauthorized org association must fail with 42501"
    finally:
        async with admin_engine.begin() as conn:
            await conn.execute(text("DELETE FROM public.organizations WHERE id = :o"), {"o": org_id})
            await conn.execute(text("DELETE FROM public.users WHERE id = :u"), {"u": user_owner})
        await admin_engine.dispose()
        await app_engine.dispose()


@pytest.mark.asyncio
async def test_list_user_workspaces_returns_only_enrolled_workspaces():
    """Verify that public.list_user_workspaces() isolates workspaces by active user membership."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    user_a = uuid.uuid4()
    user_b = uuid.uuid4()
    ws_1 = uuid.uuid4()
    ws_2 = uuid.uuid4()
    ws_3 = uuid.uuid4()

    try:
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("INSERT INTO public.users (id, email, hashed_password, is_active) VALUES (:ua, 'ua@test.example', 'unused', true), (:ub, 'ub@test.example', 'unused', true)"),
                {"ua": user_a, "ub": user_b},
            )
            await conn.execute(
                text("INSERT INTO public.workspaces (id, name, slug) VALUES (:w1, 'W1', 'w1'), (:w2, 'W2', 'w2'), (:w3, 'W3', 'w3')"),
                {"w1": ws_1, "w2": ws_2, "w3": ws_3},
            )
            # User A belongs to W1 and W2
            await conn.execute(
                text("INSERT INTO public.workspace_members (id, workspace_id, user_id, role, is_active) VALUES (:m1, :w1, :ua, 'researcher', true), (:m2, :w2, :ua, 'workspace_admin', true)"),
                {"m1": uuid.uuid4(), "w1": ws_1, "ua": user_a, "m2": uuid.uuid4(), "w2": ws_2},
            )
            # User B belongs to W3
            await conn.execute(
                text("INSERT INTO public.workspace_members (id, workspace_id, user_id, role, is_active) VALUES (:m3, :w3, :ub, 'workspace_admin', true)"),
                {"m3": uuid.uuid4(), "w3": ws_3, "ub": user_b},
            )

        async with app_engine.connect() as conn:
            res_a = await conn.execute(text("SELECT id FROM public.list_user_workspaces(:u)"), {"u": user_a})
            workspaces_a = set(res_a.scalars().all())
            assert workspaces_a == {ws_1, ws_2}, "User A must only see W1 and W2"

            res_b = await conn.execute(text("SELECT id FROM public.list_user_workspaces(:u)"), {"u": user_b})
            workspaces_b = set(res_b.scalars().all())
            assert workspaces_b == {ws_3}, "User B must only see W3"
    finally:
        async with admin_engine.begin() as conn:
            await conn.execute(text("DELETE FROM public.workspaces WHERE id IN (:w1, :w2, :w3)"), {"w1": ws_1, "w2": ws_2, "w3": ws_3})
            await conn.execute(text("DELETE FROM public.users WHERE id IN (:ua, :ub)"), {"ua": user_a, "ub": user_b})
        await admin_engine.dispose()
        await app_engine.dispose()


@pytest.mark.asyncio
async def test_bootstrap_inactive_owner_rejected():
    """Verify that an inactive owner account cannot bootstrap a workspace."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    inactive_user = uuid.uuid4()
    ws_id = uuid.uuid4()

    try:
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("INSERT INTO public.users (id, email, hashed_password, is_active) VALUES (:u, 'inactive@test.example', 'unused', false)"),
                {"u": inactive_user},
            )

        token, expiry_epoch, nonce = generate_bootstrap_assertion(
            owner_user_id=inactive_user,
            workspace_id=ws_id,
            name="Inactive Test",
            slug=f"inactive-{ws_id.hex[:8]}",
            organization_id=None,
            description=None,
            secret_hex=HMAC_SECRET,
            key_id=KEY_ID,
            ttl_seconds=60,
        )

        async with app_engine.connect() as conn:
            with pytest.raises(DBAPIError) as exc:
                await conn.execute(
                    text("""
                        SELECT public.bootstrap_workspace_with_owner(
                            :ws_id, :name, :slug, :org_id, :description,
                            :owner_id, :expiry, :nonce, :key_id, :token
                        )
                    """),
                    {
                        "ws_id": ws_id,
                        "name": "Inactive Test",
                        "slug": f"inactive-{ws_id.hex[:8]}",
                        "org_id": None,
                        "description": None,
                        "owner_id": inactive_user,
                        "expiry": expiry_epoch,
                        "nonce": nonce,
                        "key_id": KEY_ID,
                        "token": token,
                    },
                )
            assert getattr(exc.value.orig, "sqlstate", None) == "23503"
    finally:
        async with admin_engine.begin() as conn:
            await conn.execute(text("DELETE FROM public.users WHERE id = :u"), {"u": inactive_user})
        await admin_engine.dispose()
        await app_engine.dispose()


@pytest.mark.asyncio
async def test_bootstrap_transaction_rollback_preserves_nonce_usability():
    """Verify that a rolled back bootstrap transaction rolls back consumed nonce and permits retry."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    owner_user = uuid.uuid4()
    ws_id = uuid.uuid4()
    slug = f"rollback-{ws_id.hex[:8]}"

    try:
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("INSERT INTO public.users (id, email, hashed_password, is_active) VALUES (:u, 'rollback@test.example', 'unused', true)"),
                {"u": owner_user},
            )

        token, expiry_epoch, nonce = generate_bootstrap_assertion(
            owner_user_id=owner_user,
            workspace_id=ws_id,
            name="Rollback Test",
            slug=slug,
            organization_id=None,
            description=None,
            secret_hex=HMAC_SECRET,
            key_id=KEY_ID,
            ttl_seconds=60,
        )

        params = {
            "ws_id": ws_id,
            "name": "Rollback Test",
            "slug": slug,
            "org_id": None,
            "description": None,
            "owner_id": owner_user,
            "expiry": expiry_epoch,
            "nonce": nonce,
            "key_id": KEY_ID,
            "token": token,
        }

        # 1. Execute bootstrap inside a transaction that explicitly rolls back
        async with app_engine.connect() as conn:
            trans = await conn.begin()
            res = await conn.execute(
                text("""
                    SELECT public.bootstrap_workspace_with_owner(
                        :ws_id, :name, :slug, :org_id, :description,
                        :owner_id, :expiry, :nonce, :key_id, :token
                    )
                """),
                params,
            )
            assert res.scalar_one() == ws_id
            await trans.rollback()

        # 2. Verify nonce is NOT consumed in admin table
        async with admin_engine.connect() as conn:
            cnt = await conn.scalar(
                text("SELECT count(*) FROM private_security.consumed_bootstrap_nonces WHERE key_id = :kid AND nonce = :nonce"),
                {"kid": KEY_ID, "nonce": nonce},
            )
            assert cnt == 0, "Rolled back transaction must not leave consumed nonce"

            ws_cnt = await conn.scalar(text("SELECT count(*) FROM public.workspaces WHERE id = :id"), {"id": ws_id})
            assert ws_cnt == 0, "Rolled back transaction must not leave workspace"

        # 3. The exact same assertion and nonce can now be executed and committed
        async with app_engine.begin() as conn:
            res = await conn.execute(
                text("""
                    SELECT public.bootstrap_workspace_with_owner(
                        :ws_id, :name, :slug, :org_id, :description,
                        :owner_id, :expiry, :nonce, :key_id, :token
                    )
                """),
                params,
            )
            assert res.scalar_one() == ws_id

        # 4. Now the nonce is committed
        async with admin_engine.connect() as conn:
            cnt = await conn.scalar(
                text("SELECT count(*) FROM private_security.consumed_bootstrap_nonces WHERE key_id = :kid AND nonce = :nonce"),
                {"kid": KEY_ID, "nonce": nonce},
            )
            assert cnt == 1, "Committed transaction must record consumed nonce"
    finally:
        async with admin_engine.begin() as conn:
            await conn.execute(text("DELETE FROM public.workspaces WHERE id = :id"), {"id": ws_id})
            await conn.execute(text("DELETE FROM public.users WHERE id = :u"), {"u": owner_user})
        await admin_engine.dispose()
        await app_engine.dispose()


@pytest.mark.asyncio
async def test_fastapi_endpoints_live_postgresql():
    """Verify full end-to-end FastAPI workspace flows against live PostgreSQL."""
    from httpx import ASGITransport, AsyncClient
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from app.core.security import create_access_token
    from app.db.models.identity import User
    from app.db.session import get_db_session
    from app.main import app

    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    app_sessions = async_sessionmaker(app_engine, expire_on_commit=False, autoflush=False)

    user_a = uuid.uuid4()
    user_b = uuid.uuid4()
    created_ws_id = None

    async def override_get_db_session():
        async with app_sessions() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db_session] = override_get_db_session

    try:
        # Seed users
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("INSERT INTO public.users (id, email, hashed_password, is_active, is_verified) VALUES (:ua, 'user_a@test.live', 'unused', true, true), (:ub, 'user_b@test.live', 'unused', true, true)"),
                {"ua": user_a, "ub": user_b},
            )

        family_a, family_b = uuid.uuid4(), uuid.uuid4()
        async with admin_engine.begin() as conn:
            await conn.execute(text("""
                INSERT INTO public.refresh_token_records (id,user_id,family_id,token_hash,is_revoked,expires_at)
                VALUES (:a1,:ua,:fa,:ha,false,now()+interval '7 days'),
                       (:b1,:ub,:fb,:hb,false,now()+interval '7 days')
            """), {
                "a1": uuid.uuid4(), "ua": user_a, "fa": family_a, "ha": uuid.uuid4().hex * 2,
                "b1": uuid.uuid4(), "ub": user_b, "fb": family_b, "hb": uuid.uuid4().hex * 2,
            })
        token_a = create_access_token(str(user_a), session_id=str(family_a), token_version=1)
        token_b = create_access_token(str(user_b), session_id=str(family_b), token_version=1)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1. User A creates a new workspace
            create_resp = await client.post(
                "/api/v1/workspaces",
                json={"name": "End-to-End Lab", "slug": f"e2e-lab-{user_a.hex[:6]}"},
                headers={"Authorization": f"Bearer {token_a}"},
            )
            assert create_resp.status_code == 201, create_resp.text
            ws_data = create_resp.json()
            created_ws_id = uuid.UUID(ws_data["id"])
            assert ws_data["name"] == "End-to-End Lab"

            # 2. User A lists workspaces: should see the newly created workspace
            list_a_resp = await client.get(
                "/api/v1/workspaces",
                headers={"Authorization": f"Bearer {token_a}"},
            )
            assert list_a_resp.status_code == 200
            user_a_ws_ids = [w["id"] for w in list_a_resp.json()]
            assert str(created_ws_id) in user_a_ws_ids

            # 3. User B lists workspaces: should NOT see User A's workspace
            list_b_resp = await client.get(
                "/api/v1/workspaces",
                headers={"Authorization": f"Bearer {token_b}"},
            )
            assert list_b_resp.status_code == 200
            user_b_ws_ids = [w["id"] for w in list_b_resp.json()]
            assert str(created_ws_id) not in user_b_ws_ids

            # 4. User B attempts to access User A's workspace directly -> 403 Forbidden
            access_b_resp = await client.get(
                f"/api/v1/workspaces/{created_ws_id}",
                headers={"Authorization": f"Bearer {token_b}"},
            )
            assert access_b_resp.status_code == 403, "Non-member must be denied access"

            # 5. User A accesses their workspace -> 200 OK
            access_a_resp = await client.get(
                f"/api/v1/workspaces/{created_ws_id}",
                headers={"Authorization": f"Bearer {token_a}"},
            )
            assert access_a_resp.status_code == 200
            assert access_a_resp.json()["id"] == str(created_ws_id)

            # 6. User A (workspace_admin) adds User B as researcher
            add_member_resp = await client.post(
                f"/api/v1/workspaces/{created_ws_id}/members",
                json={"user_id": str(user_b), "role": "researcher"},
                headers={"Authorization": f"Bearer {token_a}"},
            )
            assert add_member_resp.status_code == 201, add_member_resp.text

            # 7. User B now accesses the workspace -> 200 OK
            access_b_after = await client.get(
                f"/api/v1/workspaces/{created_ws_id}",
                headers={"Authorization": f"Bearer {token_b}"},
            )
            assert access_b_after.status_code == 200
    finally:
        app.dependency_overrides.pop(get_db_session, None)
        if created_ws_id:
            async with admin_engine.begin() as conn:
                await conn.execute(text("DELETE FROM public.workspaces WHERE id = :id"), {"id": created_ws_id})
        async with admin_engine.begin() as conn:
            await conn.execute(text("DELETE FROM public.users WHERE id IN (:ua, :ub)"), {"ua": user_a, "ub": user_b})
        await admin_engine.dispose()
        await app_engine.dispose()

