"""Identity and Authentication Service Layer."""

import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple
from sqlalchemy import and_, case, func, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import (
    AppException,
    AuthenticationError,
    AuthorizationError,
    ConflictError,
    NotFoundError,
    TokenReuseDetectedError,
)
from app.core.security import (
    create_access_token,
    decrypt_token_pair,
    encrypt_token_pair,
    generate_random_token,
    hash_password,
    hash_token,
    verify_password,
    decode_access_token,
)
from app.db.models.identity import RefreshTokenRecord, User, UserIdentity
from app.services.event_stream import get_async_redis_client
from app.modules.identity.google_oauth import GoogleUserClaims, google_oauth_client
from app.modules.identity.schemas import (
    AccountSecurityResponse,
    AuthMethod,
    LinkedGoogleIdentitySummary,
    TokenResponse,
    UserLoginRequest,
    UserProfileUpdateRequest,
    UserRegisterRequest,
    ChangePasswordRequest,
    SessionItem,
    SessionListResponse,
    SessionRevocationResponse,
    LogoutAllResponse,
)
from app.modules.workspaces.schemas import WorkspaceCreate
from app.modules.workspaces.service import WorkspaceService

logger = logging.getLogger("storm_ai.auth")


class AccountLinkRequiredError(ConflictError):
    """Raised when a verified Google email matches an existing unlinked account."""

    def __init__(self, *, link_token: str, email: str) -> None:
        super().__init__(
            detail=(
                "An account with this email already exists. "
                "Please confirm your existing password to link your Google account."
            ),
            error_code="ACCOUNT_LINK_REQUIRED",
        )
        self.extra = {"link_token": link_token, "email": email}


