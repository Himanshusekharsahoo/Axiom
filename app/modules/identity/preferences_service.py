"""Persistence operations for account-wide user preferences."""

import logging
import uuid

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, AuthenticationError
from app.db.models.identity import UserPreferences
from app.modules.identity.schemas import (
    UserPreferencesResponse,
    UserPreferencesUpdateRequest,
)
from app.modules.identity.service import IdentityService

logger = logging.getLogger("storm_ai.identity.preferences")

DEFAULTS = {
    "theme_preference": "system",
    "max_search_results": 10,
    "max_perspective_count": 3,
}


def _response(row: UserPreferences | None) -> UserPreferencesResponse:
    values = DEFAULTS if row is None else {
        "theme_preference": row.theme_preference,
        "max_search_results": row.max_search_results,
        "max_perspective_count": row.max_perspective_count,
    }
    return UserPreferencesResponse(
        **values,
        is_persisted=row is not None,
        created_at=row.created_at if row else None,
        updated_at=row.updated_at if row else None,
    )


async def get_preferences(session: AsyncSession, user_id: uuid.UUID) -> UserPreferencesResponse:
    """Read persisted preferences or effective defaults without creating a row."""
    try:
        row = await session.scalar(select(UserPreferences).where(UserPreferences.user_id == user_id))
        return _response(row)
    except SQLAlchemyError as exc:
        logger.error("Unable to retrieve preferences for authenticated account")
        raise AppException(500, "Unable to retrieve account preferences", "INTERNAL_ERROR") from exc


async def _save_preferences(
    session: AsyncSession,
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    token_version: int,
    changes: dict[str, object],
) -> UserPreferencesResponse:
    """Serialize account mutations, then atomically upsert only explicitly changed fields."""
    try:
        user = await IdentityService._lock_user(session, user_id)
        if user is None or user.deleted_at is not None or not user.is_active:
            raise AuthenticationError("Authenticated account is no longer available")
        await IdentityService._require_session_locked(session, user, session_id, token_version)

        dialect = session.get_bind().dialect.name
        if dialect == "postgresql":
            insert = pg_insert
        elif dialect == "sqlite":
            insert = sqlite_insert
        else:
            raise AppException(503, "Preference storage is unavailable", "PREFERENCES_UNAVAILABLE")

        statement = insert(UserPreferences).values(user_id=user_id, **{**DEFAULTS, **changes})
        update_values = {name: getattr(statement.excluded, name) for name in changes}
        update_values["updated_at"] = func.now()
        changed = or_(*(
            getattr(UserPreferences, name).is_distinct_from(getattr(statement.excluded, name))
            for name in changes
        ))
        statement = statement.on_conflict_do_update(
            index_elements=[UserPreferences.user_id],
            set_=update_values,
            where=changed,
        ).returning(UserPreferences)
        row = (await session.execute(statement)).scalar_one_or_none()
        if row is None:
            # The conflict clause skips unchanged values so updated_at stays stable.
            row = await session.scalar(select(UserPreferences).where(UserPreferences.user_id == user_id))
        if row is None:
            raise AppException(500, "Unable to persist account preferences", "INTERNAL_ERROR")
        result = _response(row)
        await session.commit()
        return result
    except SQLAlchemyError as exc:
        await session.rollback()
        logger.error("Unable to persist preferences for authenticated account")
        raise AppException(500, "Unable to save account preferences", "INTERNAL_ERROR") from exc
    except Exception:
        await session.rollback()
        raise


async def update_preferences(
    session: AsyncSession,
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    token_version: int,
    changes: UserPreferencesUpdateRequest,
) -> UserPreferencesResponse:
    return await _save_preferences(
        session, user_id, session_id, token_version,
        changes.model_dump(exclude_unset=True),
    )


async def reset_preferences(
    session: AsyncSession,
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    token_version: int,
    scope: str,
) -> UserPreferencesResponse:
    fields = {
        "appearance": ("theme_preference",),
        "research": ("max_search_results", "max_perspective_count"),
        "all": tuple(DEFAULTS),
    }[scope]
    return await _save_preferences(
        session, user_id, session_id, token_version,
        {name: DEFAULTS[name] for name in fields},
    )
