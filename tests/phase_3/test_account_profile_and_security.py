"""Behavioral regression tests for PATCH /api/v1/auth/me and GET /api/v1/auth/security."""

from datetime import datetime, timezone
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token, hash_password
from app.db.models.identity import User, UserIdentity
from app.modules.identity.service import IdentityService


async def _create_google_user(
    db_session: AsyncSession,
    *,
    email: str,
    full_name: str | None = "Google User",
    password: str | None = None,
    provider_subject: str | None = None,
    provider_email: str | None = "google.linked@gmail.com",
    email_verified: bool = True,
    identity_deleted_at: datetime | None = None,
    user_is_active: bool = True,
    user_deleted_at: datetime | None = None,
) -> tuple[User, UserIdentity]:
    user = User(
        email=email.lower().strip(),
        hashed_password=hash_password(password) if password is not None else None,
        full_name=full_name,
        is_active=user_is_active,
        is_verified=True,
        deleted_at=user_deleted_at,
    )
    db_session.add(user)
    await db_session.flush()

    identity = UserIdentity(
        user_id=user.id,
        provider="google",
        provider_subject=provider_subject or f"sub-{uuid.uuid4().hex}",
        provider_email=provider_email,
        email_verified=email_verified,
        deleted_at=identity_deleted_at,
    )
    db_session.add(identity)
    await db_session.commit()
    await db_session.refresh(user)
    await db_session.refresh(identity)
    return user, identity


@pytest.mark.asyncio
async def test_patch_me_updates_display_name_and_preserves_profile_compatibility(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    auth_headers_helper,
):
    user = await create_user_helper(
        email="ada@example.com",
        password="ValidPassword123!",
        full_name="Ada Old",
    )
    original_password_hash = user.hashed_password
    headers = await auth_headers_helper(user)

    res = await client.patch(
        "/api/v1/auth/me",
        json={"full_name": "  Ada Lovelace  "},
        headers=headers,
    )
    assert res.status_code == 200
    body = res.json()
    assert body["id"] == str(user.id)
    assert body["email"] == "ada@example.com"
    assert body["full_name"] == "Ada Lovelace"
    assert body["is_active"] is True
    assert body["is_verified"] is True
    assert "created_at" in body
    assert set(body.keys()) == {"id", "email", "full_name", "is_active", "is_verified", "created_at"}
    assert "hashed_password" not in body
    assert "is_platform_admin" not in body
    assert "deleted_at" not in body

    me_res = await client.get("/api/v1/auth/me", headers=headers)
    assert me_res.status_code == 200
    assert me_res.json() == body

    refreshed = (
        await db_session.execute(select(User).where(User.id == user.id))
    ).scalar_one()
    assert refreshed.full_name == "Ada Lovelace"
    assert refreshed.email == "ada@example.com"
    assert refreshed.hashed_password == original_password_hash
    assert refreshed.is_verified is True
    assert refreshed.is_active is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "international_name",
    [
        "José García-López",
        "François-René d'Chateaubriand",
        "Łukasz Żółć",
        "田中 太郎",
        "김철수",
        "محمد علي",
        "Анна Иванова",
    ],
)
async def test_patch_me_supports_international_names(
    client: AsyncClient,
    create_user_helper,
    auth_headers_helper,
    international_name: str,
):
    user = await create_user_helper(email=f"intl-{uuid.uuid4().hex[:8]}@example.com")
    res = await client.patch(
        "/api/v1/auth/me",
        json={"full_name": f"  {international_name}  "},
        headers=await auth_headers_helper(user),
    )
    assert res.status_code == 200
    assert res.json()["full_name"] == international_name


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "invalid_name",
    [
        "",
        "   ",
        "\u00a0  ",
        "a" * 256,
        "Ada\x00Lovelace",
        "Ada\nLovelace",
        "Ada\rLovelace",
        "Ada\tLovelace",
        "Ada\x7fLovelace",
        "Ada\x85Lovelace",
        "Ada\u2028Lovelace",
        "Ada\u202eLovelace",
    ],
)
async def test_patch_me_rejects_empty_overlong_and_control_character_names(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    auth_headers_helper,
    invalid_name: str,
):
    user = await create_user_helper(
        email=f"invalid-{uuid.uuid4().hex[:8]}@example.com",
        full_name="Original Name",
    )
    res = await client.patch(
        "/api/v1/auth/me",
        json={"full_name": invalid_name},
        headers=await auth_headers_helper(user),
    )
    assert res.status_code == 422

    persisted = (
        await db_session.execute(select(User).where(User.id == user.id))
    ).scalar_one()
    assert persisted.full_name == "Original Name"


