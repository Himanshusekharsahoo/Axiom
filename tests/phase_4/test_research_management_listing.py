"""Focused source regressions for the additive All Research listing contract."""

from datetime import datetime, timedelta, timezone
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.research import ResearchJob
from app.db.models.research_execution import ResearchExecutionConfig
from app.db.models.workspaces import WorkspaceMember
from app.modules.research.service import _build_native_execution_snapshot


def _job(user, workspace, project, *, key, topic, status="queued", engine="native", created_at=None, article=None):
    values = dict(
        workspace_id=workspace.id,
        project_id=project.id,
        created_by_user_id=user.id,
        idempotency_key=key,
        topic=topic,
        engine_type=engine,
        status=status,
        polished_article=article,
        completed_at=created_at if status == "completed" else None,
    )
    if created_at is not None:
        values["created_at"] = created_at
    return ResearchJob(**values)


@pytest.mark.asyncio
async def test_management_listing_filters_orders_and_keeps_summary_scope(
    client: AsyncClient, db_session: AsyncSession, create_user_helper,
    create_workspace_and_project_helper, auth_headers_helper,
):
    user = await create_user_helper(email="management-list@example.com")
    workspace, project = await create_workspace_and_project_helper(user)
    now = datetime.now(timezone.utc)
    db_session.add_all([
        _job(user, workspace, project, key="older-complete", topic="Literature Review", status="completed", created_at=now - timedelta(days=1), article="# Report"),
        _job(user, workspace, project, key="newer-running", topic="Comparative Systems", status="running", created_at=now),
    ])
    await db_session.commit()

    response = await client.post(
        f"/api/v1/workspaces/{workspace.id}/research/listing",
        json={"search": "literature", "sort": "oldest", "skip": 0, "limit": 1},
        headers=await auth_headers_helper(user),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert body["has_more"] is False
    assert body["items"][0]["topic_label"] == "Literature Review"
    assert body["items"][0]["report_available"] is True
    assert body["items"][0]["completed_at"] is not None
    assert "polished_article" not in body["items"][0]
    assert body["summary"] == {"inquiries": 2, "completed": 1, "active": 1, "failed_or_cancelled": 0}


@pytest.mark.asyncio
async def test_management_listing_treats_search_wildcards_literally_and_normalizes_legacy_engines(
    client: AsyncClient, db_session: AsyncSession, create_user_helper,
    create_workspace_and_project_helper, auth_headers_helper,
):
    user = await create_user_helper(email="management-wildcard@example.com")
    workspace, project = await create_workspace_and_project_helper(user)
    db_session.add_all([
        _job(user, workspace, project, key="literal-percent", topic="100% reliable systems", engine="co_storm"),
        _job(user, workspace, project, key="other-percent", topic="100 percent reliable systems", engine="storm"),
    ])
    await db_session.commit()

    response = await client.post(
        f"/api/v1/workspaces/{workspace.id}/research/listing",
        json={"search": "%", "engine_family": "costorm"},
        headers=await auth_headers_helper(user),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert body["items"][0]["engine_family"] == "costorm"


@pytest.mark.asyncio
async def test_management_listing_rejects_foreign_project_and_invalid_filters(
    client: AsyncClient, create_user_helper, create_workspace_and_project_helper, auth_headers_helper,
):
    first = await create_user_helper(email="management-scope-a@example.com")
    second = await create_user_helper(email="management-scope-b@example.com")
    first_workspace, _ = await create_workspace_and_project_helper(first)
    _, foreign_project = await create_workspace_and_project_helper(second)

    foreign = await client.post(
        f"/api/v1/workspaces/{first_workspace.id}/research/listing",
        json={"project_id": str(foreign_project.id)},
        headers=await auth_headers_helper(first),
    )
    invalid = await client.post(
        f"/api/v1/workspaces/{first_workspace.id}/research/listing",
        json={"status": "invented"},
        headers=await auth_headers_helper(first),
    )
    assert foreign.status_code == 404
    assert invalid.status_code == 422


@pytest.mark.asyncio
async def test_existing_research_list_remains_array_contract(
    client: AsyncClient, db_session: AsyncSession, create_user_helper,
    create_workspace_and_project_helper, auth_headers_helper,
):
    user = await create_user_helper(email="management-compat@example.com")
    workspace, project = await create_workspace_and_project_helper(user)
    db_session.add(_job(user, workspace, project, key="legacy-array", topic="Existing consumer"))
    await db_session.commit()

    response = await client.get(
        f"/api/v1/workspaces/{workspace.id}/research?skip=0&limit=50",
        headers=await auth_headers_helper(user),
    )
    assert response.status_code == 200
    assert isinstance(response.json(), list)
    assert response.json()[0]["topic"] == "Existing consumer"


@pytest.mark.asyncio
async def test_management_listing_paginates_exact_boundary_and_counts_cancel_requested_as_active(
    client: AsyncClient, db_session: AsyncSession, create_user_helper,
    create_workspace_and_project_helper, auth_headers_helper,
):
    user = await create_user_helper(email="management-pages@example.com")
    workspace, project = await create_workspace_and_project_helper(user)
    now = datetime.now(timezone.utc)
    for index, state in enumerate(("cancel_requested", "completed", "failed")):
        job = _job(user, workspace, project, key=f"page-{index}", topic=f"Page inquiry {index}", status=state, created_at=now - timedelta(minutes=index), article="# report" if index == 1 else None)
        if state == "completed":
            job.draft_article = "Draft report only"
        db_session.add(job)
    await db_session.commit()
    headers = await auth_headers_helper(user)
    base = f"/api/v1/workspaces/{workspace.id}/research/listing"

    first = await client.post(base, json={"limit": 1, "sort": "newest"}, headers=headers)
    second = await client.post(base, json={"limit": 1, "skip": 1, "sort": "newest"}, headers=headers)
    past_end = await client.post(base, json={"limit": 1, "skip": 3}, headers=headers)
    assert first.status_code == second.status_code == past_end.status_code == 200
    assert first.json()["total"] == 3
    assert first.json()["has_more"] is True
    assert second.json()["has_more"] is True
    assert past_end.json()["items"] == []
    assert past_end.json()["has_more"] is False
    assert first.json()["summary"]["active"] == 1
    completed = await client.post(base, json={"status": "completed"}, headers=headers)
    assert completed.json()["items"][0]["report_available"] is True
    assert completed.json()["items"][0]["has_draft_report"] is True


@pytest.mark.asyncio
async def test_management_search_matches_records_beyond_first_page_and_bounds_input(
    client: AsyncClient, db_session: AsyncSession, create_user_helper,
    create_workspace_and_project_helper, auth_headers_helper,
):
    user = await create_user_helper(email="management-full-search@example.com")
    workspace, project = await create_workspace_and_project_helper(user)
    now = datetime.now(timezone.utc)
    rows = [
        _job(user, workspace, project, key=f"bulk-{index}", topic=f"Ordinary inquiry {index}", created_at=now - timedelta(minutes=index))
        for index in range(55)
    ]
    rows.append(_job(user, workspace, project, key="older-match", topic="Find this distant Needle", created_at=now - timedelta(days=10)))
    db_session.add_all(rows)
    await db_session.commit()

    url = f"/api/v1/workspaces/{workspace.id}/research/listing"
    result = await client.post(url, json={"search": "needle", "limit": 5}, headers=await auth_headers_helper(user))
    too_long = await client.post(url, json={"search": "x" * 201}, headers=await auth_headers_helper(user))
    assert result.status_code == 200
    assert result.json()["total"] == 1
    assert result.json()["items"][0]["topic_label"] == "Find this distant Needle"
    assert too_long.status_code == 422


@pytest.mark.asyncio
async def test_management_listing_sorts_across_dataset_and_uses_deterministic_tie_breaking(
    client: AsyncClient, db_session: AsyncSession, create_user_helper,
    create_workspace_and_project_helper, auth_headers_helper,
):
    user = await create_user_helper(email="management-sort@example.com")
    workspace, project = await create_workspace_and_project_helper(user)
    now = datetime.now(timezone.utc)
    older_id = uuid.UUID("00000000-0000-4000-8000-000000000001")
    newer_id = uuid.UUID("00000000-0000-4000-8000-000000000002")
    older = _job(user, workspace, project, key="sort-older", topic="Older record", created_at=now - timedelta(days=1))
    tied_a = _job(user, workspace, project, key="sort-tie-a", topic="Tie A", created_at=now)
    tied_b = _job(user, workspace, project, key="sort-tie-b", topic="Tie B", created_at=now)
    older.id, tied_a.id, tied_b.id = older_id, newer_id, uuid.UUID("00000000-0000-4000-8000-000000000003")
    db_session.add_all([older, tied_a, tied_b])
    await db_session.commit()

    url = f"/api/v1/workspaces/{workspace.id}/research/listing"
    newest = await client.post(url, json={"sort": "newest"}, headers=await auth_headers_helper(user))
    oldest = await client.post(url, json={"sort": "oldest"}, headers=await auth_headers_helper(user))
    assert newest.status_code == oldest.status_code == 200
    assert [item["id"] for item in newest.json()["items"][:2]] == [str(newer_id), str(tied_b.id)]
    assert oldest.json()["items"][0]["id"] == str(older_id)


@pytest.mark.asyncio
async def test_management_listing_hides_unavailable_project_metadata(
    client: AsyncClient, db_session: AsyncSession, create_user_helper,
    create_workspace_and_project_helper, auth_headers_helper,
):
    user = await create_user_helper(email="management-project-hidden@example.com")
    workspace, project = await create_workspace_and_project_helper(user)
    job = _job(user, workspace, project, key="historical-project", topic="Historical inquiry")
    db_session.add(job)
    project.deleted_at = datetime.now(timezone.utc)
    await db_session.commit()

    response = await client.post(
        f"/api/v1/workspaces/{workspace.id}/research/listing",
        json={},
        headers=await auth_headers_helper(user),
    )
    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["project_available"] is False
    assert item["project_name"] is None


@pytest.mark.asyncio
async def test_management_listing_requires_membership_and_never_returns_other_workspace_rows(
    client: AsyncClient, db_session: AsyncSession, create_user_helper,
    create_workspace_and_project_helper, auth_headers_helper,
):
    first_user = await create_user_helper(email="management-isolation-a@example.com")
    second_user = await create_user_helper(email="management-isolation-b@example.com")
    first_workspace, _ = await create_workspace_and_project_helper(first_user)
    second_workspace, second_project = await create_workspace_and_project_helper(second_user)
    db_session.add(_job(second_user, second_workspace, second_project, key="isolated-row", topic="Private workspace inquiry"))
    await db_session.commit()
    url = f"/api/v1/workspaces/{first_workspace.id}/research/listing"

    anonymous = await client.post(url, json={})
    scoped = await client.post(url, json={}, headers=await auth_headers_helper(first_user))
    assert anonymous.status_code == 401
    assert scoped.status_code == 200
    assert scoped.json()["items"] == []
    assert scoped.json()["summary"]["inquiries"] == 0


@pytest.mark.asyncio
async def test_research_detail_execution_parameters_recovery_and_isolation(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    owner = await create_user_helper(email="edit-api-owner@example.com")
    viewer = await create_user_helper(email="edit-api-viewer@example.com")
    outsider = await create_user_helper(email="edit-api-outsider@example.com")
    workspace, project = await create_workspace_and_project_helper(owner)
    db_session.add(
        WorkspaceMember(
            id=uuid.uuid4(),
            workspace_id=workspace.id,
            user_id=viewer.id,
            role="viewer",
            is_active=True,
        )
    )
    await db_session.commit()

    owner_headers = await auth_headers_helper(owner)
    viewer_headers = await auth_headers_helper(viewer)
    outsider_headers = await auth_headers_helper(outsider)

    # 1. Exact recoverable native parameters (20 in 3..30, 6 in {2,3,5,6,7,8})
    exact_job = _job(owner, workspace, project, key="exact-cfg", topic="Exact Config Topic", status="completed", engine="native")
    db_session.add(exact_job)
    await db_session.flush()
    exact_snap = _build_native_execution_snapshot(
        workspace_id=workspace.id,
        project_id=project.id,
        job_id=exact_job.id,
        topic=exact_job.topic,
        parameters={"max_search_results": 20, "max_perspective_count": 6},
    )
    db_session.add(
        ResearchExecutionConfig(
            workspace_id=workspace.id,
            research_job_id=exact_job.id,
            schema_version=exact_snap.schema_version,
            engine_type=exact_snap.engine_type,
            config_json=exact_snap.model_dump(mode="json"),
            config_sha256=exact_snap.config_sha256,
        )
    )

    # 2. Ambiguous / clamped / default values must fall back to null (perspectives=1,4,9,10; budget=(20,15) or >30)
    ambiguous_job = _job(owner, workspace, project, key="ambig-cfg", topic="Ambiguous Config Topic", status="completed", engine="native")
    db_session.add(ambiguous_job)
    await db_session.flush()
    ambig_snap = _build_native_execution_snapshot(
        workspace_id=workspace.id,
        project_id=project.id,
        job_id=ambiguous_job.id,
        topic=ambiguous_job.topic,
        parameters={"max_search_results": 50, "max_perspective_count": 4},
    )
    db_session.add(
        ResearchExecutionConfig(
            workspace_id=workspace.id,
            research_job_id=ambiguous_job.id,
            schema_version=ambig_snap.schema_version,
            engine_type=ambig_snap.engine_type,
            config_json=ambig_snap.model_dump(mode="json"),
            config_sha256=ambig_snap.config_sha256,
        )
    )

    # 3. A valid digest for the wrong topic degrades safely to execution_parameters=None.
    tampered_job = _job(owner, workspace, project, key="tamper-cfg", topic="Tampered Config Topic", status="failed", engine="native")
    db_session.add(tampered_job)
    await db_session.flush()
    tampered_snap = _build_native_execution_snapshot(
        workspace_id=workspace.id,
        project_id=project.id,
        job_id=tampered_job.id,
        topic="Different Topic",
        parameters={"max_search_results": 12, "max_perspective_count": 5},
    )
    db_session.add(
        ResearchExecutionConfig(
            workspace_id=workspace.id,
            research_job_id=tampered_job.id,
            schema_version=tampered_snap.schema_version,
            engine_type=tampered_snap.engine_type,
            config_json=tampered_snap.model_dump(mode="json"),
            config_sha256=tampered_snap.config_sha256,
        )
    )

    # A separate row carries an actually corrupted digest, distinct from the topic mismatch above.
    digest_job = _job(owner, workspace, project, key="digest-cfg", topic="Corrupt Digest Topic", status="completed", engine="native")
    db_session.add(digest_job)
    await db_session.flush()
    digest_snap = _build_native_execution_snapshot(
        workspace_id=workspace.id,
        project_id=project.id,
        job_id=digest_job.id,
        topic=digest_job.topic,
        parameters={"max_search_results": 14, "max_perspective_count": 5},
    )
    wrong_digest = "0" * 64 if digest_snap.config_sha256 != "0" * 64 else "1" * 64
    db_session.add(
        ResearchExecutionConfig(
            workspace_id=workspace.id,
            research_job_id=digest_job.id,
            schema_version=digest_snap.schema_version,
            engine_type=digest_snap.engine_type,
            config_json=digest_snap.model_dump(mode="json"),
            config_sha256=wrong_digest,
        )
    )

    # 4. Missing config & legacy engine return execution_parameters=None
    missing_cfg_job = _job(owner, workspace, project, key="no-cfg", topic="No Config Topic", status="cancelled", engine="native")
    legacy_job = _job(owner, workspace, project, key="legacy-cfg", topic="Legacy Topic", status="completed", engine="storm")
    db_session.add_all([missing_cfg_job, legacy_job])
    await db_session.commit()

    res_exact = await client.get(f"/api/v1/workspaces/{workspace.id}/research/{exact_job.id}", headers=owner_headers)
    assert res_exact.status_code == 200
    assert res_exact.json()["execution_parameters"] == {"max_search_results": 20, "max_perspective_count": 6}

    res_viewer = await client.get(f"/api/v1/workspaces/{workspace.id}/research/{exact_job.id}", headers=viewer_headers)
    assert res_viewer.status_code == 200
    assert res_viewer.json()["execution_parameters"] is None

    res_outsider = await client.get(f"/api/v1/workspaces/{workspace.id}/research/{exact_job.id}", headers=outsider_headers)
    assert res_outsider.status_code in (403, 404)

    res_ambig = await client.get(f"/api/v1/workspaces/{workspace.id}/research/{ambiguous_job.id}", headers=owner_headers)
    assert res_ambig.status_code == 200
    assert res_ambig.json()["execution_parameters"] == {"max_search_results": None, "max_perspective_count": None}

    for jid in (tampered_job.id, digest_job.id, missing_cfg_job.id, legacy_job.id):
        res_other = await client.get(f"/api/v1/workspaces/{workspace.id}/research/{jid}", headers=owner_headers)
        assert res_other.status_code == 200
        assert res_other.json()["execution_parameters"] is None

    # Listing endpoint remains unchanged without execution_parameters queries
    res_list = await client.post(f"/api/v1/workspaces/{workspace.id}/research/listing", json={}, headers=owner_headers)
    assert res_list.status_code == 200
    assert "execution_parameters" not in res_list.json()["items"][0]

    # Invalid boolean values in budget/perspectives must recover as null
    from app.modules.research.service import ResearchService
    bool_recovered = ResearchService._extract_recoverable_execution_parameters(
        {"request": {"max_perspectives": True, "budget": {"max_local_passages": True, "max_web_results": True}}}
    )
    assert bool_recovered.max_search_results is None
    assert bool_recovered.max_perspective_count is None
    for clamped_or_ambiguous in (1, 4, 9, 10):
        amb = ResearchService._extract_recoverable_execution_parameters(
            {"request": {"max_perspectives": clamped_or_ambiguous, "budget": {"max_local_passages": 15, "max_web_results": 15}}}
        )
        assert amb.max_search_results == 15
        assert amb.max_perspective_count is None


@pytest.mark.asyncio
async def test_active_native_detail_skips_historical_parameter_recovery(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
    monkeypatch,
):
    from app.modules.research.service import ResearchService

    user = await create_user_helper(email="active-detail-no-config@example.com")
    workspace, project = await create_workspace_and_project_helper(user)
    job = _job(user, workspace, project, key="active-no-config", topic="Still running", status="running", engine="native")
    db_session.add(job)
    await db_session.commit()

    calls = 0

    async def unexpected_config_recovery(*args, **kwargs):
        nonlocal calls
        calls += 1
        raise AssertionError("active research must not retrieve historical execution parameters")

    with monkeypatch.context() as patcher:
        patcher.setattr(ResearchService, "get_recoverable_execution_parameters", staticmethod(unexpected_config_recovery))
        response = await client.get(
            f"/api/v1/workspaces/{workspace.id}/research/{job.id}",
            headers=await auth_headers_helper(user),
        )

    assert response.status_code == 200
    assert response.json()["execution_parameters"] is None
    assert calls == 0


@pytest.mark.asyncio
async def test_edit_resubmission_creates_independent_job_and_preserves_original(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    owner = await create_user_helper(email="edit-submit-owner@example.com")
    workspace, project = await create_workspace_and_project_helper(owner)
    original = _job(
        owner, workspace, project,
        key="original-idem-key",
        topic="Original immutable research topic",
        status="completed",
        engine="native",
        article="# Preserved Final Report",
    )
    db_session.add(original)
    await db_session.commit()
    headers = await auth_headers_helper(owner)

    new_res = await client.post(
        f"/api/v1/workspaces/{workspace.id}/research",
        json={
            "project_id": str(project.id),
            "topic": "Edited research topic",
            "engine_type": "native",
            "idempotency_key": f"edit-new-{uuid.uuid4().hex}",
            "parameters": {"max_search_results": 16, "max_perspective_count": 5},
        },
        headers=headers,
    )
    assert new_res.status_code == 201, new_res.text
    created = new_res.json()
    assert created["id"] != str(original.id)
    assert created["idempotency_key"] != original.idempotency_key
    assert created["status"] == "queued"

    await db_session.refresh(original)
    assert original.topic == "Original immutable research topic"
    assert original.status == "completed"
    assert original.polished_article == "# Preserved Final Report"
    assert original.idempotency_key == "original-idem-key"
