"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useInfiniteQuery, useQuery, useQueryClient, type InfiniteData } from "@tanstack/react-query";
import { CalendarDays, ChevronDown, Clock3, Filter, RefreshCw, Search, X } from "lucide-react";
import { ACTIVITY_CATEGORIES, ACTIVITY_EVENT_TYPES, activityApi, activityEventCategory } from "@/lib/api/activity";
import type { ActivityCategory, ActivityEventType, ActivityListingResponse } from "@/lib/api/activity";
import { projectsApi } from "@/lib/api/projects";
import { activityKeys, workspaceKeys } from "@/lib/query-client";
import type { Project } from "@/types/project";
import { ApiError } from "@/types/api";
import { Breadcrumbs } from "@/components/navigation/Breadcrumbs";
import { Button } from "@/components/ui/Button";
import { Alert } from "@/components/ui/Alert";
import { Spinner } from "@/components/ui/Spinner";
import { actorIcon, actorLabel, eventPresentation, eventToneClass, localDateBoundary, localDateHeading, localPresetRange, safeActivityPath, safeFailureLabel } from "./presentation";
import type { ActivityListingItem } from "@/lib/api/activity";

type CategoryFilter = ActivityCategory | "all";
type DatePreset = "all" | "today" | "7days" | "30days" | "custom";
const PAGE_SIZE = 30;

const CATEGORY_LABELS: Record<CategoryFilter, string> = {
  all: "All activity", research: "Research", projects: "Projects", documents: "Documents", workspace: "Workspace",
};

const EVENT_LABELS: Record<ActivityEventType, string> = {
  "research.submitted": "Research submitted",
  "research.started": "Research started",
  "research.completed": "Research completed",
  "research.failed": "Research failed",
  "research.cancellation_requested": "Cancellation requested",
  "research.cancelled": "Research cancelled",
  "research.recovered": "Research recovered",
  "research.report_generated": "Report generated",
  "project.created": "Project created",
  "project.renamed": "Project renamed",
  "project.description_updated": "Description updated",
  "project.soft_deleted": "Project deleted",
  "document.uploaded": "Document uploaded",
  "document.processing_started": "Processing started",
  "document.indexed": "Document indexed",
  "document.processing_failed": "Processing failed",
  "document.attached_to_project": "Attached to project",
  "document.detached_from_project": "Removed from project",
  "workspace.created": "Workspace created",
  "workspace.renamed": "Workspace renamed",
};

function normalizeSearch(value: string): string {
  return value.slice(0, 200).split(/\s+/).filter(Boolean).join(" ");
}

function mergePages(pages: ActivityListingResponse[]): ActivityListingItem[] {
  const seen = new Set<string>();
  return pages.flatMap((page) => page.items).filter((event) => {
    if (seen.has(event.id)) return false;
    seen.add(event.id);
    return true;
  });
}

function groupByLocalDate(events: ActivityListingItem[]): [string, ActivityListingItem[]][] {
  const groups = new Map<string, ActivityListingItem[]>();
  for (const event of events) {
    const date = new Date(event.occurred_at);
    if (!Number.isFinite(date.getTime())) continue;
    const key = `${date.getFullYear()}-${date.getMonth()}-${date.getDate()}`;
    const group = groups.get(key) ?? [];
    group.push(event);
    groups.set(key, group);
  }
  return Array.from(groups.entries());
}

function formatTime(value: string): string {
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" }).format(date) : "Time unavailable";
}

function isUnauthorized(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 401 || error.status === 403 || error.status === 404);
}

function fieldClass() {
  return "h-10 w-full rounded-md border axiom-border axiom-bg-elevated px-3 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus";
}

