/**
 * Typed frontend contracts for J-11C.3 / J-11D account-wide Notifications.
 */

export type NotificationReadStatusFilter = "all" | "unread" | "read";
export type NotificationCategoryFilter = "all" | "research" | "documents";
export type NotificationCategory = "research" | "documents";
export type NotificationResourceType = "research_job" | "document";

export const NOTIFICATION_V1_EVENT_TYPES = [
  "research.completed",
  "research.failed",
  "research.cancelled",
  "document.indexed",
] as const;
export type NotificationEventType = (typeof NOTIFICATION_V1_EVENT_TYPES)[number];

export const NOTIFICATION_FAILURE_CODES = [
  "validation",
  "provider",
  "timeout",
  "storage",
  "unsupported",
  "other",
] as const;
export type NotificationFailureCode = (typeof NOTIFICATION_FAILURE_CODES)[number];

export type NotificationNavigationTarget =
  | {
      available: true;
      target_type: "research_detail" | "knowledge_base";
      workspace_id: string;
      resource_id: string;
      related_project_id: string | null;
      path: string;
    }
  | {
      available: false;
      target_type: "unavailable";
      workspace_id: null;
      resource_id: null;
      related_project_id: null;
      path: null;
    };

export interface NotificationItem {
  id: string;
  event_type: NotificationEventType;
  category: NotificationCategory;
  workspace_id: string;
  workspace_name: string | null;
  resource_type: NotificationResourceType;
  resource_id: string;
  resource_label: string | null;
  related_project_id: string | null;
  failure_code: NotificationFailureCode | null;
  created_at: string;
  occurred_at: string;
  read_at: string | null;
  is_read: boolean;
  navigation: NotificationNavigationTarget;
}

export interface NotificationListingRequest {
  read_status?: NotificationReadStatusFilter;
  category?: NotificationCategoryFilter;
  event_type?: NotificationEventType;
  workspace_id?: string;
  page_size?: number;
  cursor?: string;
}

export interface NotificationListingResponse {
  items: NotificationItem[];
  page_size: number;
  has_more: boolean;
  next_cursor: string | null;
}

export interface NotificationUnreadCountResponse {
  unread_count: number;
  generated_at: string;
}

export interface NotificationStateResponse {
  unread_count: number;
  latest_notification_id: string | null;
  latest_created_at: string | null;
  latest_is_read: boolean | null;
  workspace_scope_token: string;
  generated_at: string;
}

export interface NotificationMarkReadResponse {
  notification_id: string;
  read_at: string;
  is_read: true;
}

export interface NotificationMarkAllReadResponse {
  marked_count: number;
  unread_count: number;
  generated_at: string;
}
