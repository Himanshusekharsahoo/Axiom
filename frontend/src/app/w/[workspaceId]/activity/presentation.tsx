import {
  Activity as ActivityIcon,
  Ban,
  Bot,
  CheckCircle2,
  CircleAlert,
  FileCheck2,
  FilePlus2,
  FolderInput,
  FolderMinus,
  FolderPlus,
  FolderPen,
  FolderX,
  Play,
  RotateCcw,
  Sparkles,
  UserRound,
  type LucideIcon,
} from "lucide-react";
import type { ActivityEventType } from "@/lib/api/activity";

export interface EventPresentation {
  title: string;
  icon: LucideIcon;
  tone: "neutral" | "success" | "warning" | "danger";
}

export const EVENT_PRESENTATION: Record<ActivityEventType, EventPresentation> = {
  "research.submitted": { title: "Research submitted", icon: Sparkles, tone: "neutral" },
  "research.started": { title: "Research started", icon: Play, tone: "neutral" },
  "research.completed": { title: "Research completed", icon: CheckCircle2, tone: "success" },
  "research.failed": { title: "Research failed", icon: CircleAlert, tone: "danger" },
  "research.cancellation_requested": { title: "Research cancellation requested", icon: Ban, tone: "warning" },
  "research.cancelled": { title: "Research cancelled", icon: Ban, tone: "warning" },
  "research.recovered": { title: "Research recovered", icon: RotateCcw, tone: "neutral" },
  "research.report_generated": { title: "Research report generated", icon: FileCheck2, tone: "success" },
  "project.created": { title: "Project created", icon: FolderPlus, tone: "success" },
  "project.renamed": { title: "Project renamed", icon: FolderPen, tone: "neutral" },
  "project.description_updated": { title: "Project description updated", icon: FolderPen, tone: "neutral" },
  "project.soft_deleted": { title: "Project deleted", icon: FolderX, tone: "warning" },
  "document.uploaded": { title: "Document uploaded", icon: FilePlus2, tone: "neutral" },
  "document.processing_started": { title: "Document processing started", icon: Play, tone: "neutral" },
  "document.indexed": { title: "Document indexed", icon: FileCheck2, tone: "success" },
  "document.processing_failed": { title: "Document processing failed", icon: CircleAlert, tone: "danger" },
  "document.attached_to_project": { title: "Document attached to project", icon: FolderInput, tone: "neutral" },
  "document.detached_from_project": { title: "Document removed from project", icon: FolderMinus, tone: "warning" },
  "workspace.created": { title: "Workspace created", icon: FolderPlus, tone: "success" },
  "workspace.renamed": { title: "Workspace renamed", icon: FolderPen, tone: "neutral" },
};

const FAILURE_LABELS: Record<string, string> = {
  validation: "Input validation failed",
  provider: "A research or processing provider failed",
  timeout: "The operation timed out",
  storage: "A storage operation failed",
  unsupported: "The requested operation is unsupported",
  other: "The operation could not be completed",
};

const tones = {
  neutral: "axiom-text-muted axiom-bg-elevated",
  success: "axiom-text-success axiom-bg-success",
  warning: "axiom-text-warning axiom-bg-warning",
  danger: "axiom-text-error axiom-bg-error",
} as const;

export function eventPresentation(eventType: string): EventPresentation {
  return (EVENT_PRESENTATION as Record<string, EventPresentation>)[eventType] ?? {
    title: "Workspace activity",
    icon: ActivityIcon,
    tone: "neutral",
  };
}

export function eventToneClass(tone: EventPresentation["tone"]): string {
  return tones[tone];
}

export function actorLabel(actorType: string): string {
  if (actorType === "user") return "User";
  if (actorType === "worker") return "Worker";
  if (actorType === "system") return "System";
  return "Activity";
}

export function actorIcon(actorType: string): LucideIcon {
  return actorType === "user" ? UserRound : Bot;
}

export function safeFailureLabel(code: string | undefined): string | null {
  return code ? FAILURE_LABELS[code] ?? null : null;
}

const UUID = "[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}";

export function safeActivityPath(path: string | null, workspaceId: string, resourceType: string): string | null {
  if (!path || !/^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(workspaceId)) return null;
  const base = `/w/${workspaceId}`;
  if (resourceType === "workspace" && path === base) return path;
  if (resourceType === "research_job" && new RegExp(`^${base}/research/${UUID}$`, "i").test(path)) return path;
  if (resourceType === "project" && new RegExp(`^${base}/projects/${UUID}$`, "i").test(path)) return path;
  return null;
}

export function localDayStart(date: Date): Date {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate());
}

export function localDateBoundary(dateText: string, includeEndDay = false): string | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(dateText);
  if (!match) return null;
  const [, y, m, d] = match;
  const date = new Date(Number(y), Number(m) - 1, Number(d));
  if (date.getFullYear() !== Number(y) || date.getMonth() !== Number(m) - 1 || date.getDate() !== Number(d)) return null;
  if (includeEndDay) date.setDate(date.getDate() + 1);
  return date.toISOString();
}

export function localPresetRange(preset: "today" | "7days" | "30days", now = new Date()): { from: string; before: string } {
  const before = localDayStart(now);
  const start = new Date(before);
  start.setDate(start.getDate() - (preset === "today" ? 0 : preset === "7days" ? 6 : 29));
  const end = new Date(before);
  end.setDate(end.getDate() + 1);
  return { from: start.toISOString(), before: end.toISOString() };
}

export function localDateHeading(value: string, now = new Date()): string {
  const date = new Date(value);
  const today = localDayStart(now).getTime();
  const day = localDayStart(date).getTime();
  const yesterday = new Date(today);
  yesterday.setDate(yesterday.getDate() - 1);
  if (day === today) return "Today";
  if (day === yesterday.getTime()) return "Yesterday";
  return new Intl.DateTimeFormat(undefined, { dateStyle: "full" }).format(date);
}