@pytest.mark.asyncio
async def test_patch_me_allows_255_chars_after_trimming(
    client: AsyncClient,
    create_user_helper,
    auth_headers_helper,
):
    user = await create_user_helper(email="max255@example.com")
    max_name = "A" * 255
    res = await client.patch(
        "/api/v1/auth/me",
        json={"full_name": f"  {max_name}  "},
        headers=await auth_headers_helper(user),
    )
    assert res.status_code == 200
    assert res.json()["full_name"] == max_name


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_payload",
    [
        {},
        {"full_name": None},
        {"full_name": 12345},
        {"full_name": "Valid Name", "extra": "unexpected"},
        {"full_name": "Valid Name", "email": "hijack@example.com"},
        {"full_name": "Valid Name", "password": "NewPassword123!"},
        {"full_name": "Valid Name", "hashed_password": "fake"},
        {"full_name": "Valid Name", "is_platform_admin": True},
        {"full_name": "Valid Name", "role": "admin"},
        {"full_name": "Valid Name", "is_verified": False},
        {"full_name": "Valid Name", "is_active": False},
    ],
)
async def test_patch_me_rejects_missing_or_extra_or_privileged_fields(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    auth_headers_helper,
    bad_payload: dict,
):
    user = await create_user_helper(
        email="immutable@example.com",
        password="OriginalPassword123!",
        full_name="Unchanged Name",
    )
    original_hash = user.hashed_password
    res = await client.patch(
        "/api/v1/auth/me",
        json=bad_payload,
        headers=await auth_headers_helper(user),
    )
    assert res.status_code == 422

    persisted = (
        await db_session.execute(select(User).where(User.id == user.id))
    ).scalar_one()
    assert persisted.full_name == "Unchanged Name"
    assert persisted.email == "immutable@example.com"
    assert persisted.hashed_password == original_hash
    assert persisted.is_platform_admin is False
    assert persisted.is_verified is True
    assert persisted.is_active is True


@pytest.mark.asyncio
async def test_patch_me_noop_for_unchanged_name_and_cross_account_isolation(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    auth_headers_helper,
):
    user_a = await create_user_helper(email="usera@example.com", full_name="Alice Same")
    user_b = await create_user_helper(email="userb@example.com", full_name="Bob Target")

    # Unchanged normalized value succeeds without unnecessary write
    noop_res = await client.patch(
        "/api/v1/auth/me",
        json={"full_name": "  Alice Same  "},
        headers=await auth_headers_helper(user_a),
    )
    assert noop_res.status_code == 200
    assert noop_res.json()["full_name"] == "Alice Same"

    # Attempting to supply another user's id is rejected and never mutates user_b
    cross_res = await client.patch(
        "/api/v1/auth/me",
        json={"full_name": "Tampered", "id": str(user_b.id)},
        headers=await auth_headers_helper(user_a),
    )
    assert cross_res.status_code == 422

    # Valid update for user_a leaves user_b untouched
    ok_res = await client.patch(
        "/api/v1/auth/me",
        json={"full_name": "Alice Updated"},
        headers=await auth_headers_helper(user_a),
    )
    assert ok_res.status_code == 200

    persisted_b = (
        await db_session.execute(select(User).where(User.id == user_b.id))
    ).scalar_one()
    assert persisted_b.full_name == "Bob Target"


