import type { AnalyticsRequest, AnalyticsTab, ExecutionMode } from "@/lib/api/analytics";

export type AnalyticsDatePreset = "7days" | "30days" | "90days" | "all" | "custom";

export interface DateRangeSelection {
  preset: AnalyticsDatePreset;
  customFrom: string;
  customThrough: string;
}

export interface UtcDateRange {
  date_from?: string;
  date_before?: string;
}

function parseLocalDate(value: string): Date | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (!match) return null;
  const result = new Date(0);
  result.setFullYear(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
  result.setHours(0, 0, 0, 0);
  return result.getFullYear() === Number(match[1]) && result.getMonth() === Number(match[2]) - 1 && result.getDate() === Number(match[3])
    ? result
    : null;
}

function dateInputValue(value: Date): string {
  const year = value.getFullYear();
  const month = String(value.getMonth() + 1).padStart(2, "0");
  const day = String(value.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

export function analyticsTimezone(): string {
  return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
}

export function localDateRange(
  selection: DateRangeSelection,
  now = new Date(),
): { range: UtcDateRange | null; error: string | null } {
  if (selection.preset === "all") return { range: {}, error: null };
  let from: Date;
  let through: Date;
  if (selection.preset === "custom") {
    const parsedFrom = parseLocalDate(selection.customFrom);
    const parsedThrough = parseLocalDate(selection.customThrough);
    if (!parsedFrom || !parsedThrough) return { range: null, error: "Choose a valid start and end date." };
    if (parsedFrom > parsedThrough) return { range: null, error: "The start date must be on or before the end date." };
    from = parsedFrom;
    through = parsedThrough;
  } else {
    const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    through = new Date(today);
    from = new Date(today);
    const days = selection.preset === "7days" ? 7 : selection.preset === "30days" ? 30 : 90;
    from.setDate(from.getDate() - days + 1);
  }
  const exclusiveEnd = new Date(through);
  exclusiveEnd.setDate(exclusiveEnd.getDate() + 1);
  return {
    range: { date_from: from.toISOString(), date_before: exclusiveEnd.toISOString() },
    error: null,
  };
}

export function buildAnalyticsRequest(
  tab: AnalyticsTab,
  projectId: string,
  executionMode: ExecutionMode,
  range: UtcDateRange | null,
  timezone: string,
): AnalyticsRequest {
  return {
    tab,
    timezone,
    ...(projectId ? { project_id: projectId } : {}),
    ...(tab === "performance" ? { execution_mode: executionMode } : {}),
    ...(tab !== "knowledge_base" && range?.date_from ? { date_from: range.date_from } : {}),
    ...(tab !== "knowledge_base" && range?.date_before ? { date_before: range.date_before } : {}),
  };
}

export function dateRangeInputDefaults(now = new Date()): Pick<DateRangeSelection, "customFrom" | "customThrough"> {
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const from = new Date(today);
  from.setDate(from.getDate() - 29);
  return { customFrom: dateInputValue(from), customThrough: dateInputValue(today) };
}

export function formatPercent(value: number | null): string {
  return value === null || !Number.isFinite(value) ? "N/A" : `${new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 }).format(value * 100)}%`;
}

export function formatDuration(seconds: number | null): string {
  if (seconds === null || !Number.isFinite(seconds) || seconds < 0) return "N/A";
  if (seconds < 60) return `${new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 }).format(seconds)} sec`;
  const totalSeconds = Math.round(seconds);
  const totalMinutes = Math.floor(totalSeconds / 60);
  const remainder = totalSeconds % 60;
  if (totalMinutes < 60) return remainder ? `${totalMinutes} min ${remainder} sec` : `${totalMinutes} min`;
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  return minutes ? `${hours} hr ${minutes} min` : `${hours} hr`;
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "N/A";
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let value = bytes / 1024;
  let unit = units[0];
  for (let index = 1; value >= 1024 && index < units.length; index += 1) {
    value /= 1024;
    unit = units[index];
  }
  return `${new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 }).format(value)} ${unit}`;
}

export function formatPeriod(period: string, granularity: string): string {
  const date = new Date(`${period}T00:00:00`);
  if (!Number.isFinite(date.getTime())) return period;
  const options: Intl.DateTimeFormatOptions = granularity === "year" || granularity === "decade"
    ? { year: "numeric" }
    : granularity === "month"
      ? { year: "numeric", month: "short" }
      : { year: "numeric", month: "short", day: "numeric" };
  return new Intl.DateTimeFormat(undefined, options).format(date);
}

export function humanize(value: string): string {
  return value.replace(/[._-]+/g, " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
}

