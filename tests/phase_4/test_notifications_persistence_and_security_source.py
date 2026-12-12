"""Focused notification source, schema, capability, and security-contract tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import CheckConstraint, ForeignKeyConstraint, UniqueConstraint

from app.core.exceptions import AuthenticationError
from app.core.security import (
    generate_account_authorization_context,
    get_derived_account_context_key,
    get_derived_bootstrap_key,
    get_derived_capability_key,
)
from app.core.worker_capability import WorkerExecutionCapability, WorkerExecutionCapabilityClaims
from app.db.models.notifications import NotificationDeliveryOperation, UserNotification
from app.db.models.outbox import OutboxEvent
from app.db.session import (
    bind_worker_execution_capability,
    reset_worker_execution_capability,
    set_account_context,
)
from app.modules.notifications.domain import (
    NOTIFICATION_ELIGIBLE_EVENT_TYPES,
    NOTIFICATION_OUTBOX_AGGREGATE_TYPE,
    NOTIFICATION_OUTBOX_EVENT_TYPE,
    NotificationDeliveryStatus,
    NotificationFailureCode,
    NotificationSuppressionReason,
    build_notification_outbox_payload,
)
from app.services.outbox_dispatcher import OutboxDispatcherService

ROOT = Path(__file__).resolve().parents[2]
MIGRATION_0034 = ROOT / "alembic" / "versions" / "0034_persistent_notifications.py"
MIGRATION_0035 = ROOT / "alembic" / "versions" / "0035_notification_outbox_delivery.py"
MIGRATION_0039 = ROOT / "alembic" / "versions" / "0039_disable_research_cancellation_notifications.py"


def _notification_claims(**overrides):
    base = {
        "v": 1,
        "aud": "storm_worker",
        "purpose": "notification_delivery",
        "workspace_id": uuid4(),
        "project_id": None,
        "job_id": None,
        "document_id": None,
        "cleanup_operation_id": None,
        "delivery_id": uuid4(),
        "activity_event_id": uuid4(),
        "event_id": uuid4(),
        "generation": 1,
        "origin": "notification_delivery",
        "task_id": uuid4(),
        "iat": 1_700_000_000,
        "exp": 1_700_000_300,
        "nonce": "0123456789abcdef",
        "key_id": "v1",
    }
    base.update(overrides)
    return WorkerExecutionCapabilityClaims.model_validate(base)


def test_user_notification_model_stays_minimal_and_deduplicated():
    table = UserNotification.__table__
    assert set(table.c.keys()) == {"id", "user_id", "activity_event_id", "read_at", "created_at"}
    foreign_keys = [c for c in table.constraints if isinstance(c, ForeignKeyConstraint)]
    targets = {el.target_fullname for fk in foreign_keys for el in fk.elements}
    assert targets == {"users.id", "activity_events.id"}
    assert any(
        isinstance(c, UniqueConstraint) and list(c.columns.keys()) == ["activity_event_id"]
        for c in table.constraints
    )


def test_notification_delivery_model_is_separated_and_enforces_state_invariants():
    table = NotificationDeliveryOperation.__table__
    checks = {
        c.name: str(c.sqltext)
        for c in table.constraints
        if isinstance(c, CheckConstraint)
    }
    assert "ck_notification_delivery_status" in checks
    for state in ("pending", "processing", "retryable", "completed", "suppressed", "exhausted"):
        assert state in checks["ck_notification_delivery_status"]
    assert "ck_notification_delivery_outbox_required" in checks
    assert "ck_notification_delivery_claim" in checks
    assert "ck_notification_delivery_completion" in checks
    assert "ck_notification_delivery_suppression" in checks
    assert "ck_notification_delivery_suppression_reason" in checks
    assert "ck_notification_delivery_failure_code" in checks
    assert "ck_notification_delivery_failure_state" in checks
    assert "ck_notification_delivery_generation" in checks
    assert "user_id" in table.c
    assert "execution_generation" in table.c
    assert "preclaim_recovery_count" in table.c
    assert {c.value for c in NotificationDeliveryStatus} == {
        "pending",
        "processing",
        "retryable",
        "completed",
        "suppressed",
        "exhausted",
    }
    assert {c.value for c in NotificationFailureCode} == {
        "temporary_io",
        "transient_db",
        "capability_error",
        "other",
    }
    assert len(NotificationSuppressionReason) == 7


def test_domain_allowlist_and_minimal_outbox_payload_binding():
    assert NOTIFICATION_ELIGIBLE_EVENT_TYPES == frozenset({
        "research.completed",
        "research.failed",
        "research.cancelled",
        "document.indexed",
        "document.processing_failed",
    })
    assert NOTIFICATION_OUTBOX_EVENT_TYPE == "notification.deliver"
    assert NOTIFICATION_OUTBOX_AGGREGATE_TYPE == "notification_deliveries"
    delivery_id = uuid4()
    assert build_notification_outbox_payload(delivery_id) == {"delivery_id": str(delivery_id)}


def test_account_context_signing_is_domain_separated_and_session_bound():
    secret = "ab" * 32
    assert get_derived_account_context_key(secret) != get_derived_capability_key(secret)
    assert get_derived_account_context_key(secret) != get_derived_bootstrap_key(secret)

    user_id = uuid4()
    session_id = uuid4()
    future_exp = datetime.now(timezone.utc) + timedelta(minutes=2)
    ctx = generate_account_authorization_context(
        user_id=user_id,
        session_id=session_id,
        token_version=3,
        secret_hex=secret,
        key_id="v1",
        ttl_seconds=300,
        max_expiry=future_exp,
    )
    assert ctx["user_id"] == str(user_id)
    assert ctx["session_id"] == str(session_id)
    assert ctx["token_version"] == "3"
    assert len(ctx["nonce"]) == 16
    assert len(ctx["token"]) == 64
    assert int(ctx["expiry"]) <= int(future_exp.timestamp())

    with pytest.raises(AuthenticationError):
        generate_account_authorization_context(
            user_id=user_id,
            session_id=session_id,
            token_version=1,
            secret_hex=secret,
            max_expiry=datetime.now(timezone.utc) - timedelta(seconds=1),
        )
    with pytest.raises(ValueError):
        generate_account_authorization_context(
            user_id=user_id,
            session_id=session_id,
            token_version=0,
            secret_hex=secret,
        )


@pytest.mark.asyncio
async def test_set_account_context_fails_closed_in_worker_mode(monkeypatch):
    fake_session = SimpleNamespace(bind=SimpleNamespace(dialect=SimpleNamespace(name="postgresql")))
    monkeypatch.setattr("app.db.session.settings.WORKER_REQUIRE_JOB_CAPABILITY", True)
    with pytest.raises(PermissionError, match="worker capability mode"):
        await set_account_context(
            fake_session,
            user_id=uuid4(),
            session_id=uuid4(),
            token_version=1,
        )

    monkeypatch.setattr("app.db.session.settings.WORKER_REQUIRE_JOB_CAPABILITY", False)
    monkeypatch.setattr("app.db.session.settings.DATABASE_RLS_HMAC_SECRET", None)
    with pytest.raises(PermissionError, match="signing secret"):
        await set_account_context(
            fake_session,
            user_id=uuid4(),
            session_id=uuid4(),
            token_version=1,
        )


def test_notification_delivery_capability_claims_and_existing_purposes():
    claims = _notification_claims()
    assert claims.purpose == "notification_delivery"
    assert claims.project_id is None
    assert claims.delivery_id is not None
    assert claims.activity_event_id is not None

    with pytest.raises(ValidationError):
        _notification_claims(project_id=uuid4())
    with pytest.raises(ValidationError):
        _notification_claims(delivery_id=None)
    with pytest.raises(ValidationError):
        _notification_claims(activity_event_id=None)
    with pytest.raises(ValidationError):
        _notification_claims(generation=None)
    with pytest.raises(ValidationError):
        _notification_claims(generation=0)
    with pytest.raises(ValidationError):
        _notification_claims(origin="document_cleanup")

    research = WorkerExecutionCapabilityClaims.model_validate({
        "v": 1,
        "aud": "storm_worker",
        "purpose": "research_job",
        "workspace_id": uuid4(),
        "project_id": uuid4(),
        "job_id": uuid4(),
        "document_id": None,
        "event_id": uuid4(),
        "generation": 1,
        "origin": "initial",
        "task_id": uuid4(),
        "iat": 1_700_000_000,
        "exp": 1_700_000_300,
        "nonce": "0123456789abcdef",
        "key_id": "v1",
    })
    assert research.purpose == "research_job" and research.delivery_id is None

    payload_hex = claims.model_dump_json(by_alias=True).encode("utf-8").hex()
    parsed = WorkerExecutionCapability.from_database_ticket(f"{payload_hex}.{'a' * 64}")
    assert parsed.claims.purpose == "notification_delivery"
    assert parsed.claims.delivery_id == claims.delivery_id

    token = bind_worker_execution_capability("ticket", str(uuid4()), purpose="notification_delivery")
    reset_worker_execution_capability(token)


@pytest.mark.asyncio
async def test_outbox_dispatcher_routes_notification_tasks_only_with_capability(monkeypatch):
    from app.services import outbox_dispatcher

    published = []
    monkeypatch.setattr(
        outbox_dispatcher.celery_app,
        "send_task",
        lambda *args, **kwargs: published.append((args, kwargs)),
    )
    with pytest.raises(ValueError, match="requires a task-bound capability"):
        OutboxDispatcherService._send_celery_task(
            "notification_deliveries",
            "notification.deliver",
            uuid4(),
            uuid4(),
        )
    assert not published
    delivery_id, workspace_id = uuid4(), uuid4()
    OutboxDispatcherService._send_celery_task(
        "notification_deliveries",
        "notification.deliver",
        delivery_id,
        workspace_id,
        task_id="task-1",
        execution_capability="opaque-ticket",
    )
    args, kwargs = published[0]
    assert args == ("app.worker.tasks.deliver_notification",)
    assert kwargs["queue"] == "research_jobs"
    assert kwargs["task_id"] == "task-1"
    assert kwargs["kwargs"]["delivery_id"] == str(delivery_id)
    assert kwargs["kwargs"]["workspace_id"] == str(workspace_id)
    assert kwargs["kwargs"]["execution_capability"] == "opaque-ticket"
    assert "[REDACTED]" in kwargs["kwargsrepr"]

    session = AsyncMock()
    session.bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
    monkeypatch.setattr("app.services.outbox_dispatcher.settings.WORKER_REQUIRE_JOB_CAPABILITY", False)
    with pytest.raises(RuntimeError, match="Notification delivery dispatch requires secure Worker capability mode"):
        await OutboxDispatcherService._issue_worker_capability(
            session,
            uuid4(),
            "notification_deliveries",
            "notification.deliver",
            uuid4(),
            uuid4(),
        )


def test_notification_worker_task_uses_scoped_functions_and_never_retries_in_celery():
    source = (ROOT / "app" / "worker" / "tasks.py").read_text(encoding="utf-8")
    task_source = source[source.index('name="app.worker.tasks.deliver_notification"'):]
    assert "max_retries=0" in task_source
    notification_source = source[
        source.index("async def _deliver_notification_async"):
        source.index('@celery_app.task(\n    name="app.worker.tasks.deliver_notification"')
    ]
    assert 'purpose="notification_delivery"' in notification_source
    assert "public.notification_delivery_execution_scope()" in source
    assert "public.claim_notification_delivery_operation(:delivery_id)" in source
    assert "public.complete_notification_delivery_operation(:delivery_id)" in source
    assert "public.fail_notification_delivery_operation(:delivery_id, :failure_code)" in source
    assert "type(exc).__name__" in source
    assert "execution_capability" in source
    claim = source.index("public.claim_notification_delivery_operation(:delivery_id)")
    claim_commit = source.index("await session.commit()", claim)
    completion = source.index("public.complete_notification_delivery_operation(:delivery_id)", claim_commit)
    assert claim < claim_commit < completion
    assert "claim_committed = True" in source[claim_commit:completion]
    assert "if claim_committed:" in source[completion:]


def test_dispatcher_notification_reconciliation_is_bounded_and_isolated():
    source = (ROOT / "app" / "services" / "outbox_dispatcher.py").read_text(encoding="utf-8")
    assert "public.reconcile_notification_delivery_dispatches(:limit, :minimum_age)" in source
    assert "min(100, max(1, settings.OUTBOX_BATCH_SIZE))" in source
    assert "now_monotonic - last_notification_reconciliation >= 30" in source
    assert "Notification delivery reconciliation unavailable (error_type=%s)" in source


def test_research_notification_obligations_require_consumed_transition_and_activity_proofs():
    s35 = MIGRATION_0035.read_text(encoding="utf-8")
    assert "CREATE TABLE private_security.notification_transition_proofs" in s35
    assert "transaction_id bigint NOT NULL" in s35
    assert "UNIQUE (transaction_id, activity_event_id)" in s35
    assert "REVOKE ALL ON TABLE private_security.notification_transition_proofs FROM PUBLIC, storm_app, storm_worker, storm_dispatcher" in s35
    assert "CREATE TRIGGER activity_event_notification_provenance AFTER INSERT ON public.activity_events" in s35
    assert "CREATE TRIGGER research_job_notification_provenance AFTER UPDATE OF status ON public.research_jobs" in s35
    assert "CREATE CONSTRAINT TRIGGER notification_transition_proof_must_be_consumed" in s35
    assert "DEFERRABLE INITIALLY DEFERRED" in s35
    assert "public.worker_execution_scope()" in s35
    assert "scope->>'generation'" in s35
    assert "create_notification_delivery_obligation(proof.activity_event_id, false)" in s35
    assert "REVOKE ALL ON FUNCTION public.create_notification_delivery_obligation(uuid,boolean)" in s35
    assert "GRANT EXECUTE ON FUNCTION public.create_notification_delivery_obligation" not in s35


def test_0039_skips_only_future_research_cancellation_notification_producers():
    s39 = MIGRATION_0039.read_text(encoding="utf-8")
    assert 'revision: str = "0039_disable_research_cancellation_notifications"' in s39
    assert 'down_revision: Union[str, None] = "0038_fix_notification_delivery_sql"' in s39
    upgrade = s39[s39.index("def upgrade") : s39.index("def downgrade")]
    downgrade = s39[s39.index("def downgrade") :]
    assert "WHEN (NEW.event_type <> 'research.cancelled')" in upgrade
    assert "WHEN (NEW.status <> 'cancelled')" in upgrade
    assert upgrade.count("research.cancelled") == 1
    assert upgrade.count("cancelled") == 2
    assert "private_security.capture_notification_research_activity()" in upgrade
    assert "private_security.capture_notification_research_transition()" in upgrade
    assert "DROP TRIGGER activity_event_notification_provenance" in upgrade
    assert "DROP TRIGGER research_job_notification_provenance" in upgrade
    assert "CREATE TRIGGER activity_event_notification_provenance" in upgrade
    assert "CREATE TRIGGER research_job_notification_provenance" in upgrade
    assert "WHEN (" not in downgrade
    assert "research.completed" not in s39 and "research.failed" not in s39
    assert "document.indexed" not in s39 and "document.processing_failed" not in s39
    assert "CREATE FUNCTION" not in s39 and "CREATE OR REPLACE FUNCTION" not in s39
    assert "DELETE FROM" not in upgrade and "UPDATE public." not in upgrade
    assert "validate_activity_event_insert" not in s39

    # Keep the historical API/event contract readable; only future producers change.
    assert "research.cancelled" in (ROOT / "app" / "modules" / "notifications" / "schemas.py").read_text(encoding="utf-8")
    assert "research.cancelled" in (ROOT / "app" / "modules" / "notifications" / "domain.py").read_text(encoding="utf-8")


def test_preclaim_worker_cancellation_still_uses_capability_and_terminal_status_guards():
    migration = (ROOT / "alembic" / "versions" / "0015_secure_worker_checkpoint_writer.py").read_text(encoding="utf-8")
    row_guard_migration = (ROOT / "alembic" / "versions" / "0016_job_scoped_worker_capabilities.py").read_text(encoding="utf-8")
    capability_migration = (ROOT / "alembic" / "versions" / "0036_document_ingestion_execution_fencing.py").read_text(encoding="utf-8")
    worker = (ROOT / "app" / "worker" / "tasks.py").read_text(encoding="utf-8")
    assert "(OLD.status IN ('queued', 'dispatching') AND NEW.status IN ('running', 'cancelled', 'failed'))" in migration
    assert "OLD.status = 'cancel_requested' AND NEW.status IN ('cancelled', 'failed')" in migration
    assert "j.status NOT IN ('queued', 'dispatching')" in (ROOT / "alembic" / "versions" / "0022_finalize_dispatch_authority_and_artifact_publication.py").read_text(encoding="utf-8")
    assert "current_job.status == \"cancel_requested\"" in worker
    assert "event_type=ActivityEventType.RESEARCH_CANCELLED" in worker
    assert "IF c IS NULL OR c->>'purpose' <> 'research_job' THEN RETURN false; END IF;" in row_guard_migration
    assert "IF c->>'purpose' = 'research_job' THEN" in capability_migration
    assert "terminal job execution is not authorized" in capability_migration
    assert "NEW.resource_type='research_job' AND scope->>'purpose'='research_job' AND scope->>'job_id'=NEW.resource_id::text" in capability_migration


def test_migrations_0034_and_0035_enforce_chaining_rls_fencing_and_non_activation():
    s34 = MIGRATION_0034.read_text(encoding="utf-8")
    assert 'revision: str = "0034_persistent_notifications"' in s34
    assert 'down_revision: Union[str, None] = "0033_user_preferences"' in s34
    assert "ALTER TABLE public.user_notifications ENABLE ROW LEVEL SECURITY" in s34
    assert "ALTER TABLE public.user_notifications FORCE ROW LEVEL SECURITY" in s34
    assert "GRANT SELECT ON TABLE public.user_notifications TO storm_app" in s34
    assert "GRANT UPDATE (read_at) ON TABLE public.user_notifications TO storm_app" not in s34
    assert "uq_activity_events_workspace_id" in s34
    assert "uq_user_notifications_binding" in s34
    assert "BEFORE INSERT OR UPDATE ON public.user_notifications" in s34
    assert "activity_events_app_notification_select_policy" in s34
    assert "verified_account_context()" in s34
    assert "guard_user_notification()" in s34
    assert "notification first read_at timestamp is immutable" in s34
    assert "Cannot downgrade 0034 while persistent notifications exist" in s34

    s35 = MIGRATION_0035.read_text(encoding="utf-8")
    assert 'revision: str = "0035_notification_outbox_delivery"' in s35
    assert 'down_revision: Union[str, None] = "0034_persistent_notifications"' in s35
    assert "ALTER TABLE public.notification_delivery_operations ENABLE ROW LEVEL SECURITY" in s35
    assert "ALTER TABLE public.notification_delivery_operations FORCE ROW LEVEL SECURITY" in s35
    assert "create_notification_delivery_obligation" in s35
    assert "issue_notification_delivery_capability" in s35
    assert "establish_notification_delivery_context" in s35
    assert "notification_delivery_execution_scope" in s35
    assert "claim_notification_delivery_operation" in s35
    assert "complete_notification_delivery_operation" in s35
    assert "fail_notification_delivery_operation" in s35
    assert "suppress_notification_delivery_operation" in s35
    assert "reconcile_notification_delivery_dispatches" in s35
    assert "private_security.recover_notification_delivery_operation" in s35
    assert "FROM storm_app, storm_worker, storm_dispatcher" in s35
    assert "fk_notification_delivery_ws_activity" in s35
    assert "uq_notification_delivery_ws_id" in s35
    assert "uq_notification_delivery_activity_event" in s35
    assert "uq_notification_delivery_ws_event" in s35
    assert "ck_outbox_notification_delivery_binding" in s35
    assert "execution_generation = next_generation" in s35
    assert "next_generation := o.execution_generation + 1" in s35
    create_fn = s35[s35.index("CREATE FUNCTION public.create_notification_delivery_obligation"):s35.index("CREATE FUNCTION public.issue_notification_delivery_capability")]
    assert "SECURITY DEFINER" in create_fn
    assert "SET search_path = pg_catalog, public, private_security, pg_temp" in create_fn
    assert "IF current_user <> 'storm_schema_owner' THEN" in create_fn
    assert "OWNER TO storm_schema_owner" in create_fn
    assert "REVOKE ALL ON FUNCTION public.create_notification_delivery_obligation(uuid,boolean) FROM PUBLIC" in create_fn
    assert "FROM storm_app, storm_worker, storm_dispatcher" in create_fn
    assert "GRANT EXECUTE ON FUNCTION public.create_notification_delivery_obligation" not in s35
    assert "user_id, activity_event_id, outbox_event_id" in create_fn
    complete_fn = s35[s35.index("CREATE FUNCTION public.complete_notification_delivery_operation"):s35.index("CREATE FUNCTION public.fail_notification_delivery_operation")]
    assert "v_recipient := o.user_id" in complete_fn
    assert "resolve_notification_recipient(v_event.id)" not in complete_fn
    assert "membership loss must not" in complete_fn
    assert "document failure notifications require confirmed terminal failure" in s35
    assert "Cannot downgrade 0035 while notification delivery obligations are outstanding" in s35


def test_notification_recipient_and_source_bindings_are_database_constraints():
    delivery_fks = [
        c for c in NotificationDeliveryOperation.__table__.constraints
        if isinstance(c, ForeignKeyConstraint)
    ]
    targets = {
        tuple(element.target_fullname for element in fk.elements): fk.ondelete
        for fk in delivery_fks
    }
    assert targets[("users.id",)] == "CASCADE"
    assert ("activity_events.workspace_id", "activity_events.id") in targets
    assert ("outbox_events.workspace_id", "outbox_events.id", "outbox_events.aggregate_id") in targets
    notification_binding = (
        "user_notifications.id",
        "user_notifications.user_id",
        "user_notifications.activity_event_id",
    )
    assert targets[notification_binding] == "CASCADE"
    outbox_constraints = {constraint.name for constraint in OutboxEvent.__table__.constraints}
    assert "uq_outbox_events_ws_id_aggregate" in outbox_constraints
    assert "ck_outbox_notification_delivery_binding" in outbox_constraints

    s35 = MIGRATION_0035.read_text(encoding="utf-8")
    guard = s35[s35.index("CREATE FUNCTION private_security.guard_notification_delivery_operation"):s35.index("CREATE TRIGGER notification_delivery_operation_guard")]
    assert "NEW.user_id" in guard
    assert "NEW.activity_event_id" in guard
    assert "NEW.outbox_event_id" in guard


def test_notification_foundation_contracts_keep_replay_dormant_and_first_read_database_owned():
    s34 = MIGRATION_0034.read_text(encoding="utf-8")
    assert "SET read_at = pg_catalog.clock_timestamp()" in s34
    assert "GRANT UPDATE (read_at)" not in s34
    assert "BEFORE INSERT OR UPDATE ON public.user_notifications" in s34

    s35 = MIGRATION_0035.read_text(encoding="utf-8")
    assert "GRANT EXECUTE ON FUNCTION public.create_notification_delivery_obligation" not in s35
    assert "REVOKE ALL ON FUNCTION public.create_notification_delivery_obligation(uuid,boolean)" in s35
    assert "redispatch_count >= 3" in s35
    assert "NEW.execution_generation = OLD.execution_generation + 1" in s35
    assert "attempt_count = o.attempt_count + 1" in s35
    assert "preclaim_recovery_count = preclaim_recovery_count + 1" in s35
    assert "p_additional_attempts NOT BETWEEN 1 AND 3" in s35
    assert "operator_recovery_count >= 3" in s35
    assert "max_attempts + p_additional_attempts > 10" in s35
    assert "redispatch_count = 0" in s35
    assert "status IN ('pending', 'processing', 'published', 'failed')" in s35
