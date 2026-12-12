"use client";

import React, { useRef } from "react";
import { RotateCcw } from "lucide-react";
import { getNotificationPresentation } from "@/lib/notifications/presentation";
import {
  NOTIFICATION_V1_EVENT_TYPES,
  type NotificationCategoryFilter,
  type NotificationEventType,
  type NotificationReadStatusFilter,
} from "@/types/notifications";
import type { Workspace } from "@/types/workspace";

interface NotificationFiltersProps {
  readStatus: NotificationReadStatusFilter;
  category: NotificationCategoryFilter;
  eventType: NotificationEventType | "";
  workspaceId: string;
  workspaces: Workspace[];
  accountUnreadCount: number | null;
  hasNarrowingFilters: boolean;
  onReadStatusChange: (next: NotificationReadStatusFilter) => void;
  onCategoryChange: (next: NotificationCategoryFilter) => void;
  onEventTypeChange: (next: NotificationEventType | "") => void;
  onWorkspaceIdChange: (next: string) => void;
  onResetFilters: () => void;
}

const READ_TABS: { value: NotificationReadStatusFilter; label: string }[] = [
  { value: "all", label: "All" },
  { value: "unread", label: "Unread" },
  { value: "read", label: "Read" },
];

export function isEventCompatibleWithCategory(
  eventType: NotificationEventType,
  category: NotificationCategoryFilter
): boolean {
  if (category === "all") return true;
  if (category === "documents") return eventType === "document.indexed";
  return eventType !== "document.indexed";
}

export function NotificationFilters({
  readStatus,
  category,
  eventType,
  workspaceId,
  workspaces,
  accountUnreadCount,
  hasNarrowingFilters,
  onReadStatusChange,
  onCategoryChange,
  onEventTypeChange,
  onWorkspaceIdChange,
  onResetFilters,
}: NotificationFiltersProps) {
  const tabRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const compatibleEvents = NOTIFICATION_V1_EVENT_TYPES.filter((type) =>
    isEventCompatibleWithCategory(type, category)
  );

  const handleTabKeyDown = (event: React.KeyboardEvent<HTMLButtonElement>, index: number) => {
    let targetIndex: number | null = null;
    if (event.key === "ArrowRight") targetIndex = (index + 1) % READ_TABS.length;
    else if (event.key === "ArrowLeft") targetIndex = (index - 1 + READ_TABS.length) % READ_TABS.length;
    else if (event.key === "Home") targetIndex = 0;
    else if (event.key === "End") targetIndex = READ_TABS.length - 1;
    if (targetIndex === null) return;
    event.preventDefault();
    onReadStatusChange(READ_TABS[targetIndex].value);
    tabRefs.current[targetIndex]?.focus();
  };

  return (
    <div className="space-y-4">
      {/* Read-status Tabs */}
      <div
        role="tablist"
        aria-label="Notification read status"
        className="inline-flex flex-wrap items-center gap-1 rounded-lg border axiom-border axiom-bg-elevated p-1"
      >
        {READ_TABS.map((tab, index) => {
          const selected = readStatus === tab.value;
          const showUnreadCountBadge =
            tab.value === "unread" &&
            !hasNarrowingFilters &&
            accountUnreadCount !== null;

          return (
            <button
              key={tab.value}
              ref={(el) => {
                tabRefs.current[index] = el;
              }}
              type="button"
              role="tab"
              aria-selected={selected}
              onClick={() => onReadStatusChange(tab.value)}
              onKeyDown={(event) => handleTabKeyDown(event, index)}
              className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus ${
                selected
                  ? "axiom-bg-active axiom-text-primary"
                  : "axiom-text-muted hover:axiom-bg-hover hover:axiom-text-primary"
              }`}
            >
              <span>{tab.label}</span>
              {showUnreadCountBadge && (
                <span className="rounded-full axiom-bg-secondary px-1.5 py-0.5 text-[10px] font-semibold tabular-nums axiom-text-secondary">
                  {accountUnreadCount > 99 ? "99+" : accountUnreadCount}
                </span>
              )}
            </button>
          );
        })}
      </div>

      {/* Category, Event & Workspace Filters */}
      <div className="flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-end">
        <div className="min-w-[10rem] flex-1 sm:max-w-[13rem]">
          <label
            htmlFor="notification-category-filter"
            className="mb-1 block text-xs font-medium axiom-text-muted"
          >
            Category
          </label>
          <select
            id="notification-category-filter"
            value={category}
            onChange={(e) => {
              const nextCategory = e.target.value as NotificationCategoryFilter;
              onCategoryChange(nextCategory);
              if (eventType && !isEventCompatibleWithCategory(eventType, nextCategory)) {
                onEventTypeChange("");
              }
            }}
            className="h-10 w-full rounded-md border axiom-border axiom-bg-elevated px-3 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"
          >
            <option value="all">All categories</option>
            <option value="research">Research</option>
            <option value="documents">Documents</option>
          </select>
        </div>

        <div className="min-w-[11rem] flex-1 sm:max-w-[14rem]">
          <label
            htmlFor="notification-event-filter"
            className="mb-1 block text-xs font-medium axiom-text-muted"
          >
            Event type
          </label>
          <select
            id="notification-event-filter"
            value={eventType}
            onChange={(e) => onEventTypeChange((e.target.value as NotificationEventType) || "")}
            className="h-10 w-full rounded-md border axiom-border axiom-bg-elevated px-3 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"
          >
            <option value="">All events</option>
            {compatibleEvents.map((type) => (
              <option key={type} value={type}>
                {getNotificationPresentation(type).title}
              </option>
            ))}
          </select>
        </div>

        <div className="min-w-[12rem] flex-1 sm:max-w-[16rem]">
          <label
            htmlFor="notification-workspace-filter"
            className="mb-1 block text-xs font-medium axiom-text-muted"
          >
            Workspace
          </label>
          <select
            id="notification-workspace-filter"
            value={workspaceId}
            onChange={(e) => onWorkspaceIdChange(e.target.value)}
            className="h-10 w-full rounded-md border axiom-border axiom-bg-elevated px-3 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"
          >
            <option value="">All workspaces</option>
            {workspaces.map((ws) => (
              <option key={ws.id} value={ws.id}>
                {ws.name}
              </option>
            ))}
          </select>
        </div>

        {(readStatus !== "all" || hasNarrowingFilters) && (
          <button
            type="button"
            onClick={onResetFilters}
            className="inline-flex h-10 items-center justify-center gap-1.5 rounded-md border axiom-border axiom-bg-secondary px-3 text-xs font-medium axiom-text-secondary hover:axiom-bg-hover hover:axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"
          >
            <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
            <span>Reset filters</span>
          </button>
        )}
      </div>
    </div>
  );
}
