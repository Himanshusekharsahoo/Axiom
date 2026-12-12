"use client";

import React, { useMemo } from "react";
import { Bell, RefreshCw } from "lucide-react";
import { formatNotificationDateHeading } from "@/lib/notifications/presentation";
import { NotificationItem } from "@/components/notifications/NotificationItem";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { Spinner } from "@/components/ui/Spinner";
import type {
  NotificationItem as NotificationRecord,
  NotificationReadStatusFilter,
} from "@/types/notifications";

interface NotificationListProps {
  items: NotificationRecord[];
  readStatus: NotificationReadStatusFilter;
  hasActiveFilters: boolean;
  isLoading: boolean;
  isError: boolean;
  isUnavailable?: boolean;
  isFetchingNextPage: boolean;
  isFetchNextPageError: boolean;
  hasNextPage: boolean;
  isStale: boolean;
  headUpdateNotice: boolean;
  isMarkingOne: (id: string) => boolean;
  onMarkRead: (id: string) => void;
  onOpenUnreadItem: (item: NotificationRecord) => void;
  onLoadMore: () => void;
  onRefresh: () => void;
  onResetFilters: () => void;
}

function groupNotificationsByLocalDate(
  items: NotificationRecord[]
): [string, NotificationRecord[]][] {
  const groups = new Map<string, NotificationRecord[]>();
  for (const item of items) {
    const date = new Date(item.created_at);
    const key = Number.isFinite(date.getTime())
      ? `${date.getFullYear()}-${date.getMonth()}-${date.getDate()}`
      : "earlier";
    const list = groups.get(key) ?? [];
    list.push(item);
    groups.set(key, list);
  }
  return Array.from(groups.entries());
}

export function NotificationList({
  items,
  readStatus,
  hasActiveFilters,
  isLoading,
  isError,
  isUnavailable = false,
  isFetchingNextPage,
  isFetchNextPageError,
  hasNextPage,
  isStale,
  headUpdateNotice,
  isMarkingOne,
  onMarkRead,
  onOpenUnreadItem,
  onLoadMore,
  onRefresh,
  onResetFilters,
}: NotificationListProps) {
  const grouped = useMemo(() => groupNotificationsByLocalDate(items), [items]);

  if (isLoading) {
    return (
      <div
        className="divide-y axiom-divide rounded-xl border axiom-border axiom-bg-elevated"
        role="status"
        aria-label="Loading notifications"
      >
        {[0, 1, 2, 3, 4].map((index) => (
          <div key={index} className="flex items-start gap-3 px-4 py-3.5">
            <div className="h-8 w-8 rounded-full axiom-bg-skeleton animate-pulse motion-reduce:animate-none" />
            <div className="flex-1 space-y-2">
              <div className="h-4 w-44 rounded axiom-bg-skeleton animate-pulse motion-reduce:animate-none" />
              <div className="h-3.5 w-64 rounded axiom-bg-skeleton animate-pulse motion-reduce:animate-none" />
              <div className="h-3 w-36 rounded axiom-bg-skeleton animate-pulse motion-reduce:animate-none" />
            </div>
          </div>
        ))}
      </div>
    );
  }

  if (isError && items.length === 0) {
    return (
      <div className="rounded-xl border axiom-border axiom-bg-elevated p-6 space-y-4">
        {isUnavailable ? (
          <Alert variant="warning" title="Notifications temporarily unavailable">
            Live notification updates are temporarily unavailable. Your workspace session remains active.
          </Alert>
        ) : (
          <Alert variant="danger" title="Notifications couldn't be loaded">
            The notification service could not be reached. Refresh to try again.
          </Alert>
        )}
        <Button variant="neutralSecondary" size="sm" onClick={onRefresh}>
          Retry
        </Button>
      </div>
    );
  }

  if (items.length === 0) {
    let emptyTitle = "You're all caught up";
    let emptyDescription = "New research and document notifications will appear here.";
    if (readStatus === "unread" && !hasActiveFilters) {
      emptyTitle = "No unread notifications";
      emptyDescription = "New unread research and document notifications will appear here.";
    } else if (hasActiveFilters || readStatus !== "all") {
      emptyTitle = "No matching notifications";
      emptyDescription = "Try widening or resetting your notification filters.";
    }

    return (
      <div className="rounded-xl border axiom-border axiom-bg-elevated px-6 py-12 text-center space-y-3">
        <div className="mx-auto flex h-10 w-10 items-center justify-center rounded-full axiom-bg-secondary axiom-text-muted">
          <Bell className="h-5 w-5" aria-hidden="true" />
        </div>
        <div className="space-y-1">
          <h2 className="text-base font-semibold axiom-text-primary">{emptyTitle}</h2>
          <p className="text-sm axiom-text-muted">{emptyDescription}</p>
        </div>
        {(hasActiveFilters || readStatus !== "all") && (
          <div className="pt-1">
            <Button variant="neutralSecondary" size="sm" onClick={onResetFilters}>
              Reset filters
            </Button>
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {isStale && (
        <Alert variant="warning" title="Showing last confirmed notifications">
          Live notification updates are temporarily unavailable and displayed status may be outdated.
        </Alert>
      )}

      {headUpdateNotice && (
        <div
          role="status"
          aria-live="polite"
          className="flex flex-wrap items-center justify-between gap-3 rounded-lg border axiom-border-accent axiom-bg-selected px-4 py-2.5 text-xs axiom-text-primary"
        >
          <span>New updates are available in your notification inbox.</span>
          <Button variant="neutralPrimary" size="sm" onClick={onRefresh}>
            <RefreshCw className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
            Refresh notifications
          </Button>
        </div>
      )}

      <div className="space-y-6">
        {grouped.map(([groupKey, groupItems]) => {
          const heading = formatNotificationDateHeading(groupItems[0].created_at);
          return (
            <section key={groupKey} aria-label={heading} className="space-y-2">
              <h2 className="px-1 text-xs font-semibold uppercase tracking-wider axiom-text-muted">
                {heading}
              </h2>
              <div className="overflow-hidden rounded-xl border axiom-border axiom-bg-elevated divide-y axiom-divide">
                {groupItems.map((item) => (
                  <NotificationItem
                    key={item.id}
                    item={item}
                    isMarking={isMarkingOne(item.id)}
                    onMarkRead={onMarkRead}
                    onNavigate={onOpenUnreadItem}
                  />
                ))}
              </div>
            </section>
          );
        })}
      </div>

      {/* Pagination & Next-Page Error Boundary */}
      {isFetchNextPageError && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border axiom-border-warning axiom-bg-warning px-4 py-3 text-xs axiom-text-warning" role="alert">
          <span>Additional notifications could not be loaded.</span>
          <Button
            variant="neutralSecondary"
            size="sm"
            onClick={onLoadMore}
            disabled={isFetchingNextPage}
          >
            Retry loading more
          </Button>
        </div>
      )}

      {hasNextPage && (
        <div className="flex justify-center pt-2">
          <Button
            variant="neutralSecondary"
            size="md"
            onClick={onLoadMore}
            disabled={isFetchingNextPage}
          >
            {isFetchingNextPage ? (
              <>
                <Spinner size="sm" className="mr-2 h-4 w-4" />
                <span>Loading more notifications…</span>
              </>
            ) : (
              <span>Load more</span>
            )}
          </Button>
        </div>
      )}
    </div>
  );
}
