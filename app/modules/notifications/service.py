"""Account-scoped notification inbox queries, cursor pagination, and read-state service."""

from __future__ import annotations

import base64
import binascii
from datetime import datetime, timezone
import hashlib
import hmac
import json
import logging
import re
from typing import NoReturn, Optional
import uuid

from sqlalchemy import and_, case, func, or_, select, text, tuple_, update
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import AuthenticatedSessionContext
from app.core.config import settings
from app.core.exceptions import (
    AppException,
    AuthenticationError,
    AuthorizationError,
    BadRequestError,
    NotFoundError,
)
from app.core.security import generate_workspace_capability
from app.db.models.activity import ActivityEvent
from app.db.models.documents import Document
from app.db.models.identity import RefreshTokenRecord, User
from app.db.models.notifications import UserNotification
from app.db.models.research import ResearchJob
from app.db.models.workspaces import Workspace, WorkspaceMember
from app.db.session import set_workspace_context
from app.modules.notifications.domain import (
    NOTIFICATION_EVENT_CATEGORY_MAP,
    NOTIFICATION_EVENT_RESOURCE_TYPE_MAP,
    NOTIFICATION_V1_EVENT_TYPES,
    set_authenticated_account_context,
)
from app.modules.notifications.schemas import (
    NotificationItem,
    NotificationListingRequest,
    NotificationListingResponse,
    NotificationMarkAllReadResponse,
    NotificationMarkReadResponse,
    NotificationNavigationTarget,
    NotificationStateResponse,
    NotificationUnreadCountResponse,
)

logger = logging.getLogger("storm_ai.notifications")

_MAX_CURSOR_ENCODED = 768
_MAX_CURSOR_DECODED = 512
_FAILURE_CODES = frozenset({"validation", "provider", "timeout", "storage", "unsupported", "other"})


def _dialect_name(session: AsyncSession) -> str:
    bind = getattr(session, "bind", None) or getattr(session, "engine", None)
    return bind.dialect.name if bind is not None else "postgresql"


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _safe_resource_label(value: object) -> Optional[str]:
    if not isinstance(value, str):
        return None
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", value)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return None
    return cleaned[:255]


def _safe_failure_code(event_type: str, schema_version: int, value: object) -> Optional[str]:
    if event_type != "research.failed" or schema_version != 1 or not isinstance(value, dict):
        return None
    if set(value) != {"failure_code"}:
        return None
    code = value.get("failure_code")
    if isinstance(code, str) and code in _FAILURE_CODES:
        return code
    return None


