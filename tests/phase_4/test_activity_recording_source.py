"""Source-contract checks for transactional Activity event integration."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def _source(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding="utf-8")


def test_approved_event_writers_are_connected_to_authoritative_operations() -> None:
    writers = "\n".join(
        _source(path)
        for path in (
            "app/modules/research/service.py",
            "app/modules/research/resume_service.py",
            "app/modules/projects/service.py",
            "app/modules/documents/service.py",
            "app/modules/workspaces/service.py",
            "app/worker/tasks.py",
        )
    )
    for event_type in (
        "RESEARCH_SUBMITTED", "RESEARCH_STARTED", "RESEARCH_COMPLETED", "RESEARCH_FAILED",
        "RESEARCH_CANCELLATION_REQUESTED", "RESEARCH_CANCELLED", "RESEARCH_RECOVERED",
        "REPORT_GENERATED", "PROJECT_CREATED", "PROJECT_RENAMED",
        "PROJECT_DESCRIPTION_UPDATED", "PROJECT_SOFT_DELETED", "DOCUMENT_UPLOADED",
        "DOCUMENT_PROCESSING_STARTED", "DOCUMENT_INDEXED", "DOCUMENT_PROCESSING_FAILED",
        "DOCUMENT_ATTACHED_TO_PROJECT", "DOCUMENT_DETACHED_FROM_PROJECT",
        "WORKSPACE_CREATED", "WORKSPACE_RENAMED",
    ):
        assert f"ActivityEventType.{event_type}" in writers
    assert "append_activity_event" in writers


def test_replays_and_noop_mutations_are_guarded_before_activity_writes() -> None:
    research = _source("app/modules/research/service.py")
    projects = _source("app/modules/projects/service.py")
    resume = _source("app/modules/research/resume_service.py")
    documents = _source("app/modules/documents/service.py")

    assert research.index("if existing_job is not None:") < research.index("ActivityEventType.RESEARCH_SUBMITTED")
    assert 'changed = job.status != "cancel_requested"' in research
    assert "changed_name =" in projects and "changed_description =" in projects
    assert "if previous is not None:" in resume
    assert "return job, previous.checkpoint_stage" in resume
    assert "inserted_ids = set(" in documents
    assert "if association is None:" in documents


def test_worker_activity_writes_follow_successful_transition_guards() -> None:
    worker = _source("app/worker/tasks.py")
    assert "if not claim_succeeded:" in worker
    assert "if completion_res.rowcount == 0:" in worker
    assert "if failure_res.rowcount == 0:" in worker
    assert "if comp_res.rowcount == 0:" in worker
    assert "Document.parsing_status == \"processing\"" in worker
    assert "await session.commit()" in worker


def test_activity_writer_has_no_independent_commit_or_exception_suppression() -> None:
    domain = _source("app/modules/activity/domain.py")
    append_body = domain.split("async def append_activity_event", 1)[1]
    assert "session.commit(" not in append_body
    assert "except Exception" not in append_body


def test_dispatcher_stale_recovery_uses_restricted_activity_write_path() -> None:
    migration = _source("alembic/versions/0030_persistent_workspace_activity.py")
    closure = _source("alembic/versions/0031_dispatcher_recovery_activity.py")
    stale_recovery = _source("app/services/recovery.py")
    assert "GRANT SELECT, INSERT ON TABLE public.activity_events TO storm_app, storm_worker" in migration
    assert "storm_dispatcher" in migration
    assert "REVOKE ALL PRIVILEGES ON TABLE public.activity_events FROM PUBLIC, storm_app, storm_worker, storm_dispatcher" in migration
    assert "CREATE POLICY activity_events_recovery_insert_policy" in closure
    assert "GRANT INSERT ON TABLE public.activity_events TO storm_dispatcher" not in closure
    assert "INSERT INTO public.activity_events" in closure
    assert "session_user <> 'storm_dispatcher'" in closure
    assert "current_user <> 'storm_schema_owner'" in closure
    assert "research.recovered" in closure and "research.failed" in closure and "research.cancelled" in closure
    assert "_record_sqlite_recovery_activity" in stale_recovery


def test_dispatcher_recovery_activity_is_tied_to_locked_transitions() -> None:
    migration = _source("alembic/versions/0031_dispatcher_recovery_activity.py")
    assert 'down_revision: Union[str, None] = "0030_persistent_workspace_activity"' in migration
    assert "FOR UPDATE SKIP LOCKED" in migration
    assert migration.count("INSERT INTO public.activity_events") == 3
    assert migration.count("IF FOUND THEN") >= 3
    assert "target.updated_at=p_completed_at" in migration
    assert "job.updated_at = activity_events.occurred_at" in migration
    assert "'failure_code':'timeout'" in migration or '"failure_code":"timeout"' in migration
    assert "REVOKE ALL ON FUNCTION public.recover_stale_research_jobs" in migration
    assert "GRANT EXECUTE ON FUNCTION public.recover_stale_research_jobs" in migration
    assert "Downgrade 0031 is intentionally blocked" in migration
    assert "activity_events_recovery_insert_policy" in migration
