import { apiClient } from "@/lib/api/client";
import { isValidUuid, resolveSafeNotificationHref } from "@/lib/notifications/presentation";
import {
  NOTIFICATION_FAILURE_CODES,
  NOTIFICATION_V1_EVENT_TYPES,
  type NotificationEventType,
  type NotificationFailureCode,
  type NotificationItem,
  type NotificationListingRequest,
  type NotificationListingResponse,
  type NotificationMarkAllReadResponse,
  type NotificationMarkReadResponse,
  type NotificationNavigationTarget,
  type NotificationStateResponse,
  type NotificationUnreadCountResponse,
} from "@/types/notifications";

export class NotificationResponseError extends Error {
  constructor(message = "Notification response validation failed") {
    super(message);
    this.name = "NotificationResponseError";
  }
}

const VALID_EVENT_SET = new Set<string>(NOTIFICATION_V1_EVENT_TYPES);
const VALID_FAILURE_SET = new Set<string>(NOTIFICATION_FAILURE_CODES);

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function isIsoTimestamp(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0 && Number.isFinite(Date.parse(value));
}

function isNonNegativeInt(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 0;
}

function expectedCategoryAndResource(eventType: NotificationEventType): {
  category: "research" | "documents";
  resourceType: "research_job" | "document";
} {
  if (eventType === "document.indexed") {
    return { category: "documents", resourceType: "document" };
  }
  return { category: "research", resourceType: "research_job" };
}

export function parseNotificationNavigationTarget(raw: unknown): NotificationNavigationTarget {
  if (!isRecord(raw) || typeof raw.available !== "boolean") {
    throw new NotificationResponseError("Malformed notification navigation target");
  }

  if (!raw.available) {
    if (
      raw.target_type !== "unavailable" ||
      raw.workspace_id !== null ||
      raw.resource_id !== null ||
      raw.related_project_id !== null ||
      raw.path !== null
    ) {
      throw new NotificationResponseError("Malformed unavailable notification navigation target");
    }
    return {
      available: false,
      target_type: "unavailable",
      workspace_id: null,
      resource_id: null,
      related_project_id: null,
      path: null,
    };
  }

  if (
    (raw.target_type !== "research_detail" && raw.target_type !== "knowledge_base") ||
    !isValidUuid(raw.workspace_id) ||
    !isValidUuid(raw.resource_id) ||
    (raw.related_project_id !== null && !isValidUuid(raw.related_project_id)) ||
    typeof raw.path !== "string"
  ) {
    throw new NotificationResponseError("Malformed available notification navigation target");
  }

  const candidate: NotificationNavigationTarget = {
    available: true,
    target_type: raw.target_type,
    workspace_id: raw.workspace_id,
    resource_id: raw.resource_id,
    related_project_id: raw.related_project_id,
    path: raw.path,
  };
  const safePath = resolveSafeNotificationHref(candidate);
  if (!safePath) {
    throw new NotificationResponseError("Unsafe notification navigation path rejected");
  }
  return { ...candidate, path: safePath };
}