@pytest.mark.asyncio
async def test_patch_me_requires_active_non_deleted_authenticated_user(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    auth_headers_helper,
):
    unauth = await client.patch("/api/v1/auth/me", json={"full_name": "No Auth"})
    assert unauth.status_code == 401

    inactive_user = await create_user_helper(
        email="inactive-patch@example.com",
        full_name="Inactive User",
        is_active=False,
    )
    inactive_res = await client.patch(
        "/api/v1/auth/me",
        json={"full_name": "Should Fail"},
        headers=await auth_headers_helper(inactive_user),
    )
    assert inactive_res.status_code == 403

    deleted_user = await create_user_helper(
        email="deleted-patch@example.com",
        full_name="Deleted User",
        is_active=True,
    )
    deleted_user.deleted_at = datetime.now(timezone.utc)
    db_session.add(deleted_user)
    await db_session.commit()

    deleted_res = await client.patch(
        "/api/v1/auth/me",
        json={"full_name": "Should Fail"},
        headers={"Authorization": f"Bearer {create_access_token(subject=str(deleted_user.id), session_id=str(uuid.uuid4()), token_version=deleted_user.token_version)}"},
    )
    assert deleted_res.status_code == 401

    persisted_deleted = (
        await db_session.execute(select(User).where(User.id == deleted_user.id))
    ).scalar_one()
    assert persisted_deleted.full_name == "Deleted User"


@pytest.mark.asyncio
async def test_patch_me_sanitizes_unexpected_database_failure_and_rolls_back(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    auth_headers_helper,
    monkeypatch,
):
    user = await create_user_helper(email="dbfail@example.com", full_name="Before Fail")

    async def failing_commit():
        raise SQLAlchemyError("simulated low-level constraint or connection error")

    monkeypatch.setattr(db_session, "commit", failing_commit)

    res = await client.patch(
        "/api/v1/auth/me",
        json={"full_name": "After Fail"},
        headers=await auth_headers_helper(user),
    )
    assert res.status_code == 500
    body = res.json()
    assert body["code"] == "INTERNAL_ERROR"
    assert "simulated low-level" not in body["detail"]
    assert "sqlalchemy" not in body["detail"].lower()


@pytest.mark.asyncio
async def test_security_summary_password_only_account_does_not_infer_google_from_gmail(
    client: AsyncClient,
    create_user_helper,
    auth_headers_helper,
):
    # @gmail.com without a UserIdentity row must NOT infer Google linkage
    user = await create_user_helper(
        email="researcher@gmail.com",
        password="StrongPassword123!",
        full_name="Gmail Password User",
    )

    res = await client.get("/api/v1/auth/security", headers=await auth_headers_helper(user))
    assert res.status_code == 200
    body = res.json()
    assert body == {
        "has_password": True,
        "google_linked": False,
        "auth_methods": ["password"],
        "google": None,
    }


@pytest.mark.asyncio
async def test_security_summary_google_only_and_combined_accounts(
    client: AsyncClient,
    db_session: AsyncSession,
    auth_headers_helper,
):
    google_only, google_identity = await _create_google_user(
        db_session,
        email="google.only@example.com",
        password=None,
        provider_subject="google-sub-secret-1",
        provider_email="google.only@gmail.com",
        email_verified=True,
    )
    combined_user, combined_identity = await _create_google_user(
        db_session,
        email="combined@example.com",
        password="CombinedPassword123!",
        provider_subject="google-sub-secret-2",
        provider_email="combined.google@gmail.com",
        email_verified=True,
    )

    res_google = await client.get(
        "/api/v1/auth/security",
        headers=await auth_headers_helper(google_only),
    )
    assert res_google.status_code == 200
    google_body = res_google.json()
    assert google_body == {
        "has_password": False,
        "google_linked": True,
        "auth_methods": ["google"],
        "google": {
            "email": "google.only@gmail.com",
            "email_verified": True,
        },
    }
    serialized_google = str(google_body)
    assert google_identity.provider_subject not in serialized_google
    assert "hashed_password" not in serialized_google
    assert "provider_subject" not in serialized_google

    res_combined = await client.get(
        "/api/v1/auth/security",
        headers=await auth_headers_helper(combined_user),
    )
    assert res_combined.status_code == 200
    combined_body = res_combined.json()
    assert combined_body == {
        "has_password": True,
        "google_linked": True,
        "auth_methods": ["password", "google"],
        "google": {
            "email": "combined.google@gmail.com",
            "email_verified": True,
        },
    }
    serialized_combined = str(combined_body)
    assert combined_identity.provider_subject not in serialized_combined
    assert "hashed_password" not in serialized_combined


