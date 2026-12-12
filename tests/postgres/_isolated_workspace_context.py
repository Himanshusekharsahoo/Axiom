"""Helpers for signed workspace context in the disposable PostgreSQL test DB."""

from __future__ import annotations

import uuid

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool


def isolated_test_target(database_url: str) -> tuple[str, int, str]:
    """Accept only the repository's two explicitly isolated PostgreSQL targets."""
    url = make_url(database_url)
    target = (url.host, url.port, url.database)
    allowed = {
        ("127.0.0.1", 55432, "storm_ai_test"),
        ("127.0.0.1", 55433, "storm_ai_acceptance"),
    }
    if target not in allowed:
        raise AssertionError("Refusing a PostgreSQL URL outside the isolated test allowlist")
    return target


async def read_isolated_workspace_hmac(admin_url: str) -> tuple[str, str]:
    """Read the isolated DB's active signer without exposing it in test output."""
    expected_target = isolated_test_target(admin_url)

    engine = create_async_engine(admin_url, poolclass=NullPool, connect_args={"timeout": 3})
    try:
        async with engine.connect() as conn:
            identity = (
                await conn.execute(
                    text("SELECT current_database(), current_user, inet_server_port(), rolsuper "
                         "FROM pg_roles WHERE rolname = current_user")
                )
            ).one()
            assert identity == (expected_target[2], "postgres", 5432, True), (
                "Workspace signing key must be read only from the isolated administrator connection"
            )
            keys = (
                await conn.execute(
                    text("""
                        SELECT key_id, pg_catalog.encode(secret_key, 'hex')
                          FROM private_security.tenant_hmac_secrets
                         WHERE is_active AND retired_at IS NULL
                    """)
                )
            ).all()
            assert len(keys) == 1 and len(keys[0][1]) == 64
            return keys[0][0], keys[0][1]
    finally:
        await engine.dispose()


async def set_isolated_workspace_context(conn, workspace_id: uuid.UUID, admin_url: str) -> None:
    from app.core.security import generate_workspace_capability

    key_id, secret_hex = await read_isolated_workspace_hmac(admin_url)
    token, expiry, nonce, key_id = generate_workspace_capability(
        workspace_id=workspace_id, secret_hex=secret_hex, key_id=key_id, ttl_seconds=300
    )
    await conn.execute(
        text("""
            SELECT pg_catalog.set_config('app.current_workspace_id', :ws, true),
                   pg_catalog.set_config('app.workspace_capability_token', :token, true),
                   pg_catalog.set_config('app.workspace_token_expiry', :expiry, true),
                   pg_catalog.set_config('app.workspace_token_nonce', :nonce, true),
                   pg_catalog.set_config('app.workspace_key_id', :key_id, true)
        """),
        {"ws": str(workspace_id).lower(), "token": token, "expiry": expiry,
         "nonce": nonce, "key_id": key_id},
    )
