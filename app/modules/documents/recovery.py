"""Explicit, one-document maintenance entry point for ingestion recovery."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import uuid
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import bindparam, text
from sqlalchemy.exc import DBAPIError, OperationalError, ProgrammingError

from app.core.config import settings
from app.db.session import get_session_factory, set_workspace_context
from app.modules.documents.service import DocumentIngestionRecoveryResult, DocumentService

logger = logging.getLogger("storm_ai.documents.recovery")
REQUIRED_SCHEMA_REVISION = "0025_fence_worker_documents_to_job_corpus"

REQUIRED_RLS_TABLES = (
    "documents",
    "document_chunks",
    "document_project_associations",
    "projects",
    "research_jobs",
    "research_execution_corpora",
    "research_execution_corpus_documents",
    "research_checkpoints",
    "citations",
    "outbox_events",
)

DRY_RUN_READ_TABLES = (
    "documents",
    "document_project_associations",
    "projects",
    "research_jobs",
    "research_execution_corpus_documents",
    "research_checkpoints",
    "citations",
    "outbox_events",
)

EXECUTE_LOCK_TABLES = ("projects", "documents")

REQUIRED_SCHEMA_COLUMNS = (
    ("research_jobs", "requires_document_corpus"),
    ("citations", "document_id"),
    ("document_project_associations", "deleted_at"),
)

# Policies that establish migration 0025 worker-to-corpus fencing and workspace isolation.
REQUIRED_POLICIES = (
    ("documents", "documents_worker_research_select_policy"),
    ("documents", "documents_worker_ingest_policy"),
    ("document_chunks", "document_chunks_worker_research_select_policy"),
    ("document_chunks", "document_chunks_worker_ingest_policy"),
    ("document_project_associations", "document_project_associations_worker_select"),
    ("document_project_associations", "document_project_associations_app_policy"),
    ("research_execution_corpus_documents", "research_execution_corpus_documents_app_policy"),
    ("research_checkpoints", "research_checkpoints_workspace_select"),
)

RETIRED_POLICIES = (
    ("documents", "documents_worker_execution_policy"),
    ("document_chunks", "document_chunks_worker_execution_policy"),
)

REQUIRED_APP_EXECUTE_FUNCTIONS = (
    "current_authorized_workspace_id",
    "capture_research_execution_corpus",
)
REQUIRED_ALL_FUNCTIONS = (
    "current_authorized_workspace_id",
    "worker_document_allowed",
    "capture_research_execution_corpus",
)

_ACTION_HINTS: dict[str, str] = {
    "configuration_error": (
        "Run recovery in a separate process with WORKER_REQUIRE_JOB_CAPABILITY=false "
        "and WORKER_ALLOW_LEGACY_WORKSPACE_AUTH=false against PostgreSQL."
    ),
    "role_validation_error": (
        "Connect using the non-privileged restricted application database role "
        "(without SUPERUSER or BYPASSRLS)."
    ),
    "schema_mismatch": (
        f"Verify PostgreSQL migrations through {REQUIRED_SCHEMA_REVISION} "
        "and forced row-level security policies are applied."
    ),
    "insufficient_privilege": (
        "Verify restricted application role object grants on recovery domain tables "
        "and security functions without granting migration metadata or superuser privileges."
    ),
    "undefined_schema_object": (
        f"Verify PostgreSQL public schema objects match {REQUIRED_SCHEMA_REVISION}."
    ),
    "read_only_violation": (
        "Dry-run enforces SET TRANSACTION READ ONLY and cannot execute write operations."
    ),
    "authentication_error": "Verify configured application database credentials and host authentication.",
    "connection_error": "Verify PostgreSQL connectivity and retry the read-only dry-run.",
    "integrity_conflict": "Inspect concurrent document or outbox state before retrying recovery.",
    "database_programming_error": "Inspect database statement compatibility and schema state for the failing stage.",
    "database_error": "Inspect PostgreSQL database availability and retry.",
    "validation_error": "Review recovery preflight parameters and schema state.",
    "unexpected_error": "Inspect application recovery logs for the failing operation and error type.",
}


class _RecoveryGuardError(RuntimeError):
    def __init__(self, message: str, *, operation: str, category: str) -> None:
        super().__init__(message)
        self.operation = operation
        self.category = category


class _RecoveryPermissionError(PermissionError):
    def __init__(self, message: str, *, operation: str, category: str) -> None:
        super().__init__(message)
        self.operation = operation
        self.category = category


@dataclass(frozen=True)
class RecoveryFailureDiagnostic:
    operation: str
    category: str
    sqlstate: Optional[str]
    error_type: str
    action_hint: str


def _extract_sqlstate(exc: BaseException) -> Optional[str]:
    visited: set[int] = set()
    current: Optional[BaseException] = exc
    while current is not None and id(current) not in visited:
        visited.add(id(current))
        for candidate in (current, getattr(current, "orig", None)):
            if candidate is None:
                continue
            for attr in ("sqlstate", "pgcode"):
                value = getattr(candidate, attr, None)
                if isinstance(value, str) and len(value) == 5 and value.isalnum():
                    return value.upper()
        current = getattr(current, "__cause__", None) or getattr(current, "__context__", None)
    return None


def _classify_failure_category(
    exc: BaseException,
    sqlstate: Optional[str],
    operation: str,
) -> str:
    explicit_category = getattr(exc, "category", None)
    if isinstance(explicit_category, str) and explicit_category:
        return explicit_category

    if sqlstate == "42501":
        return "insufficient_privilege"
    if sqlstate in {"42P01", "42703", "42883"}:
        return "undefined_schema_object"
    if sqlstate == "25006":
        return "read_only_violation"
    if sqlstate in {"28000", "28P01"}:
        return "authentication_error"
    if sqlstate and sqlstate.startswith("08"):
        return "connection_error"
    if sqlstate and sqlstate.startswith("23"):
        return "integrity_conflict"
    if sqlstate and sqlstate.startswith("42"):
        return "database_programming_error"

    if isinstance(exc, PermissionError):
        return "insufficient_privilege"
    if isinstance(exc, ProgrammingError):
        return "database_programming_error"
    if isinstance(exc, OperationalError):
        return "connection_error"
    if isinstance(exc, DBAPIError):
        return "database_error"
    if isinstance(exc, (ConnectionError, TimeoutError, OSError)):
        return "connection_error"
    if isinstance(exc, RuntimeError):
        return "configuration_error" if operation == "configuration_validation" else "validation_error"
    return "unexpected_error"


def _build_failure_diagnostic(
    exc: BaseException,
    *,
    default_operation: str,
) -> RecoveryFailureDiagnostic:
    operation = getattr(exc, "operation", None)
    if not isinstance(operation, str) or not operation:
        operation = default_operation or "unknown"
    sqlstate = _extract_sqlstate(exc)
    category = _classify_failure_category(exc, sqlstate, operation)
    action_hint = _ACTION_HINTS.get(category, _ACTION_HINTS["unexpected_error"])
    return RecoveryFailureDiagnostic(
        operation=operation,
        category=category,
        sqlstate=sqlstate,
        error_type=type(exc).__name__,
        action_hint=action_hint,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Assess or enqueue ingestion recovery for exactly one workspace document."
    )
    parser.add_argument("--workspace-id", required=True, type=uuid.UUID)
    parser.add_argument("--document-id", required=True, type=uuid.UUID)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Perform a read-only eligibility check.")
    mode.add_argument("--execute", action="store_true", help="Create one transactional document.ingest outbox event.")
    return parser


def _set_stage(stage_state: Optional[dict[str, str]], operation: str) -> None:
    if stage_state is not None:
        stage_state["operation"] = operation


async def _validate_schema_contract(
    session,
    *,
    read_only: bool,
    stage_state: Optional[dict[str, str]] = None,
) -> None:
    """Validate schema, forced RLS, 0025 fencing policies, and runtime role privileges via pg_catalog."""
    _set_stage(stage_state, "schema_contract_validation")
    table_rows = (
        await session.execute(
            text(
                "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity, "
                "pg_catalog.has_table_privilege(current_user, c.oid, 'SELECT'), "
                "pg_catalog.has_table_privilege(current_user, c.oid, 'INSERT'), "
                "pg_catalog.has_table_privilege(current_user, c.oid, 'UPDATE'), "
                "pg_catalog.has_any_column_privilege(current_user, c.oid, 'UPDATE') "
                "FROM pg_catalog.pg_class AS c "
                "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') "
                "AND c.relname IN :table_names"
            ).bindparams(bindparam("table_names", expanding=True)),
            {"table_names": list(REQUIRED_RLS_TABLES)},
        )
    ).all()

    tables_by_name = {row[0]: row for row in table_rows}
    missing_tables = [name for name in REQUIRED_RLS_TABLES if name not in tables_by_name]
    if missing_tables:
        raise _RecoveryGuardError(
            "Database schema is missing required recovery tables",
            operation="schema_contract_validation",
            category="schema_mismatch",
        )

    unprotected_rls = [
        name for name in REQUIRED_RLS_TABLES
        if not (bool(tables_by_name[name][1]) and bool(tables_by_name[name][2]))
    ]
    if unprotected_rls:
        raise _RecoveryGuardError(
            "Required row-level security enforcement is not active on recovery tables",
            operation="schema_contract_validation",
            category="schema_mismatch",
        )

    column_rows = (
        await session.execute(
            text(
                "SELECT c.relname, a.attname "
                "FROM pg_catalog.pg_attribute AS a "
                "JOIN pg_catalog.pg_class AS c ON c.oid = a.attrelid "
                "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND a.attnum > 0 AND NOT a.attisdropped "
                "AND c.relname IN :table_names"
            ).bindparams(bindparam("table_names", expanding=True)),
            {"table_names": sorted({tbl for tbl, _col in REQUIRED_SCHEMA_COLUMNS})},
        )
    ).all()
    present_columns = {(row[0], row[1]) for row in column_rows}
    if any(pair not in present_columns for pair in REQUIRED_SCHEMA_COLUMNS):
        raise _RecoveryGuardError(
            "Database schema columns do not match the document recovery contract",
            operation="schema_contract_validation",
            category="schema_mismatch",
        )

    policy_tables = sorted({tbl for tbl, _pol in REQUIRED_POLICIES + RETIRED_POLICIES})
    policy_rows = (
        await session.execute(
            text(
                "SELECT c.relname, p.polname "
                "FROM pg_catalog.pg_policy AS p "
                "JOIN pg_catalog.pg_class AS c ON c.oid = p.polrelid "
                "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relname IN :table_names"
            ).bindparams(bindparam("table_names", expanding=True)),
            {"table_names": policy_tables},
        )
    ).all()
    present_policies = {(row[0], row[1]) for row in policy_rows}
    if any(pair not in present_policies for pair in REQUIRED_POLICIES):
        raise _RecoveryGuardError(
            "Database RLS policies do not match the 0025 document recovery contract",
            operation="schema_contract_validation",
            category="schema_mismatch",
        )
    if any(pair in present_policies for pair in RETIRED_POLICIES):
        raise _RecoveryGuardError(
            "Pre-0025 worker authorization policies remain present",
            operation="schema_contract_validation",
            category="schema_mismatch",
        )

    function_rows = (
        await session.execute(
            text(
                "SELECT p.proname, p.prosecdef, "
                "pg_catalog.has_function_privilege(current_user, p.oid, 'EXECUTE') "
                "FROM pg_catalog.pg_proc AS p "
                "JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'public' AND p.proname IN :function_names"
            ).bindparams(bindparam("function_names", expanding=True)),
            {"function_names": list(REQUIRED_ALL_FUNCTIONS)},
        )
    ).all()
    functions_by_name = {row[0]: row for row in function_rows}
    if any(
        fn not in functions_by_name or not bool(functions_by_name[fn][1])
        for fn in REQUIRED_ALL_FUNCTIONS
    ):
        raise _RecoveryGuardError(
            "Required PostgreSQL security functions are missing for the recovery contract",
            operation="schema_contract_validation",
            category="schema_mismatch",
        )

    _set_stage(stage_state, "table_privilege_validation")
    if any(not bool(tables_by_name[tbl][3]) for tbl in DRY_RUN_READ_TABLES):
        raise _RecoveryPermissionError(
            "Application database role lacks required SELECT privilege on recovery tables",
            operation="table_privilege_validation",
            category="insufficient_privilege",
        )
    if any(not bool(functions_by_name[fn][2]) for fn in REQUIRED_APP_EXECUTE_FUNCTIONS):
        raise _RecoveryPermissionError(
            "Application database role lacks required EXECUTE privilege on workspace security functions",
            operation="table_privilege_validation",
            category="insufficient_privilege",
        )
    if not read_only:
        if any(
            not (bool(tables_by_name[tbl][5]) or bool(tables_by_name[tbl][6]))
            for tbl in EXECUTE_LOCK_TABLES
        ):
            raise _RecoveryPermissionError(
                "Application database role lacks required UPDATE privilege for execution row locking",
                operation="table_privilege_validation",
                category="insufficient_privilege",
            )
        if not bool(tables_by_name["outbox_events"][4]):
            raise _RecoveryPermissionError(
                "Application database role lacks required INSERT privilege on outbox_events",
                operation="table_privilege_validation",
                category="insufficient_privilege",
            )


async def _validate_database_session(
    session,
    *,
    read_only: bool,
    stage_state: Optional[dict[str, str]] = None,
) -> None:
    _set_stage(stage_state, "dialect_validation")
    bind = session.bind
    if bind is None or bind.dialect.name != "postgresql":
        raise _RecoveryGuardError(
            "Document recovery requires PostgreSQL and its row-level security policies",
            operation="dialect_validation",
            category="configuration_error",
        )
    if read_only:
        _set_stage(stage_state, "set_read_only_transaction")
        await session.execute(text("SET TRANSACTION READ ONLY"))

    _set_stage(stage_state, "role_identity_validation")
    identity = (await session.execute(text(
        "SELECT current_user, r.rolsuper, r.rolbypassrls "
        "FROM pg_catalog.pg_roles AS r WHERE r.rolname = current_user"
    ))).one_or_none()
    if identity is None or identity[0] != settings.APP_DB_USER or identity[1] or identity[2]:
        raise _RecoveryPermissionError(
            "Document recovery requires the non-privileged application database role",
            operation="role_identity_validation",
            category="role_validation_error",
        )

    await _validate_schema_contract(session, read_only=read_only, stage_state=stage_state)


async def run_recovery(
    workspace_id: uuid.UUID,
    document_id: uuid.UUID,
    *,
    execute: bool,
    _stage_state: Optional[dict[str, str]] = None,
) -> DocumentIngestionRecoveryResult:
    _set_stage(_stage_state, "configuration_validation")
    if settings.WORKER_REQUIRE_JOB_CAPABILITY:
        raise _RecoveryGuardError(
            "Run this maintenance command in a separate process with WORKER_REQUIRE_JOB_CAPABILITY=false; "
            "this does not enable legacy worker authorization",
            operation="configuration_validation",
            category="configuration_error",
        )
    if settings.WORKER_ALLOW_LEGACY_WORKSPACE_AUTH:
        raise _RecoveryGuardError(
            "Legacy workspace authorization must remain disabled",
            operation="configuration_validation",
            category="configuration_error",
        )

    _set_stage(_stage_state, "database_session_init")
    session_factory = get_session_factory()
    async with session_factory() as session:
        async with session.begin():
            await _validate_database_session(
                session,
                read_only=not execute,
                stage_state=_stage_state,
            )
            _set_stage(_stage_state, "workspace_rls_context")
            await set_workspace_context(session, workspace_id)
            _set_stage(_stage_state, "recovery_eligibility_and_enqueue")
            result = await DocumentService.recover_document_ingestion(
                session,
                workspace_id,
                document_id,
                execute=execute,
            )
            _set_stage(_stage_state, "transaction_commit")
    return result


async def _main(args: argparse.Namespace) -> int:
    stage_state = {"operation": "startup"}
    try:
        result = await run_recovery(
            args.workspace_id,
            args.document_id,
            execute=args.execute,
            _stage_state=stage_state,
        )
    except Exception as exc:
        diag = _build_failure_diagnostic(exc, default_operation=stage_state["operation"])
        logger.error(
            "Document recovery failed (workspace_id=%s document_id=%s operation=%s category=%s sqlstate=%s error_type=%s)",
            args.workspace_id,
            args.document_id,
            diag.operation,
            diag.category,
            diag.sqlstate or "none",
            diag.error_type,
        )
        sqlstate_part = f" sqlstate={diag.sqlstate}" if diag.sqlstate else ""
        print(
            f"recovery_failed: operation={diag.operation} category={diag.category}"
            f"{sqlstate_part} error_type={diag.error_type} action={diag.action_hint}"
        )
        return 1

    if result.outbox_event_id:
        logger.info(
            "Document recovery outcome=%s workspace_id=%s document_id=%s outbox_event_id=%s",
            result.outcome,
            args.workspace_id,
            args.document_id,
            result.outbox_event_id,
        )
    else:
        logger.info(
            "Document recovery outcome=%s workspace_id=%s document_id=%s",
            result.outcome,
            args.workspace_id,
            args.document_id,
        )
    print(f"{result.outcome}: {result.message}")
    return 0 if result.outcome in {"eligible", "event_created"} else 2


def main() -> None:
    from app.core.logging import setup_logging

    setup_logging(log_level=settings.LOG_LEVEL)
    args = build_parser().parse_args()
    sys.exit(asyncio.run(_main(args)))


if __name__ == "__main__":
    main()