export function parseNotificationItem(raw: unknown): NotificationItem {
  if (!isRecord(raw)) {
    throw new NotificationResponseError("Notification item must be an object");
  }
  if (!isValidUuid(raw.id) || !isValidUuid(raw.workspace_id) || !isValidUuid(raw.resource_id)) {
    throw new NotificationResponseError("Invalid UUID in notification item");
  }
  if (typeof raw.event_type !== "string" || !VALID_EVENT_SET.has(raw.event_type)) {
    throw new NotificationResponseError("Unsupported notification event_type");
  }

  const eventType = raw.event_type as NotificationEventType;
  const expected = expectedCategoryAndResource(eventType);
  if (raw.category !== expected.category || raw.resource_type !== expected.resourceType) {
    throw new NotificationResponseError("Notification event_type mismatches category or resource_type");
  }

  if (raw.workspace_name !== null && typeof raw.workspace_name !== "string") {
    throw new NotificationResponseError("Invalid workspace_name in notification item");
  }
  if (raw.resource_label !== null && typeof raw.resource_label !== "string") {
    throw new NotificationResponseError("Invalid resource_label in notification item");
  }
  if (raw.related_project_id !== null && !isValidUuid(raw.related_project_id)) {
    throw new NotificationResponseError("Invalid related_project_id in notification item");
  }

  let failureCode: NotificationFailureCode | null = null;
  if (raw.failure_code !== null) {
    if (
      eventType !== "research.failed" ||
      typeof raw.failure_code !== "string" ||
      !VALID_FAILURE_SET.has(raw.failure_code)
    ) {
      throw new NotificationResponseError("Invalid failure_code in notification item");
    }
    failureCode = raw.failure_code as NotificationFailureCode;
  }

  if (!isIsoTimestamp(raw.created_at) || !isIsoTimestamp(raw.occurred_at)) {
    throw new NotificationResponseError("Invalid notification timestamps");
  }
  if (typeof raw.is_read !== "boolean") {
    throw new NotificationResponseError("Invalid notification is_read flag");
  }
  if (raw.is_read) {
    if (!isIsoTimestamp(raw.read_at)) {
      throw new NotificationResponseError("Read notification missing read_at");
    }
  } else if (raw.read_at !== null) {
    throw new NotificationResponseError("Unread notification must have null read_at");
  }

  return {
    id: raw.id,
    event_type: eventType,
    category: expected.category,
    workspace_id: raw.workspace_id,
    workspace_name: raw.workspace_name,
    resource_type: expected.resourceType,
    resource_id: raw.resource_id,
    resource_label: raw.resource_label,
    related_project_id: raw.related_project_id,
    failure_code: failureCode,
    created_at: raw.created_at,
    occurred_at: raw.occurred_at,
    read_at: raw.read_at,
    is_read: raw.is_read,
    navigation: parseNotificationNavigationTarget(raw.navigation),
  };
}

export function parseNotificationListingResponse(raw: unknown): NotificationListingResponse {
  if (!isRecord(raw) || !Array.isArray(raw.items)) {
    throw new NotificationResponseError("Malformed notification listing response");
  }
  if (
    typeof raw.page_size !== "number" ||
    !Number.isInteger(raw.page_size) ||
    raw.page_size < 1 ||
    raw.page_size > 100 ||
    typeof raw.has_more !== "boolean" ||
    (raw.next_cursor !== null && (typeof raw.next_cursor !== "string" || raw.next_cursor.length === 0))
  ) {
    throw new NotificationResponseError("Malformed notification listing pagination fields");
  }
  if (raw.has_more && raw.next_cursor === null) {
    throw new NotificationResponseError("Notification listing missing next_cursor when has_more is true");
  }

  return {
    items: raw.items.map(parseNotificationItem),
    page_size: raw.page_size,
    has_more: raw.has_more,
    next_cursor: raw.next_cursor,
  };
}

export function parseNotificationUnreadCountResponse(raw: unknown): NotificationUnreadCountResponse {
  if (!isRecord(raw) || !isNonNegativeInt(raw.unread_count) || !isIsoTimestamp(raw.generated_at)) {
    throw new NotificationResponseError("Malformed unread-count notification response");
  }
  return {
    unread_count: raw.unread_count,
    generated_at: raw.generated_at,
  };
}

export function parseNotificationStateResponse(raw: unknown): NotificationStateResponse {
  if (!isRecord(raw) || !isNonNegativeInt(raw.unread_count) || !isIsoTimestamp(raw.generated_at)) {
    throw new NotificationResponseError("Malformed notification state response");
  }
  if (
    (raw.latest_notification_id !== null && !isValidUuid(raw.latest_notification_id)) ||
    (raw.latest_created_at !== null && !isIsoTimestamp(raw.latest_created_at)) ||
    (raw.latest_is_read !== null && typeof raw.latest_is_read !== "boolean") ||
    typeof raw.workspace_scope_token !== "string" ||
    raw.workspace_scope_token.length === 0
  ) {
    throw new NotificationResponseError("Malformed notification state metadata");
  }
  if (
    (raw.latest_notification_id === null) !== (raw.latest_created_at === null) ||
    (raw.latest_notification_id === null) !== (raw.latest_is_read === null)
  ) {
    throw new NotificationResponseError("Inconsistent latest notification fields in state response");
  }
  return {
    unread_count: raw.unread_count,
    latest_notification_id: raw.latest_notification_id,
    latest_created_at: raw.latest_created_at,
    latest_is_read: raw.latest_is_read,
    workspace_scope_token: raw.workspace_scope_token,
    generated_at: raw.generated_at,
  };
}

