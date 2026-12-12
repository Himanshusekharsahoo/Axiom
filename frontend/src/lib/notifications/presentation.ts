import { Ban, CheckCircle2, FileCheck2, XCircle, type LucideIcon } from "lucide-react";
import type {
  NotificationEventType,
  NotificationFailureCode,
  NotificationNavigationTarget,
} from "@/types/notifications";

export interface NotificationEventPresentation {
  title: string;
  icon: LucideIcon;
  toneClass: string;
}

export const NOTIFICATION_EVENT_PRESENTATION: Record<
  NotificationEventType,
  NotificationEventPresentation
> = {
  "research.completed": {
    title: "Research completed",
    icon: CheckCircle2,
    toneClass: "axiom-text-success axiom-bg-success",
  },
  "research.failed": {
    title: "Research failed",
    icon: XCircle,
    toneClass: "axiom-text-error axiom-bg-error",
  },
  "research.cancelled": {
    title: "Research cancelled",
    icon: Ban,
    toneClass: "axiom-text-muted axiom-bg-neutral",
  },
  "document.indexed": {
    title: "Document indexed",
    icon: FileCheck2,
    toneClass: "axiom-text-success axiom-bg-success",
  },
};

const FAILURE_CODE_LABELS: Record<NotificationFailureCode, string> = {
  validation: "Input validation failed",
  provider: "Research provider error",
  timeout: "Execution timed out",
  storage: "Storage operation failed",
  unsupported: "Unsupported operation",
  other: "Execution could not complete",
};

const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function getNotificationPresentation(
  eventType: NotificationEventType
): NotificationEventPresentation {
  return NOTIFICATION_EVENT_PRESENTATION[eventType];
}

export function getSafeFailureCodeLabel(code: NotificationFailureCode | null): string | null {
  return code ? FAILURE_CODE_LABELS[code] ?? null : null;
}

export function isValidUuid(value: unknown): value is string {
  return typeof value === "string" && UUID_PATTERN.test(value);
}

/**
 * Validates typed backend navigation against strict internal AXIOM route shapes.
 */
export function resolveSafeNotificationHref(navigation: NotificationNavigationTarget): string | null {
  if (!navigation.available) {
    return null;
  }

  const { target_type: targetType, workspace_id: workspaceId, resource_id: resourceId, path } = navigation;
  if (!isValidUuid(workspaceId) || !isValidUuid(resourceId) || typeof path !== "string") {
    return null;
  }

  const trimmedPath = path.trim();
  if (
    !trimmedPath.startsWith("/w/") ||
    trimmedPath.startsWith("//") ||
    trimmedPath.includes("\\") ||
    trimmedPath.includes("..") ||
    trimmedPath.includes("?") ||
    trimmedPath.includes("#") ||
    /^[a-zA-Z][a-zA-Z\d+-.]*:/.test(trimmedPath)
  ) {
    return null;
  }

  if (targetType === "research_detail") {
    const expected = `/w/${workspaceId}/research/${resourceId}`;
    return trimmedPath.toLowerCase() === expected.toLowerCase() ? expected : null;
  }

  if (targetType === "knowledge_base") {
    const expected = `/w/${workspaceId}/knowledge`;
    return trimmedPath.toLowerCase() === expected.toLowerCase() ? expected : null;
  }

  return null;
}

export function formatNotificationRelativeTime(isoTimestamp: string, nowMs = Date.now()): string {
  const parsed = Date.parse(isoTimestamp);
  if (!Number.isFinite(parsed)) {
    return "Time unavailable";
  }

  const diffSeconds = Math.floor((nowMs - parsed) / 1000);
  if (diffSeconds < 60) {
    return "Just now";
  }
  const diffMinutes = Math.floor(diffSeconds / 60);
  if (diffMinutes < 60) {
    return `${diffMinutes}m ago`;
  }
  const diffHours = Math.floor(diffMinutes / 60);
  if (diffHours < 24) {
    return `${diffHours}h ago`;
  }
  const diffDays = Math.floor(diffHours / 24);
  if (diffDays < 7) {
    return `${diffDays}d ago`;
  }
  return new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" }).format(
    new Date(parsed)
  );
}

export function formatNotificationDateHeading(isoTimestamp: string, now = new Date()): string {
  const date = new Date(isoTimestamp);
  if (!Number.isFinite(date.getTime())) {
    return "Earlier";
  }
  const dayStart = new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
  const todayStart = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const yesterdayStart = todayStart - 86_400_000;
  if (dayStart === todayStart) return "Today";
  if (dayStart === yesterdayStart) return "Yesterday";
  return new Intl.DateTimeFormat(undefined, { dateStyle: "full" }).format(date);
}

export function formatNotificationTimeOfDay(isoTimestamp: string): string {
  const date = new Date(isoTimestamp);
  if (!Number.isFinite(date.getTime())) {
    return "Time unavailable";
  }
  return new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" }).format(date);
}
