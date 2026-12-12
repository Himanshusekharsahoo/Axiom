import logging
import uuid

from app.worker.tasks import _log_research_execution_diagnostic


def test_worker_completion_persists_report_activity_before_terminal_activity():
    import inspect
    from app.worker import tasks

    source = inspect.getsource(tasks._execute_research_job_bound_async)
    artifact_flush = source.index("await session.flush()")
    report_event = source.index("event_type=ActivityEventType.REPORT_GENERATED")
    completed_event = source.index(
        "event_type=ActivityEventType.RESEARCH_COMPLETED", report_event
    )
    completion_commit = source.index("await session.commit()", completed_event)

    assert artifact_flush < report_event < completed_event < completion_commit


class _DatabaseFailure(Exception):
    sqlstate = "42501"


def test_research_diagnostic_classifies_and_correlates_without_logging_exception_text(caplog):
    job_id = uuid.uuid4()
    event_id = uuid.uuid4()
    task_id = str(uuid.uuid4())
    secret = "signed-capability-secret-value"

    with caplog.at_level(logging.ERROR, logger="app.worker.tasks"):
        _log_research_execution_diagnostic(
            stage="worker_context_establishment",
            job_id=job_id,
            celery_task_id=task_id,
            event_id=event_id,
            generation=4,
            exc=_DatabaseFailure(secret),
            context_established=False,
            claim_mutated=False,
            claim_committed=False,
            failure_persistence="not_started",
        )

    output = caplog.text
    assert str(job_id) in output
    assert task_id in output
    assert str(event_id) in output
    assert "generation=4" in output
    assert "stage=worker_context_establishment" in output
    assert "exception_type=_DatabaseFailure" in output
    assert "sqlstate=42501" in output
    assert "failure_class=authorization_rejected" in output
    assert secret not in output


def test_preclaim_diagnostic_skips_when_capability_missing_without_db_access(caplog):
    import asyncio
    from app.worker import tasks

    job_id = uuid.uuid4()
    task_id = str(uuid.uuid4())
    secret = "raw-error-secret-must-not-log"

    def fail_session_factory():
        raise AssertionError("Must not open DB session or fallback connection without capability")

    with caplog.at_level(logging.ERROR, logger="storm_ai.worker"):
        outcome = asyncio.run(
            tasks._record_research_preclaim_diagnostic(
                session_factory=fail_session_factory,
                job_id=job_id,
                celery_task_id=task_id,
                stage="worker_context_establishment",
                exc=_DatabaseFailure(secret),
            )
        )

    assert outcome == "preclaim_skipped_missing_capability"
    assert secret not in caplog.text


def test_preclaim_diagnostic_handles_db_failure_without_privileged_fallback(monkeypatch, caplog):
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from app.db.session import bind_worker_execution_capability, reset_worker_execution_capability
    from app.worker import tasks

    job_id = uuid.uuid4()
    task_id = str(uuid.uuid4())
    secret_cap = "aaaa" * 16 + "." + "bbbb" * 16
    raw_secret_msg = "sensitive-postgres-detail"

    class FailingSession:
        bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        async def scalar(self, statement, params=None):
            assert "record_research_preclaim_diagnostic" in str(statement)
            raise _DatabaseFailure(raw_secret_msg)

        async def commit(self):
            raise AssertionError("commit should not be called after failure")

    class Factory:
        @asynccontextmanager
        async def session(self):
            yield FailingSession()

        def __call__(self):
            return self.session()

    monkeypatch.setattr(
        "app.db.session.get_session_factory",
        lambda: (_ for _ in ()).throw(AssertionError("Privileged app session fallback forbidden")),
    )
    monkeypatch.setattr(
        "app.db.session.get_dispatcher_session_factory",
        lambda: (_ for _ in ()).throw(AssertionError("Privileged dispatcher session fallback forbidden")),
    )

    token = bind_worker_execution_capability(secret_cap, task_id)
    try:
        with caplog.at_level(logging.ERROR, logger="storm_ai.worker"):
            outcome = asyncio.run(
                tasks._record_research_preclaim_diagnostic(
                    session_factory=Factory(),
                    job_id=job_id,
                    celery_task_id=task_id,
                    stage="worker_context_establishment",
                    exc=RuntimeError("context setup failed"),
                )
            )
    finally:
        reset_worker_execution_capability(token)

    assert outcome == "preclaim_persistence_rejected:42501"
    assert secret_cap not in caplog.text
    assert raw_secret_msg not in caplog.text