def _cursor_context(user_id: uuid.UUID, request: NotificationListingRequest) -> str:
    payload = {
        "v": 1,
        "user_id": str(user_id).lower(),
        "read_status": request.read_status,
        "category": request.category,
        "event_type": request.event_type,
        "workspace_id": str(request.workspace_id).lower() if request.workspace_id else None,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _encode_cursor(created_at: datetime, notification_id: uuid.UUID, context_hash: str) -> str:
    timestamp = _utc(created_at).isoformat(timespec="microseconds").replace("+00:00", "Z")
    raw = json.dumps(
        {
            "v": 1,
            "t": timestamp,
            "id": str(notification_id).lower(),
            "context": context_hash,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(
    cursor: str | None,
    *,
    expected_context: str,
) -> tuple[datetime, uuid.UUID] | None:
    if cursor is None:
        return None
    try:
        if not cursor or len(cursor) > _MAX_CURSOR_ENCODED:
            raise ValueError("cursor size")
        raw = base64.b64decode(
            cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True
        )
        if len(raw) > _MAX_CURSOR_DECODED:
            raise ValueError("decoded cursor size")
        payload = json.loads(raw)
        if not isinstance(payload, dict) or set(payload) != {"v", "t", "id", "context"}:
            raise ValueError("cursor structure")
        if type(payload["v"]) is not int or payload["v"] != 1:
            raise ValueError("cursor version")
        if not isinstance(payload["context"], str) or not hmac.compare_digest(
            payload["context"], expected_context
        ):
            raise ValueError("cursor context mismatch")
        if not isinstance(payload["t"], str) or not isinstance(payload["id"], str):
            raise ValueError("cursor boundary types")
        created_at = datetime.fromisoformat(payload["t"].replace("Z", "+00:00"))
        if created_at.tzinfo is None or created_at.utcoffset() is None:
            raise ValueError("cursor timestamp timezone")
        return created_at.astimezone(timezone.utc), uuid.UUID(payload["id"])
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        binascii.Error,
        json.JSONDecodeError,
    ) as exc:
        raise BadRequestError(
            "Notification cursor is invalid for this request",
            "INVALID_NOTIFICATION_CURSOR",
        ) from exc


def _raise_sanitized_db_error(exc: SQLAlchemyError) -> NoReturn:
    orig = getattr(exc, "orig", None)
    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    logger.warning(
        "Notification persistence error (error_type=%s sqlstate=%s)",
        type(exc).__name__,
        sqlstate,
    )
    if isinstance(exc, DBAPIError) and sqlstate == "42501":
        raise AuthorizationError("Not authorized for notification access") from exc
    raise AppException(
        500,
        "Unable to process notification request",
        "NOTIFICATION_SERVICE_ERROR",
    ) from exc


class NotificationContextUnavailableError(AppException):
    """Raised when notification account-context infrastructure is positively unavailable."""

    def __init__(
        self,
        detail: str = "Notification service context is temporarily unavailable",
    ) -> None:
        super().__init__(
            status_code=503,
            detail=detail,
            error_code="NOTIFICATION_CONTEXT_UNAVAILABLE",
        )


def _is_context_infra_db_error(exc: SQLAlchemyError) -> bool:
    if isinstance(exc, (OperationalError, InterfaceError)):
        return True
    orig = getattr(exc, "orig", None)
    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    if not isinstance(sqlstate, str):
        return False
    return (
        sqlstate in {"42883", "42501", "3F000"}
        or sqlstate.startswith("08")
        or sqlstate.startswith("57P")
    )


async def _classify_account_context_rejection(
    session: AsyncSession,
    auth_session: AuthenticatedSessionContext,
) -> Exception:
    """Distinguish positively detected infra failures (503) from fail-closed 401 rejections."""
    try:
        session_role = await session.scalar(text("SELECT session_user"))
        if session_role != "storm_app":
            logger.warning(
                "Notification account context unavailable: unexpected PostgreSQL session_user (%s)",
                session_role,
            )
            return NotificationContextUnavailableError()

        user_verifier = (
            await session.execute(
                text("""
                    SELECT p.prosecdef,
                           pg_catalog.has_function_privilege(session_user, p.oid, 'EXECUTE') AS can_execute
                      FROM pg_catalog.pg_proc p
                      JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
                     WHERE n.nspname = 'public'
                       AND p.proname = 'current_authorized_user_id'
                       AND p.pronargs = 0
                """)
            )
        ).first()
        core_verifier = (
            await session.execute(
                text("""
                    SELECT p.prosecdef
                      FROM pg_catalog.pg_proc p
                      JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
                     WHERE n.nspname = 'private_security'
                       AND p.proname = 'verified_account_context'
                       AND p.pronargs = 0
                """)
            )
        ).first()
        if (
            user_verifier is None
            or not bool(user_verifier[0])
            or not bool(user_verifier[1])
            or core_verifier is None
            or not bool(core_verifier[0])
        ):
            logger.warning(
                "Notification account context unavailable: PostgreSQL account-context verifier missing or inaccessible"
            )
            return NotificationContextUnavailableError()

        if not settings.DATABASE_RLS_HMAC_SECRET:
            logger.warning("Notification account context unavailable: DATABASE_RLS_HMAC_SECRET is unset")
            return NotificationContextUnavailableError()

        try:
            probe_ws = uuid.uuid4()
            ws_token, ws_exp, ws_nonce, ws_kid = generate_workspace_capability(
                probe_ws,
                settings.DATABASE_RLS_HMAC_SECRET,
                settings.DATABASE_RLS_KEY_ID,
            )
        except (ValueError, TypeError) as exc:
            logger.warning(
                "Notification account context unavailable: invalid HMAC configuration (%s)",
                type(exc).__name__,
            )
            return NotificationContextUnavailableError()

        await session.execute(
            text("""
                SELECT pg_catalog.set_config('app.current_workspace_id', :ws, true),
                       pg_catalog.set_config('app.workspace_capability_token', :tok, true),
                       pg_catalog.set_config('app.workspace_token_expiry', :exp, true),
                       pg_catalog.set_config('app.workspace_token_nonce', :nonce, true),
                       pg_catalog.set_config('app.workspace_key_id', :kid, true)
            """),
            {"ws": str(probe_ws), "tok": ws_token, "exp": ws_exp, "nonce": ws_nonce, "kid": ws_kid},
        )
        verified_ws = await session.scalar(text("SELECT public.current_authorized_workspace_id()"))
        if verified_ws != probe_ws:
            logger.warning(
                "Notification account context unavailable: HMAC parity mismatch against PostgreSQL key store"
            )
            return NotificationContextUnavailableError()

        # Check persisted account and refresh-family state to document whether a rejection
        # was a concurrent auth revocation or an ambiguous verifier NULL (both fail closed as 401).
        user_ok = bool(
            await session.scalar(
                select(User.id).where(
                    User.id == auth_session.user_id,
                    User.deleted_at.is_(None),
                    User.is_active.is_(True),
                    User.token_version == auth_session.token_version,
                )
            )
        )
        family_row = (
            await session.execute(
                select(
                    func.count(RefreshTokenRecord.id),
                    func.sum(case((RefreshTokenRecord.is_revoked.is_(True), 1), else_=0)),
                    func.sum(case((RefreshTokenRecord.rotated_at.is_(None), 1), else_=0)),
                    func.sum(
                        case(
                            (
                                RefreshTokenRecord.rotated_at.is_(None)
                                & RefreshTokenRecord.is_revoked.is_(False)
                                & (RefreshTokenRecord.expires_at > func.clock_timestamp()),
                                1,
                            ),
                            else_=0,
                        )
                    ),
                ).where(
                    RefreshTokenRecord.user_id == auth_session.user_id,
                    RefreshTokenRecord.family_id == auth_session.session_id,
                )
            )
        ).one()
        total, revoked, unrotated, valid_heads = (int(v or 0) for v in family_row)
        session_ok = total >= 1 and revoked == 0 and unrotated == 1 and valid_heads == 1
        if user_ok and session_ok:
            logger.warning(
                "Notification account-context verifier returned NULL or mismatched identity despite "
                "valid role, verifier, HMAC parity, and session state; preserving fail-closed 401"
            )
    except SQLAlchemyError as exc:
        if _is_context_infra_db_error(exc):
            logger.warning(
                "Notification account-context diagnostic encountered DB unavailability (%s)",
                type(exc).__name__,
            )
            return NotificationContextUnavailableError()

    return AuthenticationError("Authenticated notification session is no longer valid")


async def _establish_verified_account_context(
    session: AsyncSession,
    auth_session: AuthenticatedSessionContext,
    dialect_name: str,
) -> None:
    try:
        await set_authenticated_account_context(session, auth_session)
        if dialect_name != "postgresql":
            return
        authorized_user_id = await session.scalar(text("SELECT public.current_authorized_user_id()"))
    except (PermissionError, ValueError) as exc:
        logger.warning(
            "Notification account-context signing failure (%s)",
            type(exc).__name__,
        )
        raise NotificationContextUnavailableError() from exc
    except SQLAlchemyError as exc:
        if _is_context_infra_db_error(exc):
            logger.warning(
                "PostgreSQL account-context establishment failed (%s)",
                type(exc).__name__,
            )
            raise NotificationContextUnavailableError() from exc
        raise

    if authorized_user_id != auth_session.user_id:
        raise await _classify_account_context_rejection(session, auth_session)


def _visible_notifications_query(
    user_id: uuid.UUID,
    dialect_name: str,
    *columns,
):
    stmt = (
        select(*columns)
        .join(ActivityEvent, ActivityEvent.id == UserNotification.activity_event_id)
        .where(
            UserNotification.user_id == user_id,
            ActivityEvent.event_type.in_(tuple(sorted(NOTIFICATION_V1_EVENT_TYPES))),
        )
    )
    if dialect_name != "postgresql":
        stmt = (
            stmt.join(Workspace, Workspace.id == ActivityEvent.workspace_id)
            .join(
                WorkspaceMember,
                and_(
                    WorkspaceMember.workspace_id == Workspace.id,
                    WorkspaceMember.user_id == user_id,
                ),
            )
            .where(
                Workspace.deleted_at.is_(None),
                WorkspaceMember.deleted_at.is_(None),
                WorkspaceMember.is_active.is_(True),
            )
        )
    return stmt


async def _list_accessible_workspaces(
    session: AsyncSession,
    user_id: uuid.UUID,
    dialect_name: str,
) -> dict[uuid.UUID, str]:
    if dialect_name == "postgresql":
        rows = (
            await session.execute(
                text("SELECT id, name FROM public.list_user_workspaces(:uid) WHERE deleted_at IS NULL"),
                {"uid": user_id},
            )
        ).all()
        return {row.id: row.name for row in rows}
    rows = (
        await session.execute(
            select(Workspace.id, Workspace.name)
            .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
            .where(
                WorkspaceMember.user_id == user_id,
                WorkspaceMember.deleted_at.is_(None),
                WorkspaceMember.is_active.is_(True),
                Workspace.deleted_at.is_(None),
            )
        )
    ).all()
    return {row.id: row.name for row in rows}


def _workspace_scope_token(workspace_ids: set[uuid.UUID] | dict[uuid.UUID, str]) -> str:
    canonical = ",".join(sorted(str(ws_id).lower() for ws_id in workspace_ids))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


async def _get_unread_count_internal(
    session: AsyncSession,
    user_id: uuid.UUID,
    dialect_name: str,
) -> tuple[int, datetime]:
    stmt = _visible_notifications_query(
        user_id,
        dialect_name,
        func.count(UserNotification.id),
    ).where(UserNotification.read_at.is_(None))
    count_value = await session.scalar(stmt)
    return int(count_value or 0), datetime.now(timezone.utc)


async def _resolve_available_resources(
    session: AsyncSession,
    page: list,
    accessible_workspaces: dict[uuid.UUID, str],
    dialect_name: str,
) -> tuple[set[uuid.UUID], set[uuid.UUID]]:
    by_workspace: dict[uuid.UUID, tuple[set[uuid.UUID], set[uuid.UUID]]] = {}
    for row in page:
        ws_id = row["workspace_id"]
        if ws_id not in accessible_workspaces:
            continue
        res_pair = by_workspace.setdefault(ws_id, (set(), set()))
        if row["resource_type"] == "research_job":
            res_pair[0].add(row["resource_id"])
        elif row["resource_type"] == "document":
            res_pair[1].add(row["resource_id"])

    available_research: set[uuid.UUID] = set()
    available_documents: set[uuid.UUID] = set()
    for ws_id in sorted(by_workspace):
        research_ids, document_ids = by_workspace[ws_id]
        if not research_ids and not document_ids:
            continue
        if dialect_name == "postgresql":
            await set_workspace_context(session, ws_id)
        if research_ids:
            found_research = (
                await session.scalars(
                    select(ResearchJob.id).where(
                        ResearchJob.workspace_id == ws_id,
                        ResearchJob.id.in_(research_ids),
                        ResearchJob.deleted_at.is_(None),
                    )
                )
            ).all()
            available_research.update(found_research)
        if document_ids:
            found_docs = (
                await session.scalars(
                    select(Document.id).where(
                        Document.workspace_id == ws_id,
                        Document.id.in_(document_ids),
                        Document.deleted_at.is_(None),
                    )
                )
            ).all()
            available_documents.update(found_docs)

    return available_research, available_documents


def _build_navigation_target(
    *,
    workspace_id: uuid.UUID,
    resource_type: str,
    resource_id: uuid.UUID,
    related_project_id: Optional[uuid.UUID],
    available_research: set[uuid.UUID],
    available_documents: set[uuid.UUID],
) -> NotificationNavigationTarget:
    if resource_type == "research_job" and resource_id in available_research:
        return NotificationNavigationTarget(
            available=True,
            target_type="research_detail",
            workspace_id=workspace_id,
            resource_id=resource_id,
            related_project_id=related_project_id,
            path=f"/w/{workspace_id}/research/{resource_id}",
        )
    if resource_type == "document" and resource_id in available_documents:
        return NotificationNavigationTarget(
            available=True,
            target_type="knowledge_base",
            workspace_id=workspace_id,
            resource_id=resource_id,
            related_project_id=related_project_id,
            path=f"/w/{workspace_id}/knowledge",
        )
    return NotificationNavigationTarget(
        available=False,
        target_type="unavailable",
        workspace_id=None,
        resource_id=None,
        related_project_id=None,
        path=None,
    )


class NotificationService:
    """Service enforcing account-scoped notification queries and restricted read mutations."""

    @staticmethod
    async def list_notifications(
        session: AsyncSession,
        auth_session: AuthenticatedSessionContext,
        request: NotificationListingRequest,
    ) -> NotificationListingResponse:
        context_hash = _cursor_context(auth_session.user_id, request)
        boundary = _decode_cursor(request.cursor, expected_context=context_hash)
        dialect_name = _dialect_name(session)

        try:
            await _establish_verified_account_context(session, auth_session, dialect_name)

            stmt = _visible_notifications_query(
                auth_session.user_id,
                dialect_name,
                UserNotification.id.label("id"),
                UserNotification.created_at.label("created_at"),
                UserNotification.read_at.label("read_at"),
                ActivityEvent.workspace_id.label("workspace_id"),
                ActivityEvent.category.label("category"),
                ActivityEvent.event_type.label("event_type"),
                ActivityEvent.schema_version.label("schema_version"),
                ActivityEvent.occurred_at.label("occurred_at"),
                ActivityEvent.resource_type.label("resource_type"),
                ActivityEvent.resource_id.label("resource_id"),
                ActivityEvent.resource_label.label("resource_label"),
                ActivityEvent.related_project_id.label("related_project_id"),
                ActivityEvent.event_metadata.label("event_metadata"),
            )

            if request.read_status == "unread":
                stmt = stmt.where(UserNotification.read_at.is_(None))
            elif request.read_status == "read":
                stmt = stmt.where(UserNotification.read_at.is_not(None))

            if request.category != "all":
                stmt = stmt.where(ActivityEvent.category == request.category)
            if request.event_type is not None:
                stmt = stmt.where(ActivityEvent.event_type == request.event_type)
            if request.workspace_id is not None:
                stmt = stmt.where(ActivityEvent.workspace_id == request.workspace_id)

            if boundary is not None:
                cursor_created_at, cursor_id = boundary
                if dialect_name == "postgresql":
                    stmt = stmt.where(
                        tuple_(UserNotification.created_at, UserNotification.id)
                        < tuple_(cursor_created_at, cursor_id)
                    )
                else:
                    stmt = stmt.where(
                        or_(
                            UserNotification.created_at < cursor_created_at,
                            and_(
                                UserNotification.created_at == cursor_created_at,
                                UserNotification.id < cursor_id,
                            ),
                        )
                    )

            rows = (
                await session.execute(
                    stmt.order_by(UserNotification.created_at.desc(), UserNotification.id.desc())
                    .limit(request.page_size + 1)
                )
            ).mappings().all()

            has_more = len(rows) > request.page_size
            page = list(rows[: request.page_size])

            accessible_workspaces: dict[uuid.UUID, str] = {}
            available_research: set[uuid.UUID] = set()
            available_documents: set[uuid.UUID] = set()
            if page:
                accessible_workspaces = await _list_accessible_workspaces(
                    session, auth_session.user_id, dialect_name
                )
                available_research, available_documents = await _resolve_available_resources(
                    session, page, accessible_workspaces, dialect_name
                )

            await session.rollback()
        except SQLAlchemyError as exc:
            await session.rollback()
            _raise_sanitized_db_error(exc)
        except Exception:
            await session.rollback()
            raise

        items: list[NotificationItem] = []
        for row in page:
            event_type = row["event_type"]
            if event_type not in NOTIFICATION_V1_EVENT_TYPES:
                continue
            read_at_raw = row["read_at"]
            read_at = _utc(read_at_raw) if read_at_raw is not None else None
            ws_id = row["workspace_id"]
            resource_type = NOTIFICATION_EVENT_RESOURCE_TYPE_MAP[event_type]
            resource_id = row["resource_id"]
            related_project_id = row["related_project_id"]

            items.append(
                NotificationItem(
                    id=row["id"],
                    event_type=event_type,
                    category=NOTIFICATION_EVENT_CATEGORY_MAP[event_type],
                    workspace_id=ws_id,
                    workspace_name=accessible_workspaces.get(ws_id),
                    resource_type=resource_type,
                    resource_id=resource_id,
                    resource_label=_safe_resource_label(row["resource_label"]),
                    related_project_id=related_project_id,
                    failure_code=_safe_failure_code(
                        event_type, row["schema_version"], row["event_metadata"]
                    ),
                    created_at=_utc(row["created_at"]),
                    occurred_at=_utc(row["occurred_at"]),
                    read_at=read_at,
                    is_read=read_at is not None,
                    navigation=_build_navigation_target(
                        workspace_id=ws_id,
                        resource_type=resource_type,
                        resource_id=resource_id,
                        related_project_id=related_project_id,
                        available_research=available_research,
                        available_documents=available_documents,
                    ),
                )
            )

        next_cursor = None
        if has_more and page:
            last = page[-1]
            next_cursor = _encode_cursor(_utc(last["created_at"]), last["id"], context_hash)

        return NotificationListingResponse(
            items=items,
            page_size=request.page_size,
            has_more=has_more,
            next_cursor=next_cursor,
        )

    @staticmethod
    async def get_unread_count(
        session: AsyncSession,
        auth_session: AuthenticatedSessionContext,
    ) -> NotificationUnreadCountResponse:
        dialect_name = _dialect_name(session)
        try:
            await _establish_verified_account_context(session, auth_session, dialect_name)
            unread_count, generated_at = await _get_unread_count_internal(
                session, auth_session.user_id, dialect_name
            )
            await session.rollback()
            return NotificationUnreadCountResponse(
                unread_count=unread_count,
                generated_at=generated_at,
            )
        except SQLAlchemyError as exc:
            await session.rollback()
            _raise_sanitized_db_error(exc)
        except Exception:
            await session.rollback()
            raise

    @staticmethod
    async def get_notification_state(
        session: AsyncSession,
        auth_session: AuthenticatedSessionContext,
    ) -> NotificationStateResponse:
        dialect_name = _dialect_name(session)
        try:
            await _establish_verified_account_context(session, auth_session, dialect_name)
            unread_count, generated_at = await _get_unread_count_internal(
                session, auth_session.user_id, dialect_name
            )
            latest_row = (
                await session.execute(
                    _visible_notifications_query(
                        auth_session.user_id,
                        dialect_name,
                        UserNotification.id.label("id"),
                        UserNotification.created_at.label("created_at"),
                        UserNotification.read_at.label("read_at"),
                    )
                    .order_by(UserNotification.created_at.desc(), UserNotification.id.desc())
                    .limit(1)
                )
            ).mappings().first()
            accessible_workspaces = await _list_accessible_workspaces(
                session, auth_session.user_id, dialect_name
            )
            await session.rollback()
            return NotificationStateResponse(
                unread_count=unread_count,
                latest_notification_id=latest_row["id"] if latest_row else None,
                latest_created_at=_utc(latest_row["created_at"]) if latest_row else None,
                latest_is_read=(latest_row["read_at"] is not None) if latest_row else None,
                workspace_scope_token=_workspace_scope_token(accessible_workspaces),
                generated_at=generated_at,
            )
        except SQLAlchemyError as exc:
            await session.rollback()
            _raise_sanitized_db_error(exc)
        except Exception:
            await session.rollback()
            raise

    @staticmethod
    async def mark_notification_read(
        session: AsyncSession,
        auth_session: AuthenticatedSessionContext,
        notification_id: uuid.UUID,
    ) -> NotificationMarkReadResponse:
        dialect_name = _dialect_name(session)
        try:
            await _establish_verified_account_context(session, auth_session, dialect_name)
            if dialect_name == "postgresql":
                marked_at = await session.scalar(
                    text("SELECT public.mark_notification_read(:nid)"),
                    {"nid": notification_id},
                )
                if marked_at is None:
                    await session.rollback()
                    raise NotFoundError("Notification not found", "NOTIFICATION_NOT_FOUND")
                await session.commit()
                return NotificationMarkReadResponse(
                    notification_id=notification_id,
                    read_at=_utc(marked_at),
                    is_read=True,
                )

            existing = (
                await session.execute(
                    _visible_notifications_query(
                        auth_session.user_id,
                        dialect_name,
                        UserNotification.id.label("id"),
                        UserNotification.read_at.label("read_at"),
                    ).where(UserNotification.id == notification_id)
                )
            ).mappings().first()
            if existing is None:
                await session.rollback()
                raise NotFoundError("Notification not found", "NOTIFICATION_NOT_FOUND")

            if existing["read_at"] is None:
                await session.execute(
                    update(UserNotification)
                    .where(
                        UserNotification.id == notification_id,
                        UserNotification.user_id == auth_session.user_id,
                        UserNotification.read_at.is_(None),
                    )
                    .values(read_at=datetime.now(timezone.utc))
                )
            authoritative_read_at = await session.scalar(
                select(UserNotification.read_at).where(
                    UserNotification.id == notification_id,
                    UserNotification.user_id == auth_session.user_id,
                )
            )
            if authoritative_read_at is None:
                await session.rollback()
                raise NotFoundError("Notification not found", "NOTIFICATION_NOT_FOUND")
            await session.commit()
            return NotificationMarkReadResponse(
                notification_id=notification_id,
                read_at=_utc(authoritative_read_at),
                is_read=True,
            )
        except SQLAlchemyError as exc:
            await session.rollback()
            _raise_sanitized_db_error(exc)
        except Exception:
            await session.rollback()
            raise

    @staticmethod
    async def mark_all_notifications_read(
        session: AsyncSession,
        auth_session: AuthenticatedSessionContext,
    ) -> NotificationMarkAllReadResponse:
        dialect_name = _dialect_name(session)
        try:
            await _establish_verified_account_context(session, auth_session, dialect_name)
            if dialect_name == "postgresql":
                marked_count = int(
                    await session.scalar(text("SELECT public.mark_all_notifications_read()")) or 0
                )
            else:
                visible_unread_ids = (
                    _visible_notifications_query(
                        auth_session.user_id,
                        dialect_name,
                        UserNotification.id,
                    )
                    .where(UserNotification.read_at.is_(None))
                )
                result = await session.execute(
                    update(UserNotification)
                    .where(
                        UserNotification.user_id == auth_session.user_id,
                        UserNotification.read_at.is_(None),
                        UserNotification.id.in_(visible_unread_ids),
                    )
                    .values(read_at=datetime.now(timezone.utc))
                )
                marked_count = int(result.rowcount or 0)

            await session.commit()

            await _establish_verified_account_context(session, auth_session, dialect_name)
            unread_count, generated_at = await _get_unread_count_internal(
                session, auth_session.user_id, dialect_name
            )
            await session.rollback()
            return NotificationMarkAllReadResponse(
                marked_count=marked_count,
                unread_count=unread_count,
                generated_at=generated_at,
            )
        except SQLAlchemyError as exc:
            await session.rollback()
            _raise_sanitized_db_error(exc)
        except Exception:
            await session.rollback()
            raise
