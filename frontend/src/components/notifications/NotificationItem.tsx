"use client";

import React from "react";
import Link from "next/link";
import { ArrowUpRight, Check, Lock } from "lucide-react";
import {
  formatNotificationRelativeTime,
  formatNotificationTimeOfDay,
  getNotificationPresentation,
  getSafeFailureCodeLabel,
  resolveSafeNotificationHref,
} from "@/lib/notifications/presentation";
import type { NotificationItem as NotificationRecord } from "@/types/notifications";

interface NotificationItemProps {
  item: NotificationRecord;
  compact?: boolean;
  isMarking?: boolean;
  onMarkRead: (notificationId: string) => void;
  onNavigate?: (item: NotificationRecord) => void;
}

export function NotificationItem({
  item,
  compact = false,
  isMarking = false,
  onMarkRead,
  onNavigate,
}: NotificationItemProps) {
  const presentation = getNotificationPresentation(item.event_type);
  const Icon = presentation.icon;
  const safeHref = resolveSafeNotificationHref(item.navigation);
  const failureLabel = getSafeFailureCodeLabel(item.failure_code);
  const resourceLabel = item.resource_label?.trim() || null;
  const relativeCreated = formatNotificationRelativeTime(item.created_at);
  const exactCreatedTitle = `Notified ${formatNotificationTimeOfDay(item.created_at)} · Event ${formatNotificationTimeOfDay(item.occurred_at)}`;

  const handleOpen = () => {
    onNavigate?.(item);
  };

  const mainContent = (
    <div className="min-w-0 flex-1 space-y-1">
      <div className="flex flex-wrap items-center gap-1.5">
        {!item.is_read && (
          <span
            className="inline-flex items-center gap-1 text-[11px] font-semibold axiom-text-accent"
            aria-label="Unread notification"
          >
            <span className="h-2 w-2 rounded-full axiom-bg-accent" aria-hidden="true" />
            <span>Unread</span>
          </span>
        )}
        <span className="text-sm font-semibold axiom-text-primary leading-snug">
          {presentation.title}
        </span>
        {!compact && item.is_read && (
          <span className="text-[11px] axiom-text-muted">Read</span>
        )}
      </div>

      {resourceLabel && (
        <p className="text-xs sm:text-sm axiom-text-secondary break-words line-clamp-2">
          {resourceLabel}
        </p>
      )}

      {failureLabel && (
        <p className="text-xs axiom-text-error">
          Cause: {failureLabel}
        </p>
      )}

      <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] axiom-text-muted">
        {item.workspace_name && (
          <span className="truncate max-w-[14rem] font-medium">{item.workspace_name}</span>
        )}
        {item.workspace_name && <span aria-hidden="true">·</span>}
        <time dateTime={item.created_at} title={exactCreatedTitle}>
          {relativeCreated}
        </time>
        {!safeHref && (
          <>
            <span aria-hidden="true">·</span>
            <span className="inline-flex items-center gap-1">
              <Lock className="h-3 w-3" aria-hidden="true" />
              <span>Resource unavailable</span>
            </span>
          </>
        )}
      </div>
    </div>
  );

  return (
    <div
      className={`flex items-start gap-3 transition-colors ${
        compact ? "px-3 py-2.5" : "px-4 py-3.5"
      } ${
        !item.is_read
          ? "axiom-bg-selected border-l-2 axiom-border-accent"
          : "axiom-bg-elevated"
      }`}
    >
      <div
        className={`mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-full ${presentation.toneClass}`}
        aria-hidden="true"
      >
        <Icon className="h-4 w-4" />
      </div>

      {safeHref ? (
        <Link
          href={safeHref}
          onClick={handleOpen}
          className="group flex min-w-0 flex-1 items-start justify-between gap-2 rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"
        >
          {mainContent}
          <ArrowUpRight
            className="mt-1 h-4 w-4 shrink-0 axiom-text-muted group-hover:axiom-text-primary transition-colors"
            aria-hidden="true"
          />
        </Link>
      ) : (
        mainContent
      )}

      {!item.is_read && (
        <button
          type="button"
          onClick={() => onMarkRead(item.id)}
          disabled={isMarking}
          aria-label={`Mark ${presentation.title}${resourceLabel ? ` (${resourceLabel})` : ""} as read`}
          title="Mark as read"
          className={`shrink-0 inline-flex items-center justify-center gap-1 rounded-md border axiom-border axiom-bg-secondary text-xs font-medium axiom-text-secondary hover:axiom-bg-hover hover:axiom-text-primary disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus ${
            compact ? "h-8 w-8" : "h-8 px-2.5"
          }`}
        >
          <Check className="h-3.5 w-3.5" aria-hidden="true" />
          {!compact && <span>Mark read</span>}
        </button>
      )}
    </div>
  );
}