export function parseNotificationMarkReadResponse(raw: unknown): NotificationMarkReadResponse {
  if (
    !isRecord(raw) ||
    !isValidUuid(raw.notification_id) ||
    !isIsoTimestamp(raw.read_at) ||
    raw.is_read !== true
  ) {
    throw new NotificationResponseError("Malformed mark-notification-read response");
  }
  return {
    notification_id: raw.notification_id,
    read_at: raw.read_at,
    is_read: true,
  };
}

export function parseNotificationMarkAllReadResponse(raw: unknown): NotificationMarkAllReadResponse {
  if (
    !isRecord(raw) ||
    !isNonNegativeInt(raw.marked_count) ||
    !isNonNegativeInt(raw.unread_count) ||
    !isIsoTimestamp(raw.generated_at)
  ) {
    throw new NotificationResponseError("Malformed mark-all-notifications-read response");
  }
  return {
    marked_count: raw.marked_count,
    unread_count: raw.unread_count,
    generated_at: raw.generated_at,
  };
}

const PRIVATE_NO_STORE_HEADERS = {
  "Cache-Control": "no-store",
} as const;

export const notificationsApi = {
  listNotifications: async (
    request: NotificationListingRequest = {},
    signal?: AbortSignal
  ): Promise<NotificationListingResponse> => {
    const raw = await apiClient<unknown>("/api/v1/notifications/listing", {
      method: "POST",
      body: JSON.stringify(request),
      headers: PRIVATE_NO_STORE_HEADERS,
      cache: "no-store",
      signal,
    });
    return parseNotificationListingResponse(raw);
  },

  getUnreadCount: async (signal?: AbortSignal): Promise<NotificationUnreadCountResponse> => {
    const raw = await apiClient<unknown>("/api/v1/notifications/unread-count", {
      method: "GET",
      headers: PRIVATE_NO_STORE_HEADERS,
      cache: "no-store",
      signal,
    });
    return parseNotificationUnreadCountResponse(raw);
  },

  getState: async (signal?: AbortSignal): Promise<NotificationStateResponse> => {
    const raw = await apiClient<unknown>("/api/v1/notifications/state", {
      method: "GET",
      headers: PRIVATE_NO_STORE_HEADERS,
      cache: "no-store",
      signal,
    });
    return parseNotificationStateResponse(raw);
  },

  markRead: async (notificationId: string): Promise<NotificationMarkReadResponse> => {
    if (!isValidUuid(notificationId)) {
      throw new NotificationResponseError("Invalid notification identifier");
    }
    const raw = await apiClient<unknown>(`/api/v1/notifications/${notificationId}/read`, {
      method: "POST",
      headers: PRIVATE_NO_STORE_HEADERS,
      cache: "no-store",
    });
    const parsed = parseNotificationMarkReadResponse(raw);
    if (parsed.notification_id.toLowerCase() !== notificationId.toLowerCase()) {
      throw new NotificationResponseError("Returned notification_id did not match request");
    }
    return parsed;
  },

  markAllRead: async (): Promise<NotificationMarkAllReadResponse> => {
    const raw = await apiClient<unknown>("/api/v1/notifications/read-all", {
      method: "POST",
      headers: PRIVATE_NO_STORE_HEADERS,
      cache: "no-store",
    });
    return parseNotificationMarkAllReadResponse(raw);
  },
};