export default function ActivityPage() {
  const params = useParams();
  const workspaceId = typeof params.workspaceId === "string" ? params.workspaceId : "";
  const queryClient = useQueryClient();
  const [category, setCategory] = useState<CategoryFilter>("all");
  const [eventType, setEventType] = useState<ActivityEventType | "">("");
  const [projectId, setProjectId] = useState("");
  const [sort, setSort] = useState<"newest" | "oldest">("newest");
  const [searchText, setSearchText] = useState("");
  const [effectiveSearch, setEffectiveSearch] = useState("");
  const [datePreset, setDatePreset] = useState<DatePreset>("all");
  const [customFrom, setCustomFrom] = useState("");
  const [customThrough, setCustomThrough] = useState("");
  const [visible, setVisible] = useState(true);
  const [refreshNotice, setRefreshNotice] = useState(false);
  const [refreshError, setRefreshError] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [accessLost, setAccessLost] = useState(false);

  useEffect(() => {
    setVisible(document.visibilityState === "visible");
    const update = () => setVisible(document.visibilityState === "visible");
    document.addEventListener("visibilitychange", update);
    return () => document.removeEventListener("visibilitychange", update);
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(() => setEffectiveSearch(normalizeSearch(searchText)), 300);
    return () => window.clearTimeout(timer);
  }, [searchText]);

  useEffect(() => {
    setCategory("all"); setEventType(""); setProjectId(""); setSort("newest");
    setSearchText(""); setEffectiveSearch(""); setDatePreset("all"); setCustomFrom(""); setCustomThrough("");
    setRefreshNotice(false); setAccessLost(false);
  }, [workspaceId]);

  const dateRange = useMemo(() => {
    if (datePreset === "today" || datePreset === "7days" || datePreset === "30days") return localPresetRange(datePreset);
    if (datePreset !== "custom") return { from: undefined, before: undefined };
    if (!customFrom && !customThrough) return { error: "Choose a start date, an end date, or both." };
    const from = customFrom ? localDateBoundary(customFrom) : null;
    const before = customThrough ? localDateBoundary(customThrough, true) : null;
    if ((customFrom && !from) || (customThrough && !before)) return { error: "Enter valid calendar dates." };
    if (customFrom && customThrough && from && before && new Date(from) >= new Date(before)) return { error: "The end date must be on or after the start date." };
    return { from: from ?? undefined, before: before ?? undefined };
  }, [datePreset, customFrom, customThrough]);

  const dateError = "error" in dateRange ? dateRange.error : null;

  const filters = useMemo(() => ({
    search: effectiveSearch || undefined,
    category: category === "all" ? undefined : category,
    event_type: eventType || undefined,
    project_id: projectId || undefined,
    occurred_from: "error" in dateRange ? undefined : dateRange.from,
    occurred_before: "error" in dateRange ? undefined : dateRange.before,
    sort,
  }), [effectiveSearch, category, eventType, projectId, dateRange, sort]);

  useEffect(() => {
    setRefreshNotice(false);
    setRefreshError(false);
  }, [filters]);

  const projectsQuery = useQuery({
    queryKey: workspaceKeys.projects(workspaceId),
    queryFn: () => projectsApi.listProjects(workspaceId),
    enabled: !!workspaceId,
  });

  const listingKey = activityKeys.listing(workspaceId, filters);
  const activityQuery = useInfiniteQuery({
    queryKey: listingKey,
    queryFn: ({ pageParam, signal }) => activityApi.listing(workspaceId, {
      ...filters,
      sort,
      page_size: PAGE_SIZE,
      cursor: pageParam,
    }, signal),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (lastPage) => lastPage.has_more && lastPage.next_cursor ? lastPage.next_cursor : undefined,
    enabled: !!workspaceId && !dateError && !accessLost,
  });

  const headFilters = useMemo(() => ({ ...filters, sort: "newest" as const }), [filters]);
  const headQuery = useQuery({
    queryKey: activityKeys.head(workspaceId, headFilters),
    queryFn: ({ signal }) => activityApi.listing(workspaceId, { ...headFilters, page_size: 1 }, signal),
    enabled: !!workspaceId && !dateError && !accessLost && visible && !!activityQuery.data,
    refetchInterval: visible ? 30_000 : false,
    refetchIntervalInBackground: false,
  });

  const unauthorized = isUnauthorized(activityQuery.error) || accessLost;
  useEffect(() => {
    if (unauthorized && workspaceId) {
      setAccessLost(true);
      void queryClient.cancelQueries({ queryKey: activityKeys.workspace(workspaceId) });
      queryClient.removeQueries({ queryKey: activityKeys.workspace(workspaceId) });
    }
  }, [unauthorized, workspaceId, queryClient]);
  useEffect(() => {
    if (isUnauthorized(headQuery.error)) setAccessLost(true);
  }, [headQuery.error]);

  const events = useMemo(() => mergePages(activityQuery.data?.pages ?? []), [activityQuery.data]);
  const grouped = useMemo(() => groupByLocalDate(events), [events]);
  const polledHeadId = headQuery.data?.items[0]?.id;
  useEffect(() => {
    if (polledHeadId && !events.some((event) => event.id === polledHeadId)) setRefreshNotice(true);
  }, [events, polledHeadId]);

  const handleRefresh = useCallback(async () => {
    if (dateError || unauthorized || refreshing) return;
    setRefreshing(true);
    setRefreshError(false);
    setRefreshNotice(false);
    try {
      const page = await activityApi.listing(workspaceId, { ...filters, sort, page_size: PAGE_SIZE });
      await queryClient.cancelQueries({ queryKey: listingKey, exact: true });
      queryClient.setQueryData<InfiniteData<ActivityListingResponse, string | undefined>>(listingKey, {
        pages: [page],
        pageParams: [undefined],
      });
      setRefreshNotice(false);
      setAccessLost(false);
      void headQuery.refetch();
    } catch (error) {
      setRefreshError(true);
      if (isUnauthorized(error)) setAccessLost(true);
    } finally {
      setRefreshing(false);
    }
  }, [headQuery, workspaceId, filters, sort, queryClient, listingKey, dateError, unauthorized, refreshing]);

  const clearFilters = () => {
    setCategory("all"); setEventType(""); setProjectId(""); setSort("newest");
    setSearchText(""); setEffectiveSearch(""); setDatePreset("all"); setCustomFrom(""); setCustomThrough("");
  };
  const hasFilters = category !== "all" || eventType !== "" || projectId !== "" || sort !== "newest" || !!effectiveSearch || datePreset !== "all";
  const categoryEvents = category === "all" ? ACTIVITY_EVENT_TYPES : ACTIVITY_EVENT_TYPES.filter((type) => activityEventCategory(type) === category);

  const renderEvent = (event: ActivityListingItem) => {
    const knownEvent = (ACTIVITY_EVENT_TYPES as readonly string[]).includes(event.event_type);
    const mapping = eventPresentation(event.event_type);
    const Icon = mapping.icon;
    const ActorIcon = actorIcon(event.actor_type);
    const metadata = event.metadata_supported && event.schema_version === 1 ? event.metadata : {};
    const failure = safeFailureLabel(metadata.failure_code);
    const resourceLabel = event.resource_label?.trim() || "Workspace item";
    const primaryPath = event.navigation_available && knownEvent && event.schema_version === 1 ? safeActivityPath(event.navigation_path, workspaceId, event.resource_type) : null;
    const projectPath = safeActivityPath(event.related_project_navigation_path, workspaceId, "project");
    const timestamp = new Date(event.occurred_at);
    const dateTime = Number.isFinite(timestamp.getTime()) ? timestamp.toISOString() : undefined;
    return (
      <li key={event.id} className="relative grid grid-cols-[2.5rem_minmax(0,1fr)] gap-3 pb-6 last:pb-0">
        <div className={`z-10 flex h-9 w-9 items-center justify-center rounded-full ${eventToneClass(mapping.tone)}`} aria-hidden="true"><Icon className="h-4 w-4" /></div>
        <div className="min-w-0 rounded-lg border axiom-border-soft axiom-bg-elevated p-3 sm:p-4">
          <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
            <div className="min-w-0">
              <h3 className="text-sm font-semibold axiom-text-primary">{mapping.title}</h3>
              {primaryPath ? <Link href={primaryPath} className="mt-1 inline-block max-w-full truncate text-sm axiom-text-secondary underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus" aria-label={`Open ${resourceLabel}`}>{resourceLabel}</Link> : <p className="mt-1 truncate text-sm axiom-text-secondary">{resourceLabel}</p>}
              {metadata.previous_name && metadata.new_name && <p className="mt-1 break-words text-xs axiom-text-muted">{metadata.previous_name} <span aria-hidden="true">→</span> {metadata.new_name}</p>}
              {failure && <p className="mt-1 text-xs axiom-text-muted">{failure}</p>}
              {event.related_project_name && <p className="mt-2 text-xs axiom-text-muted">Project: {projectPath ? <Link href={projectPath} className="underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus">{event.related_project_name}</Link> : <span>{event.related_project_name}{event.related_project_id ? " (historical)" : ""}</span>}</p>}
            </div>
            <time className="shrink-0 text-xs tabular-nums axiom-text-muted" dateTime={dateTime}>{formatTime(event.occurred_at)}</time>
          </div>
          <div className="mt-3 flex items-center gap-1.5 text-xs axiom-text-muted"><ActorIcon className="h-3.5 w-3.5" aria-hidden="true" />{actorLabel(event.actor_type)}</div>
        </div>
      </li>
    );
  };

  return (
    <div className="space-y-6">
      <Breadcrumbs items={[{ label: "Workspace", href: `/w/${workspaceId}` }, { label: "Activity" }]} />
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div><h1 className="text-2xl font-semibold tracking-tight axiom-text-primary">Activity</h1><p className="mt-1 text-sm axiom-text-muted">Track everything happening across your workspace.</p></div>
        <Button type="button" variant="outline" size="sm" onClick={handleRefresh} disabled={activityQuery.isPending || headQuery.isFetching || refreshing || unauthorized || !!dateError} aria-label="Refresh activity">
          <RefreshCw className={`mr-2 h-4 w-4 ${headQuery.isFetching || refreshing ? "animate-spin motion-reduce:animate-none" : ""}`} aria-hidden="true" />Refresh
        </Button>
      </header>

      <section className="space-y-4" aria-label="Activity filters">
        <div className="relative max-w-2xl">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 axiom-text-muted" aria-hidden="true" />
          <label htmlFor="activity-search" className="sr-only">Search activity</label>
          <input id="activity-search" type="search" maxLength={200} value={searchText} onChange={(event) => setSearchText(event.target.value)} placeholder="Search activity..." className={`${fieldClass()} pl-9 pr-10`} />
          {searchText && <button type="button" onClick={() => { setSearchText(""); setEffectiveSearch(""); }} className="absolute right-2 top-1/2 inline-flex h-8 w-8 -translate-y-1/2 items-center justify-center rounded axiom-text-muted hover:axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus" aria-label="Clear activity search"><X className="h-4 w-4" aria-hidden="true" /></button>}
          <p className="mt-1 text-xs axiom-text-muted">Search matches whole words in resource labels; every search term must match.</p>
        </div>

        <div role="group" aria-label="Activity category" className="flex flex-wrap gap-2">
          {(["all", ...ACTIVITY_CATEGORIES] as CategoryFilter[]).map((item) => <button key={item} type="button" aria-pressed={category === item} onClick={() => { setCategory(item); if (eventType && item !== "all" && activityEventCategory(eventType) !== item) setEventType(""); }} className={`rounded-md border px-3 py-2 text-sm transition-colors motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus ${category === item ? "axiom-border-interactive axiom-bg-active axiom-text-primary" : "axiom-border-soft axiom-text-muted hover:axiom-bg-hover hover:axiom-text-primary"}`}>{CATEGORY_LABELS[item]}</button>)}
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-[repeat(4,minmax(0,1fr))_auto]">
          <label className="block space-y-1 text-xs axiom-text-muted"><span className="flex items-center gap-1"><Filter className="h-3.5 w-3.5" aria-hidden="true" />Project</span><span className="relative block"><select aria-label="Filter by project" value={projectId} onChange={(event) => setProjectId(event.target.value)} className={`${fieldClass()} appearance-none pr-8`}><option value="">All projects</option>{(projectsQuery.data ?? []).filter((project: Project) => project.workspace_id === workspaceId).map((project) => <option key={project.id} value={project.id}>{project.name}</option>)}</select><ChevronDown className="pointer-events-none absolute right-3 top-1/2 h-4 w-4 -translate-y-1/2" aria-hidden="true" /></span></label>
          <label className="block space-y-1 text-xs axiom-text-muted"><span>Event type</span><span className="relative block"><select aria-label="Filter by event type" value={eventType} onChange={(event) => setEventType(event.target.value as ActivityEventType | "")} className={`${fieldClass()} appearance-none pr-8`}><option value="">All event types</option>{categoryEvents.map((type) => <option key={type} value={type}>{EVENT_LABELS[type]}</option>)}</select><ChevronDown className="pointer-events-none absolute right-3 top-1/2 h-4 w-4 -translate-y-1/2" aria-hidden="true" /></span></label>
          <label className="block space-y-1 text-xs axiom-text-muted"><span className="flex items-center gap-1"><CalendarDays className="h-3.5 w-3.5" aria-hidden="true" />Date range</span><span className="relative block"><select aria-label="Filter by date range" value={datePreset} onChange={(event) => setDatePreset(event.target.value as DatePreset)} className={`${fieldClass()} appearance-none pr-8`}><option value="all">All time</option><option value="today">Today</option><option value="7days">Last 7 days</option><option value="30days">Last 30 days</option><option value="custom">Custom range</option></select><ChevronDown className="pointer-events-none absolute right-3 top-1/2 h-4 w-4 -translate-y-1/2" aria-hidden="true" /></span></label>
          <label className="block space-y-1 text-xs axiom-text-muted"><span className="flex items-center gap-1"><Clock3 className="h-3.5 w-3.5" aria-hidden="true" />Sort</span><span className="relative block"><select aria-label="Sort activity" value={sort} onChange={(event) => setSort(event.target.value as "newest" | "oldest")} className={`${fieldClass()} appearance-none pr-8`}><option value="newest">Newest first</option><option value="oldest">Oldest first</option></select><ChevronDown className="pointer-events-none absolute right-3 top-1/2 h-4 w-4 -translate-y-1/2" aria-hidden="true" /></span></label>
          {hasFilters && <div className="flex items-end"><Button type="button" variant="ghost" size="sm" onClick={clearFilters}>Clear filters</Button></div>}
        </div>
        {datePreset === "custom" && <div className="flex flex-wrap items-end gap-3 rounded-md border axiom-border-soft axiom-bg-secondary p-3"><label className="space-y-1 text-xs axiom-text-muted">From date<input aria-label="Custom start date" type="date" value={customFrom} onChange={(event) => setCustomFrom(event.target.value)} className={fieldClass()} /></label><label className="space-y-1 text-xs axiom-text-muted">Through date<input aria-label="Custom end date" type="date" value={customThrough} onChange={(event) => setCustomThrough(event.target.value)} className={fieldClass()} /></label>{dateError && <p role="alert" className="pb-2 text-sm axiom-text-error">{dateError}</p>}</div>}
      </section>

      {refreshNotice && <div role="status" aria-live="polite" className="flex flex-wrap items-center justify-between gap-2 rounded-md border axiom-border-soft axiom-bg-secondary px-3 py-2 text-sm axiom-text-primary"><span>New activity is available.</span><Button type="button" variant="outline" size="sm" onClick={handleRefresh}>Refresh activity</Button></div>}
      {refreshError && <p role="status" className="text-sm axiom-text-warning">Activity could not be refreshed. Your current list is unchanged.</p>}

      {unauthorized ? <Alert variant="danger" title="Activity unavailable">This workspace is unavailable to your account. The cached Activity list has been cleared.</Alert> : null}
      {!unauthorized && !dateError && activityQuery.isPending && <div className="flex items-center gap-3 py-12 text-sm axiom-text-muted" role="status" aria-live="polite"><Spinner size="sm" className="motion-reduce:animate-none" />Loading workspace activity…</div>}
      {!unauthorized && activityQuery.isError && !activityQuery.data && <Alert variant="danger" title="Unable to load Activity"><span>Activity could not be loaded. Please try again.</span><Button type="button" variant="outline" size="sm" className="mt-3" onClick={() => void activityQuery.refetch()}>Retry</Button></Alert>}
      {!unauthorized && activityQuery.isError && activityQuery.data && <p role="status" className="rounded-md border axiom-border-soft axiom-bg-secondary p-3 text-sm axiom-text-warning">The latest refresh failed. Previously loaded Activity remains available.</p>}
      {!unauthorized && !activityQuery.isError && activityQuery.data && events.length === 0 && <div className="rounded-lg border axiom-border-soft axiom-bg-elevated px-5 py-10 text-center"><h2 className="font-medium axiom-text-primary">{hasFilters ? "No matching activity" : "No activity yet"}</h2><p className="mt-2 text-sm axiom-text-muted">{hasFilters ? "Try changing or clearing your filters." : "New workspace actions will appear here."}</p>{hasFilters && <Button type="button" variant="outline" size="sm" className="mt-4" onClick={clearFilters}>Clear filters</Button>}</div>}
      {!unauthorized && grouped.length > 0 && <div aria-label="Activity timeline" aria-busy={activityQuery.isFetchingNextPage}>
        {grouped.map(([key, dayEvents]) => <section key={key} className="mb-7 last:mb-0"><h2 className="mb-3 text-sm font-semibold axiom-text-primary">{localDateHeading(dayEvents[0].occurred_at)}</h2><ol className="relative space-y-0 before:absolute before:bottom-3 before:left-[1.1rem] before:top-3 before:w-px before:bg-[color:var(--axiom-border-soft)]">{dayEvents.map(renderEvent)}</ol></section>)}
      </div>}
      {!unauthorized && !dateError && activityQuery.hasNextPage && <div className="flex justify-center"><Button type="button" variant="outline" onClick={() => void activityQuery.fetchNextPage({ cancelRefetch: false })} disabled={activityQuery.isFetchingNextPage} isLoading={activityQuery.isFetchingNextPage}>Load more activity</Button></div>}
      {!unauthorized && activityQuery.isFetchNextPageError && <div className="flex flex-wrap items-center justify-center gap-3" role="status"><p className="text-sm axiom-text-error">More activity could not be loaded.</p><Button type="button" variant="outline" size="sm" onClick={() => void activityQuery.fetchNextPage({ cancelRefetch: false })}>Retry</Button></div>}
      {!unauthorized && activityQuery.data?.pages.at(-1)?.has_more && !activityQuery.data.pages.at(-1)?.next_cursor && <p className="text-center text-xs axiom-text-warning" role="status">More activity exists, but the continuation is unavailable. Refresh the list to continue.</p>}
      {!unauthorized && activityQuery.data && !activityQuery.hasNextPage && !activityQuery.data.pages.at(-1)?.has_more && events.length > 0 && <p className="text-center text-xs axiom-text-muted" role="status">You’re viewing all matching activity.</p>}
      {!unauthorized && projectsQuery.isError && <p className="text-xs axiom-text-muted" role="status">Project filters are unavailable right now. Activity remains workspace-scoped.</p>}
      {headQuery.isError && activityQuery.data && !unauthorized && <p className="text-xs axiom-text-warning" role="status">Automatic refresh is temporarily unavailable. Use Refresh to try again.</p>}
    </div>
  );
}
