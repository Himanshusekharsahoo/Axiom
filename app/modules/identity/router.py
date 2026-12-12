"""Identity and Authentication API Router."""

import uuid
from fastapi import APIRouter, Depends, Header, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import AuthenticatedSessionContext, get_current_active_user, get_db_session
from app.db.models.identity import User
from app.modules.identity.google_oauth import google_oauth_client
from app.modules.identity.schemas import (
    AccountSecurityResponse,
    GoogleAuthorizeRequest,
    GoogleAuthorizeResponse,
    GoogleCallbackRequest,
    GoogleLinkRequest,
    LogoutRequest,
    LogoutResponse,
    RefreshTokenRequest,
    TokenResponse,
    UserLoginRequest,
    UserProfileUpdateRequest,
    UserRegisterRequest,
    UserResponse,
    ChangePasswordRequest,
    SecurityMutationResponse,
    SessionListResponse,
    SessionRevocationResponse,
    LogoutAllResponse,
    UserPreferencesResetRequest,
    UserPreferencesResponse,
    UserPreferencesUpdateRequest,
)
from app.modules.identity.service import AccountLinkRequiredError, IdentityService
from app.modules.identity import preferences_service

router = APIRouter(prefix="/auth", tags=["Authentication & Identity"])


def _session_context(request: Request) -> AuthenticatedSessionContext:
    context = getattr(request.state, "auth_session", None)
    if not isinstance(context, AuthenticatedSessionContext):
        from app.core.exceptions import AuthenticationError
        raise AuthenticationError("A validated session is required")
    return context


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new user account",
)
async def register(
    data: UserRegisterRequest,
    session: AsyncSession = Depends(get_db_session),
) -> UserResponse:
    """Register a new user account with Argon2id password hashing."""
    user = await IdentityService.register_user(session, data)
    return UserResponse.model_validate(user)