class IdentityService:
    """Service handling user accounts and rotating refresh token lifecycle."""

    @staticmethod
    async def _issue_session_tokens(
        session: AsyncSession,
        user: User,
        user_agent: Optional[str] = None,
        ip_address: Optional[str] = None,
    ) -> TokenResponse:
        """Issue a new access token and rotating refresh token family for a verified user."""
        expires_in = settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60
        refresh_token = generate_random_token()
        token_hash = hash_token(refresh_token)

        family_id = uuid.uuid4()
        locked_user = await IdentityService._lock_user(session, user.id)
        if locked_user is None or locked_user.deleted_at is not None or not locked_user.is_active:
            raise AuthenticationError("User is inactive or not found")
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)

        record = RefreshTokenRecord(
            user_id=locked_user.id,
            token_hash=token_hash,
            family_id=family_id,
            expires_at=expires_at,
            user_agent=user_agent[:255] if user_agent else None,
            ip_address=ip_address[:45] if ip_address else None,
        )
        session.add(record)
        access_token = create_access_token(
            subject=str(locked_user.id),
            session_id=str(family_id), token_version=locked_user.token_version,
        )
        await session.commit()

        return TokenResponse(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_in=expires_in,
        )

    @staticmethod
    async def _ensure_personal_workspace(session: AsyncSession, user: User) -> None:
        """Create a personal workspace for the user if they have no active workspaces."""
        existing = await WorkspaceService.list_user_workspaces(session, user)
        if existing:
            return
        await WorkspaceService.create_workspace(
            session,
            user,
            WorkspaceCreate(
                name="Personal Workspace",
                slug=f"personal-{user.id.hex[:12]}",
                organization_id=None,
            ),
        )

    @staticmethod
    async def register_user(
        session: AsyncSession,
        data: UserRegisterRequest,
    ) -> User:
        """Register a new user account with Argon2id password hashing."""
        existing_stmt = select(User).where(User.email == data.email.lower().strip())
        res = await session.execute(existing_stmt)
        if res.scalar_one_or_none() is not None:
            raise ConflictError(f"User with email '{data.email}' already exists")

        hashed_pw = hash_password(data.password)
        user = User(
            email=data.email.lower().strip(),
            hashed_password=hashed_pw,
            full_name=data.full_name,
            is_active=True,
            is_verified=False,
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        return user

    @staticmethod
    async def login_user(
        session: AsyncSession,
        data: UserLoginRequest,
        user_agent: Optional[str] = None,
        ip_address: Optional[str] = None,
    ) -> TokenResponse:
        """Authenticate user and issue new access/refresh token family."""
        stmt = select(User).where(User.email == data.email.lower().strip(), User.deleted_at.is_(None))
        res = await session.execute(stmt)
        user = res.scalar_one_or_none()

        if user is None or not user.hashed_password or not verify_password(data.password, user.hashed_password):
            raise AuthenticationError("Invalid email or password")

        if not user.is_active:
            raise AuthenticationError("User account is inactive")

        verified_hash = user.hashed_password
        locked_user = await IdentityService._lock_user(session, user.id)
        if locked_user is None or not locked_user.is_active or locked_user.deleted_at is not None or locked_user.hashed_password != verified_hash:
            raise AuthenticationError("Invalid email or password")
        return await IdentityService._issue_session_tokens(session, locked_user, user_agent=user_agent, ip_address=ip_address)

    @staticmethod
    async def authenticate_with_google(
        session: AsyncSession,
        claims: GoogleUserClaims,
        user_agent: Optional[str] = None,
        ip_address: Optional[str] = None,
    ) -> TokenResponse:
        """Authenticate or register an individual user from verified Google OIDC claims.

        Enforces strict account-linking security: never auto-links an existing email/password
        account purely on email match.
        """
        identity_stmt = select(UserIdentity).where(
            UserIdentity.provider == "google",
            UserIdentity.provider_subject == claims.sub,
            UserIdentity.deleted_at.is_(None),
        )
        identity_res = await session.execute(identity_stmt)
        existing_identity = identity_res.scalar_one_or_none()

        if existing_identity is not None:
            user_stmt = select(User).where(
                User.id == existing_identity.user_id,
                User.deleted_at.is_(None),
            )
            user = (await session.execute(user_stmt)).scalar_one_or_none()
            if user is None:
                raise AuthenticationError("Linked user account not found")
            user = await IdentityService._lock_user(session, user.id)
            if user is None or user.deleted_at is not None:
                raise AuthenticationError("Linked user account not found")
            if not user.is_active:
                raise AuthenticationError("User account is inactive")

            if existing_identity.provider_email != claims.email or not existing_identity.email_verified:
                existing_identity.provider_email = claims.email
                existing_identity.email_verified = True
                session.add(existing_identity)
                await session.commit()

            await IdentityService._ensure_personal_workspace(session, user)
            return await IdentityService._issue_session_tokens(
                session, user, user_agent=user_agent, ip_address=ip_address
            )

        # No existing Google identity for this sub; check if an account already uses this email.
        email_stmt = select(User).where(
            User.email == claims.email,
            User.deleted_at.is_(None),
        )
        existing_user = (await session.execute(email_stmt)).scalar_one_or_none()

        if existing_user is not None:
            if not existing_user.is_active:
                raise AuthenticationError("User account is inactive")

            existing_google_link_stmt = select(UserIdentity).where(
                UserIdentity.user_id == existing_user.id,
                UserIdentity.provider == "google",
                UserIdentity.deleted_at.is_(None),
            )
            existing_google_link = (await session.execute(existing_google_link_stmt)).scalar_one_or_none()
            if existing_google_link is not None:
                raise ConflictError(
                    "A different Google account is already linked to this email address.",
                    error_code="ACCOUNT_LINK_CONFLICT",
                )

            if not existing_user.hashed_password:
                raise ConflictError(
                    "This account cannot be linked using password verification.",
                    error_code="ACCOUNT_LINK_CONFLICT",
                )

            link_token = google_oauth_client.create_link_token(
                user_id=existing_user.id,
                provider_subject=claims.sub,
                provider_email=claims.email,
            )
            raise AccountLinkRequiredError(link_token=link_token, email=existing_user.email)

        # New individual Google user: create user + verified identity + personal workspace.
        new_user = User(
            email=claims.email,
            hashed_password=None,
            full_name=claims.full_name,
            is_active=True,
            is_verified=True,
        )
        session.add(new_user)
        try:
            await session.flush()
            new_identity = UserIdentity(
                user_id=new_user.id,
                provider="google",
                provider_subject=claims.sub,
                provider_email=claims.email,
                email_verified=True,
            )
            session.add(new_identity)
            await session.commit()
            await session.refresh(new_user)
        except IntegrityError as exc:
            await session.rollback()
            raise ConflictError(
                "An account or Google identity conflict occurred during registration.",
                error_code="GOOGLE_IDENTITY_CONFLICT",
            ) from exc

        await IdentityService._ensure_personal_workspace(session, new_user)
        return await IdentityService._issue_session_tokens(
            session, new_user, user_agent=user_agent, ip_address=ip_address
        )

    @staticmethod
    async def link_google_account(
        session: AsyncSession,
        *,
        link_token: str,
        password: str,
        user_agent: Optional[str] = None,
        ip_address: Optional[str] = None,
    ) -> TokenResponse:
        """Link a verified Google identity to an existing account after password proof of ownership."""
        payload = await google_oauth_client.verify_and_consume_link_token(link_token)
        try:
            target_user_id = uuid.UUID(payload["user_id"])
        except (KeyError, ValueError, TypeError) as exc:
            raise AuthenticationError("Invalid account linking user reference", error_code="INVALID_LINK_TOKEN") from exc

        provider_subject = str(payload["provider_subject"])
        provider_email = str(payload.get("provider_email") or "").lower().strip()

        user_stmt = select(User).where(
            User.id == target_user_id,
            User.deleted_at.is_(None),
        )
        user = (await session.execute(user_stmt)).scalar_one_or_none()
        if user is None or not user.is_active:
            raise AuthenticationError("User account is inactive or not found")

        if not user.hashed_password or not verify_password(password, user.hashed_password):
            raise AuthenticationError("Invalid password for account linking")
        verified_password_hash = user.hashed_password
        user = await IdentityService._lock_user(session, user.id)
        if (user is None or user.deleted_at is not None or not user.is_active
                or user.hashed_password != verified_password_hash):
            raise AuthenticationError("Invalid password for account linking")

        # Prevent duplicate or cross-user identity mappings
        dup_sub_stmt = select(UserIdentity).where(
            UserIdentity.provider == "google",
            UserIdentity.provider_subject == provider_subject,
            UserIdentity.deleted_at.is_(None),
        )
        existing_sub = (await session.execute(dup_sub_stmt)).scalar_one_or_none()
        if existing_sub is not None:
            if existing_sub.user_id != user.id:
                raise ConflictError(
                    "This Google account is already linked to another user.",
                    error_code="ACCOUNT_LINK_CONFLICT",
                )
        else:
            existing_user_google = (
                await session.execute(
                    select(UserIdentity).where(
                        UserIdentity.user_id == user.id,
                        UserIdentity.provider == "google",
                        UserIdentity.deleted_at.is_(None),
                    )
                )
            ).scalar_one_or_none()
            if existing_user_google is not None:
                raise ConflictError(
                    "A different Google account is already linked to this user.",
                    error_code="ACCOUNT_LINK_CONFLICT",
                )

            identity = UserIdentity(
                user_id=user.id,
                provider="google",
                provider_subject=provider_subject,
                provider_email=provider_email or user.email,
                email_verified=True,
            )
            session.add(identity)
            try:
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                raise ConflictError(
                    "Unable to link Google identity due to an existing mapping conflict.",
                    error_code="ACCOUNT_LINK_CONFLICT",
                ) from exc

        await IdentityService._ensure_personal_workspace(session, user)
        return await IdentityService._issue_session_tokens(
            session, user, user_agent=user_agent, ip_address=ip_address
        )

    @staticmethod
    async def refresh_tokens(
        session: AsyncSession,
        refresh_token_raw: str,
        user_agent: Optional[str] = None,
        ip_address: Optional[str] = None,
    ) -> TokenResponse:
        """Rotate a refresh token under the account-then-family lock order."""
        token_hash = hash_token(refresh_token_raw)
        reference = (await session.execute(select(RefreshTokenRecord).where(
            RefreshTokenRecord.token_hash == token_hash
        ))).scalar_one_or_none()
        if reference is None:
            raise AuthenticationError("Invalid or unknown refresh token")
        user = await IdentityService._lock_user(session, reference.user_id)
        if user is None or user.deleted_at is not None or not user.is_active:
            raise AuthenticationError("User is inactive or not found")
        family = await IdentityService._lock_family(session, user.id, reference.family_id)
        record = next((item for item in family if item.token_hash == token_hash), None)
        if record is None:
            raise AuthenticationError("Invalid or unknown refresh token")
        now = datetime.now(timezone.utc)
        head = IdentityService._valid_family_head(family, now)
        if record.is_revoked:
            raise TokenReuseDetectedError("Refresh token family has been revoked")
        if record.rotated_at is not None:
            rotated_at = record.rotated_at.replace(tzinfo=timezone.utc) if record.rotated_at.tzinfo is None else record.rotated_at
            elapsed = (now - rotated_at).total_seconds()
            if 0 <= elapsed <= settings.REFRESH_TOKEN_GRACE_PERIOD_SECONDS and head and record.successor_encrypted_pair:
                try:
                    access, refresh = decrypt_token_pair(record.successor_encrypted_pair)
                    claims = decode_access_token(access)
                    if claims.get("sub") == str(user.id) and claims.get("sid") == str(record.family_id) and claims.get("tv") == user.token_version:
                        return TokenResponse(access_token=access, refresh_token=refresh,
                                             expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60)
                except Exception as exc:
                    logger.warning("Grace-window replay rejected (%s)", type(exc).__name__)
                await session.execute(update(RefreshTokenRecord).where(
                    RefreshTokenRecord.user_id == user.id,
                    RefreshTokenRecord.family_id == record.family_id,
                ).values(is_revoked=True))
                await session.commit()
                raise AuthenticationError("The session must be re-established")
            await session.execute(update(RefreshTokenRecord).where(
                RefreshTokenRecord.user_id == user.id,
                RefreshTokenRecord.family_id == record.family_id,
            ).values(is_revoked=True))
            await session.commit()
            raise TokenReuseDetectedError("Expired refresh token reuse detected. Family revoked.")
        if head is None or head.id != record.id:
            raise AuthenticationError("Refresh token family is no longer valid")

        refresh = generate_random_token()
        refresh_hash = hash_token(refresh)
        access = create_access_token(
            str(user.id), session_id=str(record.family_id), token_version=user.token_version
        )
        record.rotated_at = now
        record.successor_token_hash = refresh_hash
        record.successor_encrypted_pair = encrypt_token_pair(access, refresh)
        # Flush the previous head's rotation before inserting its successor.
        await session.flush()
        session.add(RefreshTokenRecord(
            user_id=user.id,
            token_hash=refresh_hash,
            family_id=record.family_id,
            expires_at=now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
            user_agent=user_agent[:255] if user_agent else None,
            ip_address=ip_address[:45] if ip_address else None,
        ))
        await session.commit()
        return TokenResponse(access_token=access, refresh_token=refresh,
                             expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60)

    @staticmethod
    async def logout_user(session: AsyncSession, refresh_token_raw: str) -> None:
        """Revoke the token family associated with the provided refresh token."""
        token_hash = hash_token(refresh_token_raw)
        reference = (await session.execute(select(RefreshTokenRecord).where(
            RefreshTokenRecord.token_hash == token_hash
        ))).scalar_one_or_none()
        if reference:
            user = await IdentityService._lock_user(session, reference.user_id)
            if user is None:
                return
            await IdentityService._lock_family(session, user.id, reference.family_id)
            await session.execute(
                update(RefreshTokenRecord)
                .where(RefreshTokenRecord.user_id == user.id, RefreshTokenRecord.family_id == reference.family_id)
                .values(is_revoked=True)
            )
            await session.commit()

    @staticmethod
    async def _reserve_password_attempt(user_id: uuid.UUID) -> None:
        """Reserve an account-scoped attempt atomically; never fail open on Redis errors."""
        client = None
        try:
            client = get_async_redis_client()
            count = await client.eval(
                "local n=redis.call('INCR',KEYS[1]); if n==1 then redis.call('EXPIRE',KEYS[1],ARGV[1]) end; return n",
                1,
                f"axiom:auth:password-change:{user_id}",
                900,
            )
            count = int(count)
        except Exception as exc:
            raise AppException(503, "Password change is temporarily unavailable", "PASSWORD_CHANGE_UNAVAILABLE") from exc
        finally:
            if client is not None:
                try:
                    await client.aclose()
                except Exception:
                    # Closing a pooled client must not erase the throttle result.
                    logger.warning("Password-change limiter Redis client close failed")
        if count > 5:
            raise AppException(429, "Too many password change attempts. Try again later.",
                               "PASSWORD_CHANGE_RATE_LIMITED", headers={"Retry-After": "900"})

    @staticmethod
    async def change_password(
        session: AsyncSession, user_id: uuid.UUID, family_id: uuid.UUID, token_version: int,
        data: ChangePasswordRequest, current_password_hash: Optional[str],
    ) -> None:
        await IdentityService._reserve_password_attempt(user_id)
        if not current_password_hash:
            raise AppException(409, "This account does not have a password configured", "PASSWORD_NOT_CONFIGURED")
        if not verify_password(data.current_password, current_password_hash):
            raise AppException(400, "Current password is incorrect", "INVALID_CURRENT_PASSWORD")
        if data.current_password == data.new_password:
            raise AppException(400, "New password must differ from the current password", "PASSWORD_UNCHANGED")
        new_hash = hash_password(data.new_password)
        try:
            user = await IdentityService._lock_user(session, user_id)
            if user is None or user.deleted_at is not None or not user.is_active:
                raise AuthenticationError("Authenticated account is no longer available")
            if user.token_version != token_version or user.hashed_password != current_password_hash:
                raise AppException(409, "Account credentials changed; sign in again", "AUTH_STATE_CHANGED")
            await IdentityService._require_session_locked(session, user, family_id, token_version)
            await IdentityService._lock_account_tokens(session, user_id)
            now = datetime.now(timezone.utc)
            user.hashed_password = new_hash
            user.token_version += 1
            user.updated_at = now
            await session.execute(update(RefreshTokenRecord).where(
                RefreshTokenRecord.user_id == user_id,
                RefreshTokenRecord.is_revoked.is_(False),
            ).values(is_revoked=True))
            await session.commit()
        except Exception:
            await session.rollback()
            raise

    @staticmethod
    def _client_label(user_agent: Optional[str]) -> Optional[str]:
        if not user_agent or len(user_agent) > 255:
            return None
        browser = next((name for pattern, name in (
            (r"Edg/", "Edge"), (r"Firefox/", "Firefox"), (r"Chrome/", "Chrome"), (r"Safari/", "Safari")
        ) if re.search(pattern, user_agent)), None)
        platform = next((name for pattern, name in (
            (r"Windows NT", "Windows"), (r"Macintosh|Mac OS X", "macOS"),
            (r"Android", "Android"), (r"iPhone|iPad", "iOS"), (r"Linux", "Linux"),
        ) if re.search(pattern, user_agent)), None)
        return " · ".join(part for part in (browser, platform) if part) or "Unknown client"

    @staticmethod
    async def list_sessions(
        session: AsyncSession, user_id: uuid.UUID, current_family: uuid.UUID,
        limit: int = 50, offset: int = 0,
    ) -> SessionListResponse:
        now = datetime.now(timezone.utc)
        head = RefreshTokenRecord.rotated_at.is_(None)
        revoked_count = func.sum(case((RefreshTokenRecord.is_revoked.is_(True), 1), else_=0))
        unrotated_count = func.sum(case((head, 1), else_=0))
        valid_head_count = func.sum(case((
            head & RefreshTokenRecord.is_revoked.is_(False) & (RefreshTokenRecord.expires_at > now), 1
        ), else_=0))
        grouped = select(
            RefreshTokenRecord.family_id.label("family_id"),
            func.min(RefreshTokenRecord.created_at).label("created_at"),
            func.max(RefreshTokenRecord.created_at).label("last_refreshed_at"),
            func.max(case((head, RefreshTokenRecord.expires_at), else_=None)).label("expires_at"),
            func.max(case((head, RefreshTokenRecord.user_agent), else_=None)).label("user_agent"),
        ).where(RefreshTokenRecord.user_id == user_id).group_by(RefreshTokenRecord.family_id).having(
            revoked_count == 0, unrotated_count == 1, valid_head_count == 1,
        ).subquery()
        total = int(await session.scalar(select(func.count()).select_from(grouped)) or 0)
        rows = (await session.execute(select(grouped).order_by(
            case((grouped.c.family_id == current_family, 0), else_=1),
            grouped.c.last_refreshed_at.desc(), grouped.c.family_id.asc(),
        ).limit(limit).offset(offset))).all()
        items = [SessionItem(
            session_id=row.family_id,
            is_current=row.family_id == current_family,
            created_at=row.created_at,
            last_refreshed_at=row.last_refreshed_at,
            expires_at=row.expires_at,
            client_label=IdentityService._client_label(row.user_agent),
        ) for row in rows]
        has_more = total > offset + len(items)
        return SessionListResponse(
            items=items, total=total, limit=limit, offset=offset, has_more=has_more,
            truncated=has_more, next_offset=(offset + len(items) if has_more else None),
        )

    @staticmethod
    async def revoke_session(
        session: AsyncSession, user_id: uuid.UUID, current_family: uuid.UUID,
        token_version: int, target_family: uuid.UUID,
    ) -> SessionRevocationResponse:
        try:
            user = await IdentityService._lock_user(session, user_id)
            if user is None:
                raise AuthenticationError("Authenticated account is unavailable")
            await IdentityService._require_session_locked(session, user, current_family, token_version)
            await IdentityService._lock_account_tokens(session, user_id)
            target = await IdentityService._lock_family(session, user_id, target_family)
            if not target:
                raise NotFoundError("Session not found")
            await session.execute(update(RefreshTokenRecord).where(
                RefreshTokenRecord.user_id == user_id,
                RefreshTokenRecord.family_id == target_family,
            ).values(is_revoked=True))
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        return SessionRevocationResponse(
            session_id=target_family, revoked_current=target_family == current_family,
            message="Session revoked",
        )

    @staticmethod
    async def logout_all(
        session: AsyncSession, user_id: uuid.UUID, current_family: uuid.UUID, token_version: int
    ) -> LogoutAllResponse:
        try:
            user = await IdentityService._lock_user(session, user_id)
            if user is None:
                raise AuthenticationError("Authenticated account is unavailable")
            await IdentityService._require_session_locked(session, user, current_family, token_version)
            now = datetime.now(timezone.utc)
            eligible = select(RefreshTokenRecord.family_id).where(
                RefreshTokenRecord.user_id == user_id
            ).group_by(RefreshTokenRecord.family_id).having(
                func.sum(case((RefreshTokenRecord.is_revoked.is_(True), 1), else_=0)) == 0,
                func.sum(case((RefreshTokenRecord.rotated_at.is_(None), 1), else_=0)) == 1,
                func.sum(case((RefreshTokenRecord.rotated_at.is_(None)
                               & (RefreshTokenRecord.expires_at > now), 1), else_=0)) == 1,
            )
            count = int(await session.scalar(select(func.count()).select_from(eligible.subquery())) or 0)
            await session.execute(update(RefreshTokenRecord).where(
                RefreshTokenRecord.user_id == user_id,
            ).values(is_revoked=True))
            user.token_version += 1
            user.updated_at = now
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        return LogoutAllResponse(sessions_revoked=count, message="All active sessions revoked; sign in again")

    @staticmethod
    async def update_profile(
        session: AsyncSession,
        user_id: uuid.UUID,
        data: UserProfileUpdateRequest,
    ) -> User:
        """Update only the authenticated, active, non-deleted user's display name."""
        stmt = select(User).where(User.id == user_id)
        user = (await session.execute(stmt)).scalar_one_or_none()

        if user is None or user.deleted_at is not None:
            raise AuthenticationError("User account not found")
        if not user.is_active:
            raise AuthorizationError("User account is inactive or disabled")

        if user.full_name == data.full_name:
            return user

        user.full_name = data.full_name
        user.updated_at = datetime.now(timezone.utc)
        session.add(user)
        try:
            await session.commit()
            await session.refresh(user)
        except SQLAlchemyError as exc:
            await session.rollback()
            logger.error("Profile update database failure for user_id=%s", user_id)
            raise AppException(
                status_code=500,
                detail="Unable to update profile",
                error_code="INTERNAL_ERROR",
            ) from exc
        return user

    @staticmethod
    async def get_account_security_summary(
        session: AsyncSession,
        user_id: uuid.UUID,
    ) -> AccountSecurityResponse:
        """Build an authoritative read-only summary of configured authentication methods."""
        has_password_expr = case(
            (
                and_(
                    User.hashed_password.is_not(None),
                    User.hashed_password != "",
                ),
                True,
            ),
            else_=False,
        ).label("has_password")

        try:
            user_row = (
                await session.execute(
                    select(
                        has_password_expr,
                        User.is_active,
                        User.deleted_at,
                    ).where(User.id == user_id)
                )
            ).one_or_none()
        except SQLAlchemyError as exc:
            logger.error("Security summary user query failure for user_id=%s", user_id)
            raise AppException(
                status_code=500,
                detail="Unable to load account security summary",
                error_code="INTERNAL_ERROR",
            ) from exc

        if user_row is None or user_row.deleted_at is not None:
            raise AuthenticationError("User account not found")
        if not user_row.is_active:
            raise AuthorizationError("User account is inactive or disabled")

        try:
            google_row = (
                await session.execute(
                    select(
                        UserIdentity.provider_email,
                        UserIdentity.email_verified,
                    )
                    .where(
                        UserIdentity.user_id == user_id,
                        UserIdentity.provider == "google",
                        UserIdentity.deleted_at.is_(None),
                    )
                    .limit(1)
                )
            ).one_or_none()
        except SQLAlchemyError as exc:
            logger.error("Security summary identity query failure for user_id=%s", user_id)
            raise AppException(
                status_code=500,
                detail="Unable to load account security summary",
                error_code="INTERNAL_ERROR",
            ) from exc

        has_password = bool(user_row.has_password)
        google_linked = google_row is not None
        auth_methods: List[AuthMethod] = []
        if has_password:
            auth_methods.append("password")
        if google_linked:
            auth_methods.append("google")

        google_summary = (
            LinkedGoogleIdentitySummary(
                email=google_row.provider_email,
                email_verified=bool(google_row.email_verified),
            )
            if google_row is not None
            else None
        )

        return AccountSecurityResponse(
            has_password=has_password,
            google_linked=google_linked,
            auth_methods=auth_methods,
            google=google_summary,
        )
    @staticmethod
    async def _lock_user(session: AsyncSession, user_id: uuid.UUID) -> Optional[User]:
        """Acquire the first lock in the auth mutation order and reload authoritative state."""
        return (await session.execute(
            select(User).where(User.id == user_id).with_for_update().execution_options(populate_existing=True)
        )).scalar_one_or_none()

    @staticmethod
    async def _lock_family(
        session: AsyncSession, user_id: uuid.UUID, family_id: uuid.UUID
    ) -> list[RefreshTokenRecord]:
        return list((await session.scalars(
            select(RefreshTokenRecord).where(
                RefreshTokenRecord.user_id == user_id,
                RefreshTokenRecord.family_id == family_id,
            ).order_by(RefreshTokenRecord.id).with_for_update().execution_options(populate_existing=True)
        )).all())

    @staticmethod
    async def _lock_account_tokens(session: AsyncSession, user_id: uuid.UUID) -> list[RefreshTokenRecord]:
        return list((await session.scalars(
            select(RefreshTokenRecord).where(RefreshTokenRecord.user_id == user_id)
            .order_by(RefreshTokenRecord.id).with_for_update().execution_options(populate_existing=True)
        )).all())

    @staticmethod
    def _valid_family_head(records: list[RefreshTokenRecord], now: datetime) -> Optional[RefreshTokenRecord]:
        if not records or any(record.is_revoked for record in records):
            return None
        def is_unexpired(record: RefreshTokenRecord) -> bool:
            expires_at = record.expires_at
            if expires_at.tzinfo is None:
                # SQLite test adapters may drop timezone metadata; PostgreSQL stores timestamptz.
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            return expires_at > now

        heads = [record for record in records if record.rotated_at is None and is_unexpired(record)]
        unrotated = [record for record in records if record.rotated_at is None]
        return heads[0] if len(heads) == 1 and len(unrotated) == 1 else None

    @staticmethod
    async def _require_session_locked(
        session: AsyncSession, user: User, family_id: uuid.UUID, token_version: int
    ) -> list[RefreshTokenRecord]:
        if user.deleted_at is not None or not user.is_active or user.token_version != token_version:
            raise AuthenticationError("Authenticated session is no longer valid")
        records = await IdentityService._lock_family(session, user.id, family_id)
        if IdentityService._valid_family_head(records, datetime.now(timezone.utc)) is None:
            raise AuthenticationError("Authenticated session is no longer valid")
        return records

