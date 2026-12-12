"""API and persistence tests for 100,000-character research topics."""

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.research import ResearchJob

FAILED_JOB_471_TOPIC = (
    "Using the uploaded PostgreSQL 17 and MySQL 8.4 documentation, compare both databases for a modern "
    "multi-tenant SaaS application. Analyze transactions, isolation, concurrency, locking, indexing, "
    "query performance, security, scalability, and operational complexity. Explain key strengths, "
    "weaknesses, and trade-offs. Cite uploaded documents for major findings, flag topics lacking "
    "sufficient evidence, and provide a structured comparison and justified final recommendation."
)


def _make_multiline_topic(length: int) -> str:
    header = "Section 1: PostgreSQL vs MySQL Architecture Brief\n\n"
    line = "- Compare MVCC, isolation levels, replication lag, and operational complexity.\n"
    body = header + (line * ((length // len(line)) + 2))
    out = body[:length]
    if out[-1].isspace():
        out = out[:-1] + "."
    return out


@pytest.mark.asyncio
@pytest.mark.parametrize("length", [471, 10_000, 50_000, 100_000])
async def test_submit_and_persist_long_research_topic(
    length: int,
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Verify API accepts, persists, and retrieves exact topics up to 100,000 characters."""
    user = await create_user_helper(email=f"longtopic_{length}@example.com")
    ws, proj = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    topic = FAILED_JOB_471_TOPIC if length == 471 else _make_multiline_topic(length)
    assert len(topic) == length

    res = await client.post(
        f"/api/v1/workspaces/{ws.id}/research",
        json={
            "project_id": str(proj.id),
            "topic": topic,
            "engine_type": "native",
            "idempotency_key": f"idem-{length}-{uuid.uuid4().hex}",
        },
        headers=headers,
    )
    assert res.status_code == 201, res.text
    created = res.json()
    assert created["topic"] == topic
    assert len(created["topic"]) == length

    # Retrieve via GET endpoint
    get_res = await client.get(
        f"/api/v1/workspaces/{ws.id}/research/{created['id']}",
        headers=headers,
    )
    assert get_res.status_code == 200
    assert get_res.json()["topic"] == topic

    # Verify exact DB persistence without truncation
    row = (
        await db_session.execute(
            select(ResearchJob).where(ResearchJob.id == uuid.UUID(created["id"]))
        )
    ).scalar_one()
    assert row.topic == topic
    assert len(row.topic) == length


@pytest.mark.asyncio
async def test_short_topic_and_invalid_topic_boundaries(
    client: AsyncClient,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Verify short topics still work and 100,001 / empty / whitespace-only topics are rejected."""
    user = await create_user_helper(email="topic_bounds@example.com")
    ws, proj = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    # Short topic preserved
    ok_res = await client.post(
        f"/api/v1/workspaces/{ws.id}/research",
        json={
            "project_id": str(proj.id),
            "topic": "Short topic",
            "engine_type": "native",
        },
        headers=headers,
    )
    assert ok_res.status_code == 201
    assert ok_res.json()["topic"] == "Short topic"

    # Over-limit (100,001), empty, and whitespace-only rejected with 422 VALIDATION_ERROR
    for bad_topic in ["a" * 100_001, "", "   \n\t  "]:
        bad_res = await client.post(
            f"/api/v1/workspaces/{ws.id}/research",
            json={
                "project_id": str(proj.id),
                "topic": bad_topic,
                "engine_type": "native",
            },
            headers=headers,
        )
        assert bad_res.status_code == 422
        assert bad_res.json()["code"] == "VALIDATION_ERROR"