@router.post(
    "/login",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    summary="Authenticate and issue JWT + Refresh Token",
)
async def login(
    data: UserLoginRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> TokenResponse:
    """Authenticate credentials and establish a rotating token family."""
    user_agent = request.headers.get("user-agent")
    ip_address = request.client.host if request.client else None
    return await IdentityService.login_user(session, data, user_agent, ip_address)


@router.post(
    "/refresh",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    summary="Rotate refresh token with 15s grace window",
)
async def refresh_token(
    data: RefreshTokenRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> TokenResponse:
    """Present a valid refresh token to receive a rotated access and refresh token pair."""
    user_agent = request.headers.get("user-agent")
    ip_address = request.client.host if request.client else None
    return await IdentityService.refresh_tokens(session, data.refresh_token, user_agent, ip_address)


@router.post(
    "/logout",
    response_model=LogoutResponse,
    status_code=status.HTTP_200_OK,
    summary="Revoke refresh token family",
)
async def logout(
    data: LogoutRequest,
    session: AsyncSession = Depends(get_db_session),
) -> LogoutResponse:
    """Revoke the active token family upon user logout."""
    await IdentityService.logout_user(session, data.refresh_token)
    return LogoutResponse(message="Successfully logged out")


@router.get(
    "/me",
    response_model=UserResponse,
    status_code=status.HTTP_200_OK,
    summary="Get current authenticated user profile",
)
async def get_me(
    current_user: User = Depends(get_current_active_user),
) -> UserResponse:
    """Return profile for the currently authenticated user."""
    return UserResponse.model_validate(current_user)


@router.get("/preferences", response_model=UserPreferencesResponse)
async def get_preferences(
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> UserPreferencesResponse:
    return await preferences_service.get_preferences(session, current_user.id)


@router.patch("/preferences", response_model=UserPreferencesResponse)
async def update_preferences(
    data: UserPreferencesUpdateRequest,
    request: Request,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> UserPreferencesResponse:
    context = _session_context(request)
    return await preferences_service.update_preferences(
        session, current_user.id, context.session_id, context.token_version, data,
    )


@router.post("/preferences/reset", response_model=UserPreferencesResponse)
async def reset_preferences(
    data: UserPreferencesResetRequest,
    request: Request,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> UserPreferencesResponse:
    context = _session_context(request)
    return await preferences_service.reset_preferences(
        session, current_user.id, context.session_id, context.token_version, data.scope,
    )


@router.patch(
    "/me",
    response_model=UserResponse,
    status_code=status.HTTP_200_OK,
    summary="Update current authenticated user display name",
)
async def update_me(
    data: UserProfileUpdateRequest,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> UserResponse:
    """Update only the authenticated user's display name."""
    user = await IdentityService.update_profile(session, current_user.id, data)
    return UserResponse.model_validate(user)


@router.get(
    "/security",
    response_model=AccountSecurityResponse,
    status_code=status.HTTP_200_OK,
    summary="Get current account authentication security summary",
)
async def get_security_summary(
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> AccountSecurityResponse:
    """Return read-only authentication method summary for the currently authenticated user."""
    return await IdentityService.get_account_security_summary(session, current_user.id)


@router.post("/change-password", response_model=SecurityMutationResponse)
async def change_password(
    data: ChangePasswordRequest,
    request: Request,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> SecurityMutationResponse:
    context = _session_context(request)
    await IdentityService.change_password(
        session, current_user.id, context.session_id, context.token_version, data, current_user.hashed_password
    )
    return SecurityMutationResponse(message="Password changed. Sign in again to continue.")


@router.get("/sessions", response_model=SessionListResponse)
async def list_sessions(
    request: Request,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> SessionListResponse:
    context = _session_context(request)
    return await IdentityService.list_sessions(session, current_user.id, context.session_id, limit, offset)


@router.delete("/sessions/{session_id}", response_model=SessionRevocationResponse)
async def revoke_session(
    session_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> SessionRevocationResponse:
    context = _session_context(request)
    return await IdentityService.revoke_session(
        session, current_user.id, context.session_id, context.token_version, session_id
    )


@router.post("/logout-all", response_model=LogoutAllResponse)
async def logout_all(
    request: Request,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> LogoutAllResponse:
    context = _session_context(request)
    return await IdentityService.logout_all(session, current_user.id, context.session_id, context.token_version)


@router.post(
    "/google/authorize",
    response_model=GoogleAuthorizeResponse,
    status_code=status.HTTP_200_OK,
    summary="Initiate Google OAuth 2.0 / OIDC authorization flow",
)
async def google_authorize(
    data: GoogleAuthorizeRequest,
) -> GoogleAuthorizeResponse:
    """Generate a Google authorization URL bound to single-use state, nonce, and PKCE."""
    result = google_oauth_client.create_authorization_request(
        mode=data.mode,
        redirect_uri=data.redirect_uri,
        return_to=data.return_to,
    )
    return GoogleAuthorizeResponse(
        authorization_url=result.authorization_url,
        state=result.state,
        state_token=result.state_token,
        expires_in=result.expires_in,
    )


@router.post(
    "/google/callback",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    summary="Verify Google OAuth callback, exchange code, and establish AXIOM session",
)
async def google_callback(
    data: GoogleCallbackRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
):
    """Validate OAuth state, exchange authorization code, verify OIDC ID token, and issue session."""
    state_payload = await google_oauth_client.verify_and_consume_state(
        data.state_token,
        data.state,
    )
    tokens = await google_oauth_client.exchange_code_for_tokens(
        code=data.code,
        redirect_uri=state_payload["redirect_uri"],
        code_verifier=state_payload["code_verifier"],
    )
    claims = await google_oauth_client.verify_id_token(
        tokens["id_token"],
        expected_nonce=state_payload["nonce"],
    )

    user_agent = request.headers.get("user-agent")
    ip_address = request.client.host if request.client else None

    try:
        return await IdentityService.authenticate_with_google(
            session,
            claims,
            user_agent=user_agent,
            ip_address=ip_address,
        )
    except AccountLinkRequiredError as link_exc:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "detail": link_exc.message,
                "code": link_exc.code,
                "link_token": link_exc.extra["link_token"],
                "email": link_exc.extra["email"],
            },
        )


@router.post(
    "/google/link",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    summary="Link verified Google identity after password confirmation",
)
async def google_link(
    data: GoogleLinkRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> TokenResponse:
    """Confirm ownership of an existing AXIOM account via password and complete Google linking."""
    user_agent = request.headers.get("user-agent")
    ip_address = request.client.host if request.client else None
    return await IdentityService.link_google_account(
        session,
        link_token=data.link_token,
        password=data.password,
        user_agent=user_agent,
        ip_address=ip_address,
    )