def test_preclaim_context_failure_records_diagnostic_without_marking_job_failed(monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from app.db.session import bind_worker_execution_capability, reset_worker_execution_capability
    from app.worker import tasks

    job_id = uuid.uuid4()
    workspace_id = uuid.uuid4()
    task_id = str(uuid.uuid4())
    capability = "cccc" * 16 + "." + "dddd" * 16
    recorded_calls = []

    class FakeSession:
        bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        def __init__(self):
            self.committed = False

        async def scalar(self, statement, params=None):
            sql = str(statement)
            if "record_research_preclaim_diagnostic" in sql:
                recorded_calls.append(params)
                return "recorded"
            raise AssertionError(f"Unexpected scalar query: {sql}")

        async def execute(self, statement, params=None):
            raise AssertionError(f"Must not mutate research_jobs on pre-claim context failure: {statement}")

        async def commit(self):
            self.committed = True

        async def rollback(self):
            pass

    class Factory:
        def __init__(self):
            self.sessions = []

        @asynccontextmanager
        async def session(self):
            s = FakeSession()
            self.sessions.append(s)
            yield s

        def __call__(self):
            return self.session()

    class DummyRedis:
        async def aclose(self):
            pass

    factory = Factory()
    monkeypatch.setattr(tasks, "get_worker_session_factory", lambda: factory)
    monkeypatch.setattr(tasks, "get_async_redis_client", lambda: DummyRedis())
    monkeypatch.setattr(tasks, "get_sync_redis_client", lambda: object())
    monkeypatch.setattr(tasks.settings, "NATIVE_CHECKPOINT_INTEGRATION_ENABLED", False)
    monkeypatch.setattr(tasks.settings, "WORKER_REQUIRE_JOB_CAPABILITY", True)

    async def fail_context(_session, _ws):
        raise _DatabaseFailure("permission denied for establish_worker_execution_context")

    async def fake_is_cancelled(_redis, _job_id):
        return False

    monkeypatch.setattr(tasks, "set_workspace_context", fail_context)
    monkeypatch.setattr(tasks.EventStreamService, "is_cancelled_async", fake_is_cancelled)

    token = bind_worker_execution_capability(capability, task_id)
    try:
        try:
            asyncio.run(tasks._execute_research_job_bound_async(job_id, workspace_id, celery_task_id=task_id))
            raise AssertionError("Expected original context failure to propagate")
        except _DatabaseFailure:
            pass
    finally:
        reset_worker_execution_capability(token)

    assert len(recorded_calls) == 1
    assert recorded_calls[0] == {
        "capability": capability,
        "task_id": task_id,
        "stage": "worker_context_establishment",
        "failure_class": "authorization_rejected",
        "sqlstate": "42501",
    }
    assert factory.sessions[-1].committed is True


def test_claim_rollback_triggers_preclaim_diagnostic_and_ambiguous_commit_preserves_terminal_failure(monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from app.db.session import bind_worker_execution_capability, reset_worker_execution_capability
    from app.engine.native.orchestrator.models import CheckpointCompatibilityError
    from app.worker import tasks

    workspace_id = uuid.uuid4()
    project_id = uuid.uuid4()
    job_id = uuid.uuid4()
    event_id = uuid.uuid4()
    config_id = uuid.uuid4()
    task_id = str(uuid.uuid4())
    capability = "eeee" * 16 + "." + "ffff" * 16
    config_sha = "a" * 64

    def _run_scenario(*, ambiguous_commit_actually_committed: bool):
        recorded_calls = []
        finish_calls = []
        failure_updates = []

        class FakeJob:
            id = job_id
            workspace_id_val = workspace_id
            project_id_val = project_id
            topic = "Ambiguous commit test"
            engine_type = "native"
            requires_document_corpus = False
            attempt_count = 1
            status = "queued"
            celery_task_id = None
            created_at = None

        FakeJob.project_id = project_id
        FakeJob.workspace_id = workspace_id

        class FakeSession:
            bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

            def __init__(self, idx):
                self.idx = idx
                self.rolled_back = False
                self.committed = False

            async def scalar(self, statement, params=None):
                sql = str(statement)
                if "SELECT session_user" in sql:
                    return "storm_worker"
                if "worker_execution_scope" in sql:
                    return {
                        "purpose": "research_job",
                        "workspace_id": str(workspace_id),
                        "project_id": str(project_id),
                        "job_id": str(job_id),
                        "event_id": str(event_id),
                        "task_id": task_id,
                        "generation": 1,
                        "config_id": str(config_id),
                        "config_sha256": config_sha,
                    }
                if "admit_research_execution" in sql:
                    return True
                if "claim_research_job_execution" in sql:
                    return 2
                if "record_research_preclaim_diagnostic" in sql:
                    recorded_calls.append(params)
                    return "recorded"
                if "FROM research_jobs" in sql:
                    if self.idx == 1 and ambiguous_commit_actually_committed:
                        j = FakeJob()
                        j.attempt_count = 2
                        j.status = "running"
                        j.celery_task_id = task_id
                        return j
                    return FakeJob()
                return FakeJob()

            async def execute(self, statement, params=None):
                sql = str(statement)
                if "UPDATE research_jobs" in sql:
                    rowcount = 1 if (self.idx == 1 and ambiguous_commit_actually_committed) else 0
                    failure_updates.append(rowcount)
                    return SimpleNamespace(rowcount=rowcount)
                return SimpleNamespace(scalar_one_or_none=lambda: FakeJob(), scalar_one=lambda: FakeJob())

            async def get(self, model, key):
                return None

            async def commit(self):
                if self.idx == 0:
                    raise _DatabaseFailure("lost connection during COMMIT")
                self.committed = True

            async def rollback(self):
                self.rolled_back = True

        class Factory:
            def __init__(self):
                self.count = 0

            @asynccontextmanager
            async def session(self):
                s = FakeSession(self.count)
                self.count += 1
                yield s

            def __call__(self):
                return self.session()

        class DummyRedis:
            async def aclose(self):
                pass

        async def noop_ctx(_session, _ws):
            return None

        async def noop_scope(*_args, **_kwargs):
            return None

        async def fake_is_cancelled(_redis, _jid):
            return False

        async def fake_load_restoration(*_args, **_kwargs):
            return None

        async def fake_append_activity(*_args, **_kwargs):
            return None

        class FakeAttemptRecorder:
            async def begin(self, **_kwargs):
                return SimpleNamespace(id=uuid.uuid4())

            async def finish(self, **kwargs):
                finish_calls.append(kwargs)
                return SimpleNamespace(id=kwargs["attempt_id"])

        fake_snapshot = SimpleNamespace(
            topic="Ambiguous commit test",
            project_id=project_id,
            engine_type="native",
            provider_profile=SimpleNamespace(model_dump=lambda: tasks._runtime_native_provider_profile()),
            request=SimpleNamespace(is_offline=bool(tasks.settings.STORM_MOCK_ENGINE)),
            source_scope="project_scoped_at_execution",
        )

        monkeypatch.setattr(tasks, "get_worker_session_factory", lambda: Factory())
        monkeypatch.setattr(tasks, "get_async_redis_client", lambda: DummyRedis())
        monkeypatch.setattr(tasks, "get_sync_redis_client", lambda: object())
        monkeypatch.setattr(tasks, "set_workspace_context", noop_ctx)
        monkeypatch.setattr(tasks, "require_worker_execution_scope", noop_scope)
        monkeypatch.setattr(tasks, "_load_trusted_restoration_intent", fake_load_restoration)
        monkeypatch.setattr(tasks, "append_activity_event", fake_append_activity)
        monkeypatch.setattr(tasks, "ExecutionAttemptRecorder", FakeAttemptRecorder)
        monkeypatch.setattr(tasks.EventStreamService, "is_cancelled_async", fake_is_cancelled)
        monkeypatch.setattr(tasks.EventStreamService, "publish_event_async", fake_append_activity)
        monkeypatch.setattr(
            tasks.CheckpointRepository,
            "get_execution_config_record",
            lambda *_a, **_kw: asyncio.sleep(0, result=(SimpleNamespace(id=config_id, config_sha256=config_sha), fake_snapshot)),
        )
        monkeypatch.setattr(tasks.settings, "NATIVE_CHECKPOINT_INTEGRATION_ENABLED", True)
        monkeypatch.setattr(tasks.settings, "NATIVE_CHECKPOINT_RUNTIME_READY", True)
        monkeypatch.setattr(tasks.settings, "WORKER_REQUIRE_JOB_CAPABILITY", True)
        monkeypatch.setattr(tasks.settings, "WORKER_DATABASE_URL", "postgresql+asyncpg://storm_worker:pw@localhost/db")

        token = bind_worker_execution_capability(capability, task_id)
        try:
            try:
                asyncio.run(tasks._execute_research_job_bound_async(job_id, workspace_id, celery_task_id=task_id))
                raise AssertionError("Expected uncertain commit failure to re-raise")
            except _DatabaseFailure:
                pass
        finally:
            reset_worker_execution_capability(token)

        return recorded_calls, finish_calls, failure_updates

    # Subcase A: Claim rolled back -> fenced failure update rejected (rowcount=0) -> pre-claim diagnostic recorded.
    rec_rolled_back, fin_rolled_back, upd_rolled_back = _run_scenario(ambiguous_commit_actually_committed=False)
    assert upd_rolled_back == [0]
    assert fin_rolled_back == []
    assert len(rec_rolled_back) == 1
    assert rec_rolled_back[0]["stage"] == "claim_transaction_commit"
    assert rec_rolled_back[0]["sqlstate"] == "42501"

    # Subcase B: Ambiguous commit actually succeeded in DB -> post-claim terminal failure + attempt finalization runs; no pre-claim diagnostic.
    rec_committed, fin_committed, upd_committed = _run_scenario(ambiguous_commit_actually_committed=True)
    assert upd_committed == [1]
    assert len(fin_committed) == 1
    assert fin_committed[0]["terminal_state"] == "failed"
    assert rec_committed == []


def test_capacity_deferral_does_not_record_preclaim_diagnostic(monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from app.core.exceptions import ResearchExecutionCapacityDeferred
    from app.db.session import bind_worker_execution_capability, reset_worker_execution_capability
    from app.worker import tasks

    job_id = uuid.uuid4()
    workspace_id = uuid.uuid4()
    task_id = str(uuid.uuid4())
    capability = "1111" * 16 + "." + "2222" * 16
    recorded_calls = []

    class FakeSession:
        bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        async def scalar(self, statement, params=None):
            sql = str(statement)
            if "admit_research_execution" in sql:
                return False
            if "record_research_preclaim_diagnostic" in sql:
                recorded_calls.append(params)
                return "recorded"
            return SimpleNamespace(status="queued")

        async def rollback(self):
            pass

    class Factory:
        @asynccontextmanager
        async def session(self):
            yield FakeSession()

        def __call__(self):
            return self.session()

    class DummyRedis:
        async def aclose(self):
            pass

    async def noop_ctx(_session, _ws):
        return None

    async def noop_scope(*_args, **_kwargs):
        return None

    async def fake_is_cancelled(_redis, _jid):
        return False

    monkeypatch.setattr(tasks, "get_worker_session_factory", lambda: Factory())
    monkeypatch.setattr(tasks, "get_async_redis_client", lambda: DummyRedis())
    monkeypatch.setattr(tasks, "get_sync_redis_client", lambda: object())
    monkeypatch.setattr(tasks, "set_workspace_context", noop_ctx)
    monkeypatch.setattr(tasks, "require_worker_execution_scope", noop_scope)
    monkeypatch.setattr(tasks.EventStreamService, "is_cancelled_async", fake_is_cancelled)
    monkeypatch.setattr(tasks.settings, "NATIVE_CHECKPOINT_INTEGRATION_ENABLED", False)
    monkeypatch.setattr(tasks.settings, "WORKER_REQUIRE_JOB_CAPABILITY", True)

    token = bind_worker_execution_capability(capability, task_id)
    try:
        try:
            asyncio.run(tasks._execute_research_job_bound_async(job_id, workspace_id, celery_task_id=task_id))
            raise AssertionError("Expected ResearchExecutionCapacityDeferred")
        except ResearchExecutionCapacityDeferred:
            pass
    finally:
        reset_worker_execution_capability(token)

    assert recorded_calls == []


def test_post_claim_failure_preserves_terminal_handling_without_preclaim_recording(monkeypatch, tmp_path):
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from app.db.session import bind_worker_execution_capability, reset_worker_execution_capability
    from app.worker import tasks

    workspace_id = uuid.uuid4()
    project_id = uuid.uuid4()
    job_id = uuid.uuid4()
    event_id = uuid.uuid4()
    config_id = uuid.uuid4()
    task_id = str(uuid.uuid4())
    capability = "3333" * 16 + "." + "4444" * 16
    config_sha = "b" * 64
    recorded_calls = []
    finish_calls = []
    failure_updates = []
    diagnostic_calls = []

    class FakeJob:
        id = job_id
        workspace_id_val = workspace_id
        project_id_val = project_id
        topic = "Post claim test"
        engine_type = "native"
        requires_document_corpus = False
        attempt_count = 1
        status = "queued"
        celery_task_id = None
        created_at = None

    FakeJob.project_id = project_id
    FakeJob.workspace_id = workspace_id

    class FakeSession:
        bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        async def scalar(self, statement, params=None):
            sql = str(statement)
            if "SELECT session_user" in sql:
                return "storm_worker"
            if "worker_execution_scope" in sql:
                return {
                    "purpose": "research_job",
                    "workspace_id": str(workspace_id),
                    "project_id": str(project_id),
                    "job_id": str(job_id),
                    "event_id": str(event_id),
                    "task_id": task_id,
                    "generation": 1,
                    "config_id": str(config_id),
                    "config_sha256": config_sha,
                }
            if "admit_research_execution" in sql:
                return True
            if "claim_research_job_execution" in sql:
                return 2
            if "record_research_preclaim_diagnostic" in sql:
                recorded_calls.append(params)
                return "recorded"
            j = FakeJob()
            j.attempt_count = 2
            j.status = "running"
            j.celery_task_id = task_id
            return j

        async def execute(self, statement, params=None):
            sql = str(statement)
            if "UPDATE research_jobs" in sql:
                failure_updates.append(1)
                return SimpleNamespace(rowcount=1)
            return SimpleNamespace(scalar_one_or_none=lambda: FakeJob(), scalar_one=lambda: FakeJob())

        async def get(self, model, key):
            return None

        async def commit(self):
            pass

        async def rollback(self):
            pass

    class Factory:
        @asynccontextmanager
        async def session(self):
            yield FakeSession()

        def __call__(self):
            return self.session()

    class DummyRedis:
        async def aclose(self):
            pass

    class FailingOrchestrator:
        async def execute_async(self, request, context):
            raise RuntimeError("orchestrator execution error")

    class FakeAttemptRecorder:
        async def begin(self, **_kwargs):
            return SimpleNamespace(id=uuid.uuid4())

        async def finish(self, **kwargs):
            finish_calls.append(kwargs)
            return SimpleNamespace(id=kwargs["attempt_id"])

    async def noop(*_args, **_kwargs):
        return None

    async def fake_is_cancelled(_redis, _jid):
        return False

    fake_snapshot = SimpleNamespace(
        topic="Post claim test",
        project_id=project_id,
        engine_type="native",
        provider_profile=SimpleNamespace(model_dump=lambda: tasks._runtime_native_provider_profile()),
        request=SimpleNamespace(
            max_perspectives=4,
            budget=tasks.RetrievalBudget(),
            is_offline=bool(tasks.settings.STORM_MOCK_ENGINE),
        ),
        source_scope="project_scoped_at_execution",
    )

    monkeypatch.setattr(tasks, "get_worker_session_factory", lambda: Factory())
    monkeypatch.setattr(tasks, "get_async_redis_client", lambda: DummyRedis())
    monkeypatch.setattr(tasks, "get_sync_redis_client", lambda: object())
    monkeypatch.setattr(tasks, "set_workspace_context", noop)
    monkeypatch.setattr(tasks, "require_worker_execution_scope", noop)
    monkeypatch.setattr(tasks, "_load_trusted_restoration_intent", noop)
    monkeypatch.setattr(tasks, "append_activity_event", noop)
    monkeypatch.setattr(tasks, "ExecutionAttemptRecorder", FakeAttemptRecorder)
    monkeypatch.setattr(
        tasks,
        "_log_research_execution_diagnostic",
        lambda **kwargs: diagnostic_calls.append(kwargs),
    )
    monkeypatch.setattr(tasks, "_build_native_orchestrator", lambda offline: FailingOrchestrator())
    monkeypatch.setattr(tasks.EventStreamService, "is_cancelled_async", fake_is_cancelled)
    monkeypatch.setattr(tasks.EventStreamService, "publish_event_async", noop)
    monkeypatch.setattr(tasks.settings, "RESEARCH_WORKING_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(
        tasks.CheckpointRepository,
        "get_execution_config_record",
        lambda *_a, **_kw: asyncio.sleep(0, result=(SimpleNamespace(id=config_id, config_sha256=config_sha), fake_snapshot)),
    )
    monkeypatch.setattr(tasks.settings, "NATIVE_CHECKPOINT_INTEGRATION_ENABLED", True)
    monkeypatch.setattr(tasks.settings, "NATIVE_CHECKPOINT_RUNTIME_READY", True)
    monkeypatch.setattr(tasks.settings, "WORKER_REQUIRE_JOB_CAPABILITY", True)
    monkeypatch.setattr(tasks.settings, "WORKER_DATABASE_URL", "postgresql+asyncpg://storm_worker:pw@localhost/db")

    token = bind_worker_execution_capability(capability, task_id)
    try:
        asyncio.run(tasks._execute_research_job_bound_async(job_id, workspace_id, celery_task_id=task_id))
    finally:
        reset_worker_execution_capability(token)

    assert failure_updates == [1]
    assert len(finish_calls) == 1
    assert finish_calls[0]["terminal_state"] == "failed"
    assert recorded_calls == []
    assert diagnostic_calls[-1]["stage"] == "research_execution"
    assert diagnostic_calls[-1]["stage"] != "claim_transaction_commit"


def test_deterministic_preclaim_config_incompatibility_still_marks_job_failed(monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from app.db.session import bind_worker_execution_capability, reset_worker_execution_capability
    from app.worker import tasks

    workspace_id = uuid.uuid4()
    project_id = uuid.uuid4()
    job_id = uuid.uuid4()
    event_id = uuid.uuid4()
    config_id = uuid.uuid4()
    task_id = str(uuid.uuid4())
    capability = "5555" * 16 + "." + "6666" * 16
    config_sha = "c" * 64
    recorded_calls = []
    failure_updates = []

    class FakeJob:
        id = job_id
        workspace_id_val = workspace_id
        project_id_val = project_id
        topic = "Incompatible config test"
        engine_type = "native"
        requires_document_corpus = False
        attempt_count = 1
        status = "queued"
        celery_task_id = None
        created_at = None

    FakeJob.project_id = project_id
    FakeJob.workspace_id = workspace_id

    class FakeSession:
        bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        async def scalar(self, statement, params=None):
            sql = str(statement)
            if "SELECT session_user" in sql:
                return "storm_worker"
            if "worker_execution_scope" in sql:
                return {
                    "purpose": "research_job",
                    "workspace_id": str(workspace_id),
                    "project_id": str(project_id),
                    "job_id": str(job_id),
                    "event_id": str(event_id),
                    "task_id": task_id,
                    "generation": 1,
                    "config_id": str(config_id),
                    "config_sha256": config_sha,
                }
            if "record_research_preclaim_diagnostic" in sql:
                recorded_calls.append(params)
                return "recorded"
            return FakeJob()

        async def execute(self, statement, params=None):
            sql = str(statement)
            if "UPDATE research_jobs" in sql:
                failure_updates.append(1)
                return SimpleNamespace(rowcount=1)
            return SimpleNamespace(scalar_one_or_none=lambda: FakeJob(), scalar_one=lambda: FakeJob())

        async def commit(self):
            pass

        async def rollback(self):
            pass

    class Factory:
        @asynccontextmanager
        async def session(self):
            yield FakeSession()

        def __call__(self):
            return self.session()

    class DummyRedis:
        async def aclose(self):
            pass

    async def noop(*_args, **_kwargs):
        return None

    async def fake_is_cancelled(_redis, _jid):
        return False

    monkeypatch.setattr(tasks, "get_worker_session_factory", lambda: Factory())
    monkeypatch.setattr(tasks, "get_async_redis_client", lambda: DummyRedis())
    monkeypatch.setattr(tasks, "get_sync_redis_client", lambda: object())
    monkeypatch.setattr(tasks, "set_workspace_context", noop)
    monkeypatch.setattr(tasks, "require_worker_execution_scope", noop)
    monkeypatch.setattr(tasks, "append_activity_event", noop)
    monkeypatch.setattr(tasks.EventStreamService, "is_cancelled_async", fake_is_cancelled)
    monkeypatch.setattr(tasks.EventStreamService, "publish_event_async", noop)
    monkeypatch.setattr(
        tasks.CheckpointRepository,
        "get_execution_config_record",
        lambda *_a, **_kw: asyncio.sleep(0, result=None),
    )
    monkeypatch.setattr(tasks.settings, "NATIVE_CHECKPOINT_INTEGRATION_ENABLED", True)
    monkeypatch.setattr(tasks.settings, "NATIVE_CHECKPOINT_RUNTIME_READY", True)
    monkeypatch.setattr(tasks.settings, "WORKER_REQUIRE_JOB_CAPABILITY", True)
    monkeypatch.setattr(tasks.settings, "WORKER_DATABASE_URL", "postgresql+asyncpg://storm_worker:pw@localhost/db")

    token = bind_worker_execution_capability(capability, task_id)
    try:
        asyncio.run(tasks._execute_research_job_bound_async(job_id, workspace_id, celery_task_id=task_id))
    finally:
        reset_worker_execution_capability(token)

    assert failure_updates == [1]
    assert recorded_calls == []


