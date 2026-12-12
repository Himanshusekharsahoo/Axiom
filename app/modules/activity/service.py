"""Workspace-scoped Activity listing queries and safe response projection."""

import base64
import binascii
from datetime import datetime, timezone
import hashlib
import json
import uuid

from sqlalchemy import and_, func, literal_column, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError
from app.db.models.activity import ActivityEvent
from app.db.models.projects import Project
from app.db.models.research import ResearchJob
from app.modules.activity.schemas import (
    ActivityListingItem,
    ActivityListingRequest,
    ActivityListingResponse,
)
from app.modules.activity.domain import ActivityEventType

_MAX_CURSOR_ENCODED = 768
_MAX_CURSOR_DECODED = 512
_FAILURE_CODES = {"validation", "provider", "timeout", "storage", "unsupported", "other"}
_KNOWN_EVENT_TYPES = {event.value for event in ActivityEventType}


def _cursor_context(workspace_id: uuid.UUID, request: ActivityListingRequest) -> str:
    context = {
        "workspace": str(workspace_id),
        "search": request.search,
        "category": request.category.value if request.category else None,
        "event_type": request.event_type.value if request.event_type else None,
        "project": str(request.project_id) if request.project_id else None,
        "from": request.occurred_from.isoformat(timespec="microseconds") if request.occurred_from else None,
        "before": request.occurred_before.isoformat(timespec="microseconds") if request.occurred_before else None,
        "sort": request.sort,
    }
    encoded = json.dumps(context, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _encode_cursor(occurred_at: datetime, event_id: uuid.UUID, context_hash: str) -> str:
    timestamp = occurred_at.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    raw = json.dumps(
        {"v": 1, "t": timestamp, "id": str(event_id), "context": context_hash},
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
        if type(payload["v"]) is not int or payload["v"] != 1 or payload["context"] != expected_context:
            raise ValueError("cursor version or context")
        if not isinstance(payload["t"], str) or not isinstance(payload["id"], str):
            raise ValueError("cursor boundary types")
        occurred_at = datetime.fromisoformat(payload["t"].replace("Z", "+00:00"))
        if occurred_at.tzinfo is None or occurred_at.utcoffset() is None:
            raise ValueError("cursor timestamp timezone")
        return occurred_at.astimezone(timezone.utc), uuid.UUID(payload["id"])
    except (ValueError, TypeError, KeyError, AttributeError, binascii.Error, json.JSONDecodeError) as exc:
        raise BadRequestError("Activity cursor is invalid for this request", "INVALID_ACTIVITY_CURSOR") from exc


def _safe_metadata(event_type: str, schema_version: int, value: object) -> tuple[dict[str, str], bool]:
    if schema_version != 1 or event_type not in _KNOWN_EVENT_TYPES or not isinstance(value, dict):
        return {}, False
    if event_type in {"project.renamed", "workspace.renamed"}:
        allowed = {"previous_name", "new_name"}
        if set(value) != allowed:
            return {}, False
    elif event_type in {"research.failed", "document.processing_failed"}:
        if set(value) != {"failure_code"} or value.get("failure_code") not in _FAILURE_CODES:
            return {}, False
        allowed = {"failure_code"}
    else:
        allowed = set()
        if value:
            return {}, False
    cleaned: dict[str, str] = {}
    for key in allowed:
        item = value.get(key)
        if not isinstance(item, str) or not item.strip() or len(item) > 255:
            return {}, False
        cleaned[key] = item
    return cleaned, True


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        # PostgreSQL timestamptz should always be aware; interpreting legacy
        # naive values as UTC is explicit and keeps API serialization stable.
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class ActivityService:
    @staticmethod
    async def list_workspace_activity(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        request: ActivityListingRequest,
    ) -> ActivityListingResponse:
        """List an authorized workspace page; all filters and cursor predicates run in SQL."""
        context_hash = _cursor_context(workspace_id, request)
        boundary = _decode_cursor(request.cursor, expected_context=context_hash)

        stmt = select(
            ActivityEvent.id,
            ActivityEvent.category,
            ActivityEvent.event_type,
            ActivityEvent.schema_version,
            ActivityEvent.occurred_at,
            ActivityEvent.actor_type,
            ActivityEvent.resource_type,
            ActivityEvent.resource_id,
            ActivityEvent.resource_label,
            ActivityEvent.related_project_id,
            ActivityEvent.event_metadata.label("event_metadata"),
        ).where(ActivityEvent.workspace_id == workspace_id)

        if request.category is not None:
            stmt = stmt.where(ActivityEvent.category == request.category.value)
        if request.event_type is not None:
            stmt = stmt.where(ActivityEvent.event_type == request.event_type.value)
        if request.project_id is not None:
            stmt = stmt.where(or_(
                ActivityEvent.related_project_id == request.project_id,
                and_(ActivityEvent.resource_type == "project", ActivityEvent.resource_id == request.project_id),
            ))
        if request.occurred_from is not None:
            stmt = stmt.where(ActivityEvent.occurred_at >= request.occurred_from)
        if request.occurred_before is not None:
            stmt = stmt.where(ActivityEvent.occurred_at < request.occurred_before)
        if request.search:
            # Matches the J-08C GIN expression: simple-config token search over
            # resource_label only. plainto_tsquery is case-insensitive, ANDs
            # normalized tokens, ignores punctuation, and does not match prefixes.
            regconfig = literal_column("'simple'::regconfig")
            vector = func.to_tsvector(
                regconfig,
                func.coalesce(ActivityEvent.resource_label, literal_column("''")),
            )
            query = func.plainto_tsquery(regconfig, request.search)
            stmt = stmt.where(vector.op("@@")(query))

        if boundary is not None:
            cursor_time, cursor_id = boundary
            comparator = tuple_(ActivityEvent.occurred_at, ActivityEvent.id)
            cursor_tuple = tuple_(cursor_time, cursor_id)
            stmt = stmt.where(comparator < cursor_tuple if request.sort == "newest" else comparator > cursor_tuple)

        ordering = (
            (ActivityEvent.occurred_at.desc(), ActivityEvent.id.desc())
            if request.sort == "newest"
            else (ActivityEvent.occurred_at.asc(), ActivityEvent.id.asc())
        )
        rows = (await session.execute(stmt.order_by(*ordering).limit(request.page_size + 1))).mappings().all()
        has_more = len(rows) > request.page_size
        page = rows[: request.page_size]

        project_ids: set[uuid.UUID] = set()
        research_ids: set[uuid.UUID] = set()
        for row in page:
            if row["resource_type"] == "project":
                project_ids.add(row["resource_id"])
            if row["related_project_id"] is not None:
                project_ids.add(row["related_project_id"])
            if row["resource_type"] == "research_job":
                research_ids.add(row["resource_id"])

        active_projects: dict[uuid.UUID, str] = {}
        if project_ids:
            project_rows = (await session.execute(
                select(Project.id, Project.name).where(
                    Project.workspace_id == workspace_id,
                    Project.id.in_(project_ids),
                    Project.deleted_at.is_(None),
                )
            )).all()
            active_projects = {row.id: row.name for row in project_rows}

        visible_research = set()
        if research_ids:
            visible_research = set((await session.scalars(
                select(ResearchJob.id).where(
                    ResearchJob.workspace_id == workspace_id,
                    ResearchJob.id.in_(research_ids),
                )
            )).all())

        items: list[ActivityListingItem] = []
        for row in page:
            resource_type = row["resource_type"]
            resource_id = row["resource_id"]
            navigation_path: str | None = None
            if resource_type == "workspace" and resource_id == workspace_id:
                navigation_path = f"/w/{workspace_id}"
            elif resource_type == "research_job" and resource_id in visible_research:
                navigation_path = f"/w/{workspace_id}/research/{resource_id}"
            elif resource_type == "project" and resource_id in active_projects:
                navigation_path = f"/w/{workspace_id}/projects/{resource_id}"

            related_id = row["related_project_id"]
            metadata, metadata_supported = _safe_metadata(
                row["event_type"], row["schema_version"], row["event_metadata"]
            )
            items.append(ActivityListingItem(
                id=row["id"],
                category=row["category"],
                event_type=row["event_type"],
                schema_version=row["schema_version"],
                occurred_at=_utc(row["occurred_at"]),
                actor_type=row["actor_type"],
                actor_display_name=None,
                resource_type=resource_type,
                resource_id=resource_id,
                resource_label=row["resource_label"],
                related_project_id=related_id,
                related_project_name=active_projects.get(related_id) if related_id else None,
                metadata=metadata,
                metadata_supported=metadata_supported,
                navigation_available=navigation_path is not None,
                navigation_path=navigation_path,
                related_project_navigation_path=(
                    f"/w/{workspace_id}/projects/{related_id}"
                    if related_id in active_projects else None
                ),
            ))

        next_cursor = None
        if has_more and page:
            last = page[-1]
            next_cursor = _encode_cursor(_utc(last["occurred_at"]), last["id"], context_hash)
        return ActivityListingResponse(
            items=items,
            has_more=has_more,
            next_cursor=next_cursor,
            page_size=request.page_size,
        )
