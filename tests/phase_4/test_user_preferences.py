"""Focused API and persistence regression source for user preferences."""

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.identity import UserIdentity, UserPreferences


@pytest.mark.asyncio
async def test_get_returns_defaults_without_persisting(client: AsyncClient, db_session: AsyncSession,
                                                      create_user_helper, auth_headers_helper):
    user = await create_user_helper(email="preferences-defaults@example.test")
    headers = await auth_headers_helper(user)
    response = await client.get("/api/v1/auth/preferences", headers=headers)
    assert response.status_code == 200
    assert response.json() == {
        "theme_preference": "system", "max_search_results": 10,
        "max_perspective_count": 3, "is_persisted": False,
        "created_at": None, "updated_at": None,
    }
    assert await db_session.scalar(select(UserPreferences).where(UserPreferences.user_id == user.id)) is None


@pytest.mark.asyncio
async def test_partial_updates_preserve_omitted_fields_and_explicit_defaults_persist(
    client: AsyncClient, create_user_helper, auth_headers_helper,
):
    user = await create_user_helper(email="preferences-update@example.test")
    headers = await auth_headers_helper(user)
    first = await client.patch("/api/v1/auth/preferences", headers=headers,
                               json={"theme_preference": "dark"})
    assert first.status_code == 200
    assert first.json()["is_persisted"] is True
    assert first.json()["max_search_results"] == 10
    assert first.json()["max_perspective_count"] == 3

    second = await client.patch("/api/v1/auth/preferences", headers=headers,
                                json={"max_search_results": 30, "max_perspective_count": 8})
    assert second.status_code == 200
    assert second.json()["theme_preference"] == "dark"
    assert second.json()["max_search_results"] == 30
    assert second.json()["max_perspective_count"] == 8

    defaults = await client.patch("/api/v1/auth/preferences", headers=headers,
                                 json={"theme_preference": "system", "max_search_results": 10,
                                       "max_perspective_count": 3})
    assert defaults.status_code == 200
    assert defaults.json()["is_persisted"] is True


@pytest.mark.asyncio
async def test_reset_scopes_preserve_unrelated_preferences_and_repeat_safely(
    client: AsyncClient, create_user_helper, auth_headers_helper,
):
    user = await create_user_helper(email="preferences-reset@example.test")
    headers = await auth_headers_helper(user)
    await client.patch("/api/v1/auth/preferences", headers=headers,
                       json={"theme_preference": "dark", "max_search_results": 20})
    appearance = await client.post("/api/v1/auth/preferences/reset", headers=headers,
                                   json={"scope": "appearance"})
    assert appearance.status_code == 200
    assert appearance.json()["theme_preference"] == "system"
    assert appearance.json()["max_search_results"] == 20

    research = await client.post("/api/v1/auth/preferences/reset", headers=headers,
                                 json={"scope": "research"})
    again = await client.post("/api/v1/auth/preferences/reset", headers=headers,
                              json={"scope": "research"})
    assert research.status_code == again.status_code == 200
    assert again.json()["max_search_results"] == 10
    assert again.json()["theme_preference"] == "system"

    all_reset = await client.post("/api/v1/auth/preferences/reset", headers=headers,
                                  json={"scope": "all"})
    assert all_reset.status_code == 200
    assert all_reset.json()["max_perspective_count"] == 3


@pytest.mark.asyncio
async def test_reset_without_existing_row_persists_explicit_defaults_and_repeats_without_change(
    client: AsyncClient, create_user_helper, auth_headers_helper,
):
    user = await create_user_helper(email="preferences-first-reset@example.test")
    headers = await auth_headers_helper(user)
    response = await client.post("/api/v1/auth/preferences/reset", headers=headers, json={"scope": "all"})
    repeated = await client.post("/api/v1/auth/preferences/reset", headers=headers, json={"scope": "all"})
    assert response.status_code == repeated.status_code == 200
    assert response.json()["is_persisted"] is True
    assert response.json()["created_at"] is not None
    assert repeated.json()["created_at"] == response.json()["created_at"]
    assert repeated.json()["updated_at"] == response.json()["updated_at"]


@pytest.mark.asyncio
async def test_research_preference_boundary_values_are_accepted(client: AsyncClient, create_user_helper,
                                                                auth_headers_helper):
    user = await create_user_helper(email="preferences-boundaries@example.test")
    response = await client.patch("/api/v1/auth/preferences", headers=await auth_headers_helper(user),
                                  json={"max_search_results": 3, "max_perspective_count": 1})
    assert response.status_code == 200
    assert response.json()["max_search_results"] == 3
    assert response.json()["max_perspective_count"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [
    {}, {"theme_preference": None}, {"max_search_results": True},
    {"max_search_results": 3.5}, {"max_search_results": "10"},
    {"max_search_results": 2}, {"max_search_results": 31},
    {"max_perspective_count": 0}, {"max_perspective_count": 9},
    {"user_id": "00000000-0000-0000-0000-000000000001"},
    {"theme_preference": "auto"},
])
async def test_update_rejects_invalid_or_privileged_input(client: AsyncClient, create_user_helper,
                                                           auth_headers_helper, payload):
    user = await create_user_helper(email=f"preferences-invalid-{abs(hash(str(payload)))}@example.test")
    response = await client.patch("/api/v1/auth/preferences", headers=await auth_headers_helper(user), json=payload)
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_reset_rejects_extra_fields_and_unknown_scope(client: AsyncClient, create_user_helper,
                                                            auth_headers_helper):
    user = await create_user_helper(email="preferences-reset-invalid@example.test")
    headers = await auth_headers_helper(user)
    assert (await client.post("/api/v1/auth/preferences/reset", headers=headers,
                              json={"scope": "workspace"})).status_code == 422
    assert (await client.post("/api/v1/auth/preferences/reset", headers=headers,
                              json={"scope": "all", "user_id": str(user.id)})).status_code == 422