@pytest.mark.asyncio
async def test_security_summary_handles_nullable_metadata_and_excludes_soft_deleted_identities(
    client: AsyncClient,
    db_session: AsyncSession,
    auth_headers_helper,
):
    nullable_meta_user, _ = await _create_google_user(
        db_session,
        email="nullable.meta@example.com",
        password=None,
        provider_email=None,
        email_verified=False,
    )
    res_nullable = await client.get(
        "/api/v1/auth/security",
        headers=await auth_headers_helper(nullable_meta_user),
    )
    assert res_nullable.status_code == 200
    assert res_nullable.json() == {
        "has_password": False,
        "google_linked": True,
        "auth_methods": ["google"],
        "google": {
            "email": None,
            "email_verified": False,
        },
    }

    soft_deleted_link_user, _ = await _create_google_user(
        db_session,
        email="unlinked.history@example.com",
        password="StillHasPassword123!",
        provider_email="old.google@gmail.com",
        email_verified=True,
        identity_deleted_at=datetime.now(timezone.utc),
    )
    res_soft_deleted_link = await client.get(
        "/api/v1/auth/security",
        headers=await auth_headers_helper(soft_deleted_link_user),
    )
    assert res_soft_deleted_link.status_code == 200
    assert res_soft_deleted_link.json() == {
        "has_password": True,
        "google_linked": False,
        "auth_methods": ["password"],
        "google": None,
    }


@pytest.mark.asyncio
async def test_security_summary_auth_isolation_and_account_eligibility(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    auth_headers_helper,
):
    unauth = await client.get("/api/v1/auth/security")
    assert unauth.status_code == 401

    user_a = await create_user_helper(email="iso-a@example.com", password="PasswordA123!")
    user_b, _ = await _create_google_user(
        db_session,
        email="iso-b@example.com",
        password=None,
        provider_email="secret-b@gmail.com",
    )

    res_a = await client.get("/api/v1/auth/security", headers=await auth_headers_helper(user_a))
    assert res_a.status_code == 200
    assert res_a.json()["google_linked"] is False
    assert "secret-b@gmail.com" not in str(res_a.json())

    res_b = await client.get("/api/v1/auth/security", headers=await auth_headers_helper(user_b))
    assert res_b.status_code == 200
    assert res_b.json()["google"]["email"] == "secret-b@gmail.com"

    inactive_user = await create_user_helper(
        email="inactive-sec@example.com",
        is_active=False,
    )
    res_inactive = await client.get(
        "/api/v1/auth/security",
        headers=await auth_headers_helper(inactive_user),
    )
    assert res_inactive.status_code == 403

    deleted_user = await create_user_helper(email="deleted-sec@example.com", is_active=True)
    deleted_user.deleted_at = datetime.now(timezone.utc)
    db_session.add(deleted_user)
    await db_session.commit()

    res_deleted = await client.get(
        "/api/v1/auth/security",
        headers={"Authorization": f"Bearer {create_access_token(subject=str(deleted_user.id), session_id=str(uuid.uuid4()), token_version=deleted_user.token_version)}"},
    )
    assert res_deleted.status_code == 401


@pytest.mark.asyncio
async def test_security_summary_rejects_empty_password_string_and_preserves_service_isolation(
    db_session: AsyncSession,
):
    user = User(
        email="empty-pw@example.com",
        hashed_password="",
        full_name="Empty Hash Edge Case",
        is_active=True,
        is_verified=False,
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)

    summary = await IdentityService.get_account_security_summary(db_session, user.id)
    assert summary.has_password is False
    assert summary.google_linked is False
    assert summary.auth_methods == []
    assert summary.google is None
