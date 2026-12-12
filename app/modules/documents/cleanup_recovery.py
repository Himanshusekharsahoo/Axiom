"""Operator-controlled, exact-scope recovery for exhausted cleanup obligations."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid

from sqlalchemy import text

from app.core.config import settings
from app.db.session import get_session_factory, set_workspace_context


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Inspect or requeue one exhausted document cleanup operation."
    )
    parser.add_argument("--workspace-id", required=True, type=uuid.UUID)
    parser.add_argument("--operation-id", required=True, type=uuid.UUID)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Read eligibility without durable changes (default intent).")
    mode.add_argument("--execute", action="store_true", help="Request one bounded retry through the outbox/Dispatcher path.")
    parser.add_argument("--additional-attempts", type=int, choices=range(1, 4), default=1)
    return parser


async def run_cleanup_recovery(
    workspace_id: uuid.UUID,
    operation_id: uuid.UUID,
    *,
    execute: bool,
    additional_attempts: int = 1,
) -> dict:
    if execute and not settings.DOCUMENT_CLEANUP_OPERATOR_RECOVERY_ENABLED:
        raise PermissionError("Operator cleanup recovery is disabled by server configuration")
    if settings.WORKER_REQUIRE_JOB_CAPABILITY:
        raise RuntimeError(
            "Run cleanup recovery in a separate operator process with "
            "WORKER_REQUIRE_JOB_CAPABILITY=false and WORKER_ALLOW_LEGACY_WORKSPACE_AUTH=false"
        )
    if settings.WORKER_ALLOW_LEGACY_WORKSPACE_AUTH:
        raise RuntimeError("Legacy worker authorization must remain disabled")
    if not 1 <= additional_attempts <= 3:
        raise ValueError("Recovery is limited to one through three additional attempts")

    session_factory = get_session_factory()
    async with session_factory() as session:
        if session.bind is None or session.bind.dialect.name != "postgresql":
            raise RuntimeError("Document cleanup recovery requires PostgreSQL")
        async with session.begin():
            if not execute:
                await session.execute(text("SET TRANSACTION READ ONLY"))
            identity = (
                await session.execute(text(
                    "SELECT current_user, r.rolsuper, r.rolbypassrls "
                    "FROM pg_catalog.pg_roles r WHERE r.rolname=current_user"
                ))
            ).one_or_none()
            if identity is None or identity[0] != settings.APP_DB_USER or identity[1] or identity[2]:
                raise PermissionError("Cleanup recovery requires the non-privileged application database identity")
            await set_workspace_context(session, workspace_id)
            if execute:
                value = await session.scalar(
                    text("SELECT public.request_document_cleanup_recovery(:workspace_id, :operation_id, :additional_attempts)"),
                    {
                        "workspace_id": workspace_id,
                        "operation_id": operation_id,
                        "additional_attempts": additional_attempts,
                    },
                )
            else:
                value = await session.scalar(
                    text("SELECT public.inspect_document_cleanup_recovery(:workspace_id, :operation_id)"),
                    {"workspace_id": workspace_id, "operation_id": operation_id},
                )
            if isinstance(value, str):
                value = json.loads(value)
            if not isinstance(value, dict):
                raise RuntimeError("Database returned no cleanup recovery result")
            result = value
    return result


async def _main(args: argparse.Namespace) -> int:
    try:
        result = await run_cleanup_recovery(
            args.workspace_id,
            args.operation_id,
            execute=args.execute,
            additional_attempts=args.additional_attempts,
        )
    except Exception as exc:
        print(f"cleanup_recovery_failed: error_type={type(exc).__name__}")
        return 1
    print(json.dumps(result, default=str, sort_keys=True))
    return 0


def main() -> None:
    from app.core.logging import setup_logging

    setup_logging(log_level=settings.LOG_LEVEL)
    sys.exit(asyncio.run(_main(build_parser().parse_args())))


if __name__ == "__main__":
    main()

