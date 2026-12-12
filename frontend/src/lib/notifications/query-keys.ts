import type { QueryClient } from "@tanstack/react-query";
import type {
  NotificationCategoryFilter,
  NotificationEventType,
  NotificationReadStatusFilter,
} from "@/types/notifications";

export interface NotificationListingQueryFilters {
  read_status: NotificationReadStatusFilter;
  category: NotificationCategoryFilter;
  event_type?: NotificationEventType;
  workspace_id?: string;
  page_size: number;
}

export const notificationKeys = {
  all: (userId: string) => ["account", userId, "notifications"] as const,
  unreadCount: (userId: string) => [...notificationKeys.all(userId), "unread-count"] as const,
  state: (userId: string) => [...notificationKeys.all(userId), "state"] as const,
  listings: (userId: string) => [...notificationKeys.all(userId), "listing"] as const,
  listing: (userId: string, filters: NotificationListingQueryFilters) =>
    [...notificationKeys.listings(userId), filters] as const,
};

/**
 * Removes all account-scoped notification queries without touching workspace switching.
 */
export function clearNotificationQueries(qc: QueryClient, userId?: string | null): void {
  if (userId) {
    const key = notificationKeys.all(userId);
    void qc.cancelQueries({ queryKey: key, exact: false });
    qc.removeQueries({ queryKey: key, exact: false });
    return;
  }

  const predicate = (query: { queryKey: readonly unknown[] }) =>
    Array.isArray(query.queryKey) &&
    query.queryKey[0] === "account" &&
    query.queryKey[2] === "notifications";

  void qc.cancelQueries({ predicate });
  qc.removeQueries({ predicate });
}
