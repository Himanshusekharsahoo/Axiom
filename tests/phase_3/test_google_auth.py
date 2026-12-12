"""Tests for AXIOM V1 Google OAuth 2.0 / OIDC authentication, security, and linking."""

import json
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.identity import User, UserIdentity
from app.db.models.workspaces import Workspace, WorkspaceMember
from app.modules.identity.google_oauth import google_oauth_client


@pytest.fixture
def rsa_jwk_env(monkeypatch):
    """Generate an ephemeral RS256 keypair and configure Google OAuth test settings."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = private_key.public_key()
    jwk_dict = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(public_key))
    jwk_dict["kid"] = "test-google-kid-1"
    jwk_dict["use"] = "sig"
    jwk_dict["alg"] = "RS256"

    monkeypatch.setattr(settings, "GOOGLE_OAUTH_CLIENT_ID", "test-google-client-id.apps.googleusercontent.com")
    monkeypatch.setattr(settings, "GOOGLE_OAUTH_CLIENT_SECRET", "test-google-client-secret")
    monkeypatch.setattr(settings, "GOOGLE_OAUTH_REDIRECT_URI", "http://localhost:3000/auth/callback/google")
    monkeypatch.setattr(
        settings,
        "GOOGLE_OAUTH_ALLOWED_REDIRECT_URIS",
        ["http://localhost:3000/auth/callback/google", "http://127.0.0.1:3000/auth/callback/google"],
    )

    # Reset JWKS cache on each test
    google_oauth_client._jwks_keys = []
    google_oauth_client._jwks_expires_at = 0.0

    return private_key, jwk_dict


def _build_id_token(
    private_key,
    *,
    sub: str,
    email: str,
    nonce: str,
    email_verified: bool = True,
    name: str = "Google Researcher",
    aud: str = "test-google-client-id.apps.googleusercontent.com",
    iss: str = "https://accounts.google.com",
    exp_offset: int = 300,
    kid: str = "test-google-kid-1",
) -> str:
    now = int(time.time())
    payload = {
        "iss": iss,
        "aud": aud,
        "sub": sub,
        "email": email,
        "email_verified": email_verified,
        "name": name,
        "nonce": nonce,
        "iat": now - 5,
        "exp": now + exp_offset,
    }
    return jwt.encode(payload, private_key, algorithm="RS256", headers={"kid": kid})


def _mock_google_endpoints(monkeypatch, jwk_dict, token_factory):
    """Patch httpx.AsyncClient used inside google_oauth.py to serve JWKS and token exchange."""
    import app.modules.identity.google_oauth as google_mod

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url, **kwargs):
            if url == google_mod.GOOGLE_JWKS_URI:
                return httpx.Response(
                    200,
                    json={"keys": [jwk_dict]},
                    headers={"cache-control": "public, max-age=300"},
                )
            return httpx.Response(404)

        async def post(self, url, data=None, **kwargs):
            if url == google_mod.GOOGLE_TOKEN_ENDPOINT:
                return token_factory(data or {})
            return httpx.Response(404)

    monkeypatch.setattr(google_mod.httpx, "AsyncClient", FakeAsyncClient)


async def _run_google_auth_roundtrip(
    client: AsyncClient,
    monkeypatch,
    rsa_jwk_env,
    *,
    sub: str,
    email: str,
    name: str = "Google User",
    mode: str = "signin",
    email_verified: bool = True,
    override_nonce: str | None = None,
    override_aud: str | None = None,
    override_iss: str | None = None,
    exp_offset: int = 300,
):
    private_key, jwk_dict = rsa_jwk_env

    auth_res = await client.post(
        "/api/v1/auth/google/authorize",
        json={"mode": mode, "redirect_uri": "http://localhost:3000/auth/callback/google"},
    )
    assert auth_res.status_code == 200
    auth_data = auth_res.json()

    parsed_url = urlsplit(auth_data["authorization_url"])
    qs = parse_qs(parsed_url.query)
    nonce = override_nonce if override_nonce is not None else qs["nonce"][0]

    id_token = _build_id_token(
        private_key,
        sub=sub,
        email=email,
        nonce=nonce,
        email_verified=email_verified,
        name=name,
        aud=override_aud or settings.GOOGLE_OAUTH_CLIENT_ID,
        iss=override_iss or "https://accounts.google.com",
        exp_offset=exp_offset,
    )

    _mock_google_endpoints(
        monkeypatch,
        jwk_dict,
        lambda form: httpx.Response(
            200,
            json={"access_token": "google-access-tok", "id_token": id_token, "token_type": "Bearer"},
        ),
    )

    cb_res = await client.post(
        "/api/v1/auth/google/callback",
        json={
            "code": "google-auth-code-123",
            "state": auth_data["state"],
            "state_token": auth_data["state_token"],
        },
    )
    return cb_res, auth_data


@pytest.mark.asyncio
async def test_google_signup_creates_user_identity_personal_workspace_and_session(
    client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch,
    rsa_jwk_env,
):
    """New Google user creates individual account, UserIdentity, personal workspace, and valid session."""
    cb_res, _ = await _run_google_auth_roundtrip(
        client,
        monkeypatch,
        rsa_jwk_env,
        sub="google-sub-new-101",
        email="NewGoogleUser@example.com",
        name="Ada Lovelace",
        mode="signup",
    )
    assert cb_res.status_code == 200
    token_data = cb_res.json()
    assert token_data["access_token"]
    assert token_data["refresh_token"]
    assert token_data["token_type"] == "bearer"

    headers = {"Authorization": f"Bearer {token_data['access_token']}"}
    me_res = await client.get("/api/v1/auth/me", headers=headers)
    assert me_res.status_code == 200
    me = me_res.json()
    assert me["email"] == "newgoogleuser@example.com"
    assert me["full_name"] == "Ada Lovelace"
    assert me["is_verified"] is True

    # Personal workspace provisioned
    ws_res = await client.get("/api/v1/workspaces", headers=headers)
    assert ws_res.status_code == 200
    workspaces = ws_res.json()
    assert len(workspaces) == 1
    assert workspaces[0]["name"] == "Personal Workspace"
    assert workspaces[0]["organization_id"] is None

    # Identity mapping persisted and passwordless user has NULL hashed_password
    user_row = (await db_session.execute(select(User).where(User.email == "newgoogleuser@example.com"))).scalar_one()
    assert user_row.hashed_password is None
    ident = (await db_session.execute(select(UserIdentity).where(UserIdentity.user_id == user_row.id))).scalar_one()
    assert ident.provider == "google"
    assert ident.provider_subject == "google-sub-new-101"
    assert ident.email_verified is True

    # Password login must fail for passwordless Google user
    pw_login = await client.post(
        "/api/v1/auth/login",
        json={"email": "newgoogleuser@example.com", "password": "any-password"},
    )
    assert pw_login.status_code == 401


@pytest.mark.asyncio
async def test_google_existing_user_login_reuses_account_and_workspace(
    client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch,
    rsa_jwk_env,
):
    """Existing Google user logs into same account without duplicate users or workspaces."""
    res1, _ = await _run_google_auth_roundtrip(
        client,
        monkeypatch,
        rsa_jwk_env,
        sub="google-sub-repeat-202",
        email="repeat@example.com",
        mode="signup",
    )
    assert res1.status_code == 200

    res2, _ = await _run_google_auth_roundtrip(
        client,
        monkeypatch,
        rsa_jwk_env,
        sub="google-sub-repeat-202",
        email="repeat@example.com",
        mode="signin",
    )
    assert res2.status_code == 200

    users = (await db_session.execute(select(User).where(User.email == "repeat@example.com"))).scalars().all()
    assert len(users) == 1

    ws_res = await client.get(
        "/api/v1/workspaces",
        headers={"Authorization": f"Bearer {res2.json()['access_token']}"},
    )
    assert ws_res.status_code == 200
    assert len(ws_res.json()) == 1


@pytest.mark.asyncio
async def test_duplicate_google_identity_rejected_at_db_level(
    db_session: AsyncSession,
    create_user_helper,
):
    """Unique constraint blocks duplicate (provider, provider_subject) across users."""
    user_a = await create_user_helper(email="dup_a@example.com")
    user_b = await create_user_helper(email="dup_b@example.com")

    db_session.add(
        UserIdentity(
            user_id=user_a.id,
            provider="google",
            provider_subject="shared-google-sub",
            provider_email="dup_a@example.com",
            email_verified=True,
        )
    )
    await db_session.commit()

    db_session.add(
        UserIdentity(
            user_id=user_b.id,
            provider="google",
            provider_subject="shared-google-sub",
            provider_email="dup_b@example.com",
            email_verified=True,
        )
    )
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()


@pytest.mark.asyncio
async def test_invalid_and_replayed_oauth_state_rejected(
    client: AsyncClient,
    monkeypatch,
    rsa_jwk_env,
):
    """Mismatched, tampered, and replayed OAuth state tokens are rejected with 401."""
    auth_res = await client.post(
        "/api/v1/auth/google/authorize",
        json={"mode": "signin", "redirect_uri": "http://localhost:3000/auth/callback/google"},
    )
    assert auth_res.status_code == 200
    auth_data = auth_res.json()

    # 1. Wrong state string
    bad_state_res = await client.post(
        "/api/v1/auth/google/callback",
        json={
            "code": "code-1",
            "state": "forged-state",
            "state_token": auth_data["state_token"],
        },
    )
    assert bad_state_res.status_code == 401
    assert bad_state_res.json()["code"] == "INVALID_OAUTH_STATE"

    # 2. Tampered state_token
    tampered_res = await client.post(
        "/api/v1/auth/google/callback",
        json={
            "code": "code-1",
            "state": auth_data["state"],
            "state_token": auth_data["state_token"] + "tamper",
        },
    )
    assert tampered_res.status_code == 401

    # 3. Single-use replay check: first valid consumption succeeds, second replay fails
    private_key, jwk_dict = rsa_jwk_env
    qs = parse_qs(urlsplit(auth_data["authorization_url"]).query)
    id_token = _build_id_token(
        private_key,
        sub="google-sub-replay",
        email="replay@example.com",
        nonce=qs["nonce"][0],
    )
    _mock_google_endpoints(
        monkeypatch,
        jwk_dict,
        lambda form: httpx.Response(200, json={"id_token": id_token}),
    )

    first = await client.post(
        "/api/v1/auth/google/callback",
        json={"code": "code-1", "state": auth_data["state"], "state_token": auth_data["state_token"]},
    )
    assert first.status_code == 200

    replay = await client.post(
        "/api/v1/auth/google/callback",
        json={"code": "code-1", "state": auth_data["state"], "state_token": auth_data["state_token"]},
    )
    assert replay.status_code == 401
    assert replay.json()["code"] == "OAUTH_STATE_REPLAYED"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case,overrides",
    [
        ("wrong_nonce", {"override_nonce": "wrong-nonce-value"}),
        ("expired_token", {"exp_offset": -120}),
        ("wrong_audience", {"override_aud": "another-client-id.apps.googleusercontent.com"}),
        ("wrong_issuer", {"override_iss": "https://evil-issuer.example"}),
        ("unverified_email", {"email_verified": False}),
    ],
)
async def test_invalid_id_token_claims_rejected(
    client: AsyncClient,
    monkeypatch,
    rsa_jwk_env,
    case,
    overrides,
):
    """Invalid nonce, expired token, wrong aud/iss, or unverified email is rejected."""
    res, _ = await _run_google_auth_roundtrip(
        client,
        monkeypatch,
        rsa_jwk_env,
        sub=f"google-sub-{case}",
        email=f"{case}@example.com",
        **overrides,
    )
    assert res.status_code == 401


@pytest.mark.asyncio
async def test_invalid_id_token_signature_rejected(
    client: AsyncClient,
    monkeypatch,
    rsa_jwk_env,
):
    """ID token signed by an untrusted RSA key is rejected."""
    _, jwk_dict = rsa_jwk_env
    rogue_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    auth_res = await client.post(
        "/api/v1/auth/google/authorize",
        json={"mode": "signin", "redirect_uri": "http://localhost:3000/auth/callback/google"},
    )
    auth_data = auth_res.json()
    qs = parse_qs(urlsplit(auth_data["authorization_url"]).query)

    forged_id_token = _build_id_token(
        rogue_key,
        sub="forged-sub",
        email="forged@example.com",
        nonce=qs["nonce"][0],
    )
    _mock_google_endpoints(
        monkeypatch,
        jwk_dict,
        lambda form: httpx.Response(200, json={"id_token": forged_id_token}),
    )

    cb_res = await client.post(
        "/api/v1/auth/google/callback",
        json={"code": "c", "state": auth_data["state"], "state_token": auth_data["state_token"]},
    )
    assert cb_res.status_code == 401
    assert cb_res.json()["code"] == "INVALID_ID_TOKEN"


@pytest.mark.asyncio
async def test_redirect_uri_allowlist_and_unconfigured_provider(
    client: AsyncClient,
    monkeypatch,
    rsa_jwk_env,
):
    """Unallowlisted redirect URIs are rejected; missing Google creds return 503."""
    bad_redir = await client.post(
        "/api/v1/auth/google/authorize",
        json={"mode": "signin", "redirect_uri": "https://attacker.example/callback"},
    )
    assert bad_redir.status_code == 422

    monkeypatch.setattr(settings, "GOOGLE_OAUTH_CLIENT_ID", None)
    unconfigured = await client.post(
        "/api/v1/auth/google/authorize",
        json={"mode": "signin", "redirect_uri": "http://localhost:3000/auth/callback/google"},
    )
    assert unconfigured.status_code == 503
    assert unconfigured.json()["code"] == "PROVIDER_NOT_CONFIGURED"


@pytest.mark.asyncio
async def test_account_linking_requires_password_proof_and_prevents_hijack(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    monkeypatch,
    rsa_jwk_env,
):
    """Matching email does NOT auto-link; requires valid password proof and blocks cross-account hijack."""
    existing_user = await create_user_helper(
        email="alice.existing@example.com",
        password="AliceSecretPassword123!",
    )

    # 1. Google auth with matching email triggers 409 ACCOUNT_LINK_REQUIRED (no session issued!)
    cb_res, _ = await _run_google_auth_roundtrip(
        client,
        monkeypatch,
        rsa_jwk_env,
        sub="google-sub-alice-777",
        email="alice.existing@example.com",
    )
    assert cb_res.status_code == 409
    cb_data = cb_res.json()
    assert cb_data["code"] == "ACCOUNT_LINK_REQUIRED"
    assert cb_data["email"] == "alice.existing@example.com"
    assert cb_data["link_token"]
    assert "access_token" not in cb_data

    # Confirm NO UserIdentity was auto-created
    ident_check = (
        await db_session.execute(select(UserIdentity).where(UserIdentity.user_id == existing_user.id))
    ).scalar_one_or_none()
    assert ident_check is None

    # 2. Wrong password is rejected and consumes the single-use link_token
    bad_link = await client.post(
        "/api/v1/auth/google/link",
        json={"link_token": cb_data["link_token"], "password": "WrongPassword999!"},
    )
    assert bad_link.status_code == 401

    # 3. Replaying consumed link_token even with correct password is rejected
    replayed_link = await client.post(
        "/api/v1/auth/google/link",
        json={"link_token": cb_data["link_token"], "password": "AliceSecretPassword123!"},
    )
    assert replayed_link.status_code == 401

    # 4. Restart Google auth and confirm with correct password -> links account & issues session
    cb_res_2, _ = await _run_google_auth_roundtrip(
        client,
        monkeypatch,
        rsa_jwk_env,
        sub="google-sub-alice-777",
        email="alice.existing@example.com",
    )
    assert cb_res_2.status_code == 409
    link_token_2 = cb_res_2.json()["link_token"]

    good_link = await client.post(
        "/api/v1/auth/google/link",
        json={"link_token": link_token_2, "password": "AliceSecretPassword123!"},
    )
    assert good_link.status_code == 200
    assert good_link.json()["access_token"]

    # 5. Subsequent Google sign-in succeeds directly
    direct_google = await _run_google_auth_roundtrip(
        client,
        monkeypatch,
        rsa_jwk_env,
        sub="google-sub-alice-777",
        email="alice.existing@example.com",
    )
    assert direct_google[0].status_code == 200

    # 6. Existing email/password login still works
    pw_res = await client.post(
        "/api/v1/auth/login",
        json={"email": "alice.existing@example.com", "password": "AliceSecretPassword123!"},
    )
    assert pw_res.status_code == 200

    # 7. Another Google subject claiming the same email is rejected as ACCOUNT_LINK_CONFLICT
    conflict_res, _ = await _run_google_auth_roundtrip(
        client,
        monkeypatch,
        rsa_jwk_env,
        sub="google-sub-different-888",
        email="alice.existing@example.com",
    )
    assert conflict_res.status_code == 409
    assert conflict_res.json()["code"] == "ACCOUNT_LINK_CONFLICT"


@pytest.mark.asyncio
async def test_google_session_refresh_rotation_and_workspace_isolation(
    client: AsyncClient,
    monkeypatch,
    rsa_jwk_env,
):
    """Google-issued sessions support refresh-token rotation and enforce workspace isolation."""
    res_a, _ = await _run_google_auth_roundtrip(
        client,
        monkeypatch,
        rsa_jwk_env,
        sub="google-sub-iso-a",
        email="iso_a@example.com",
        mode="signup",
    )
    assert res_a.status_code == 200
    tokens_a = res_a.json()

    # Refresh token rotation works on Google-issued session
    rot_res = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": tokens_a["refresh_token"]},
    )
    assert rot_res.status_code == 200
    rotated_a = rot_res.json()
    assert rotated_a["refresh_token"] != tokens_a["refresh_token"]

    ws_a_list = await client.get(
        "/api/v1/workspaces",
        headers={"Authorization": f"Bearer {rotated_a['access_token']}"},
    )
    assert ws_a_list.status_code == 200
    ws_a_id = ws_a_list.json()[0]["id"]

    res_b, _ = await _run_google_auth_roundtrip(
        client,
        monkeypatch,
        rsa_jwk_env,
        sub="google-sub-iso-b",
        email="iso_b@example.com",
        mode="signup",
    )
    assert res_b.status_code == 200
    headers_b = {"Authorization": f"Bearer {res_b.json()['access_token']}"}

    # User B cannot access User A's personal workspace
    forbidden = await client.get(f"/api/v1/workspaces/{ws_a_id}", headers=headers_b)
    assert forbidden.status_code == 403