@pytest.mark.asyncio
async def test_preferences_are_isolated_per_authenticated_account(
    client: AsyncClient, create_user_helper, auth_headers_helper,
):
    first_user = await create_user_helper(email="preferences-isolation-a@example.test")
    second_user = await create_user_helper(email="preferences-isolation-b@example.test")
    first_headers = await auth_headers_helper(first_user)
    second_headers = await auth_headers_helper(second_user)
    await client.patch("/api/v1/auth/preferences", headers=first_headers,
                       json={"theme_preference": "dark"})
    second = await client.get("/api/v1/auth/preferences", headers=second_headers)
    assert second.json()["theme_preference"] == "system"
    assert second.json()["is_persisted"] is False


@pytest.mark.asyncio
async def test_preference_defaults_work_for_password_google_and_combined_accounts(
    client: AsyncClient, db_session: AsyncSession, create_user_helper, auth_headers_helper,
):
    password_user = await create_user_helper(email="preferences-password-only@example.test")
    google_user = await create_user_helper(email="preferences-google-only@example.test")
    combined_user = await create_user_helper(email="preferences-combined@example.test")
    google_user.hashed_password = None
    db_session.add_all([
        UserIdentity(user_id=google_user.id, provider="google", provider_subject="google-only-subject",
                     provider_email=google_user.email, email_verified=True),
        UserIdentity(user_id=combined_user.id, provider="google", provider_subject="combined-subject",
                     provider_email=combined_user.email, email_verified=True),
    ])
    await db_session.commit()
    for user in (password_user, google_user, combined_user):
        response = await client.get("/api/v1/auth/preferences", headers=await auth_headers_helper(user))
        assert response.status_code == 200
        assert response.json()["is_persisted"] is False
        assert response.json()["theme_preference"] == "system"


@pytest.mark.asyncio
async def test_preferences_require_authenticated_active_session(client: AsyncClient, create_user_helper,
                                                               auth_headers_helper, db_session: AsyncSession):
    assert (await client.get("/api/v1/auth/preferences")).status_code == 401
    user = await create_user_helper(email="preferences-revoked@example.test")
    headers = await auth_headers_helper(user)
    from app.db.models.identity import RefreshTokenRecord
    await db_session.execute(
        RefreshTokenRecord.__table__.update().where(RefreshTokenRecord.user_id == user.id)
        .values(is_revoked=True)
    )
    await db_session.commit()
    assert (await client.patch("/api/v1/auth/preferences", headers=headers,
                               json={"theme_preference": "dark"})).status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_state", ["inactive", "deleted", "token_version", "expired"])
async def test_account_and_session_state_changes_reject_preference_mutations(
    client: AsyncClient, create_user_helper, auth_headers_helper, db_session: AsyncSession, invalid_state: str,
):
    from datetime import datetime, timedelta, timezone
    from app.db.models.identity import RefreshTokenRecord

    user = await create_user_helper(email=f"preferences-state-{invalid_state}@example.test")
    headers = await auth_headers_helper(user)
    if invalid_state == "inactive":
        user.is_active = False
    elif invalid_state == "deleted":
        user.deleted_at = datetime.now(timezone.utc)
    elif invalid_state == "token_version":
        user.token_version += 1
    else:
        await db_session.execute(
            RefreshTokenRecord.__table__.update().where(RefreshTokenRecord.user_id == user.id)
            .values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))
        )
    await db_session.commit()
    response = await client.patch("/api/v1/auth/preferences", headers=headers,
                                  json={"theme_preference": "dark"})
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_failed_preference_write_rolls_back_and_returns_sanitized_error(
    client: AsyncClient, db_session: AsyncSession, create_user_helper, auth_headers_helper, monkeypatch,
):
    user = await create_user_helper(email="preferences-write-failure@example.test")
    headers = await auth_headers_helper(user)

    async def fail_commit():
        raise RuntimeError("sensitive database diagnostic")

    monkeypatch.setattr(db_session, "commit", fail_commit)
    response = await client.patch("/api/v1/auth/preferences", headers=headers,
                                  json={"theme_preference": "dark"})
    assert response.status_code == 500
    assert "sensitive database diagnostic" not in response.text
    assert await db_session.scalar(select(UserPreferences).where(UserPreferences.user_id == user.id)) is None
