"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, ArrowRight, BookOpen, LayoutGrid, List, Plus, RefreshCw, Search, X } from "lucide-react";
import { researchApi } from "@/lib/api/research";
import { projectsApi } from "@/lib/api/projects";
import { workspacesApi } from "@/lib/api/workspaces";
import { workspaceKeys } from "@/lib/query-client";
import { useAuthStore } from "@/lib/auth-store";
import { ResearchJobCard } from "@/components/research/ResearchJobCard";
import { ResearchListingActions } from "@/components/research/ResearchListingActions";
import { ResearchCancellationDialog } from "@/components/research/ResearchCancellationDialog";
import { ResearchStatusBadge } from "@/components/research/ResearchStatusBadge";
import { Breadcrumbs } from "@/components/navigation/Breadcrumbs";
import { Button } from "@/components/ui/Button";
import { Alert } from "@/components/ui/Alert";
import { Spinner } from "@/components/ui/Spinner";
import { ApiError } from "@/types/api";
import { isActiveResearchJobStatus, type ResearchListingItem, type ResearchListingRequest, type ResearchListingResponse } from "@/types/research";

const PAGE_SIZE = 50;
const STATUSES = ["queued", "dispatching", "running", "cancel_requested", "completed", "failed", "cancelled"] as const;
const ENGINES = ["native", "storm", "costorm"] as const;
type ViewMode = "table" | "cards";
type Status = typeof STATUSES[number] | "all";
type Engine = typeof ENGINES[number] | "all";
type ListingQueryState = { project_id: string; status: Status; engine_family: Engine; sort: "newest" | "oldest"; view: ViewMode; skip: number };
const isUuid = (value: string | null): value is string => Boolean(value && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value));

function initialState(params: URLSearchParams): ListingQueryState {
  const status = params.get("status");
  const engine = params.get("engine_family");
  const sort = params.get("sort");
  const view = params.get("view");
  const rawSkip = Number(params.get("skip") ?? 0);
  return {
    project_id: isUuid(params.get("project_id")) ? params.get("project_id")! : "",
    status: STATUSES.includes(status as typeof STATUSES[number]) ? status as Status : "all",
    engine_family: ENGINES.includes(engine as typeof ENGINES[number]) ? engine as Engine : "all",
    sort: sort === "oldest" ? "oldest" : "newest",
    view: view === "cards" ? "cards" : "table",
    skip: Number.isSafeInteger(rawSkip) && rawSkip >= 0 ? Math.floor(rawSkip / PAGE_SIZE) * PAGE_SIZE : 0,
  };
}

function safeMessage(error: unknown): string {
  if (!(error instanceof ApiError)) return "The request could not be completed. Check your connection and refresh the research listing.";
  if (error.status === 401) return "Your session needs attention. Sign in again, then refresh this page.";
  if (error.status === 403) return "You do not have permission to view or manage research in this workspace.";
  if (error.status === 404) return "This research item is no longer available in this workspace. The listing has been refreshed.";
  if (error.status === 409) return "The research state changed before the request was accepted. The latest status is being refreshed.";
  if (error.status === 0 || error.status >= 500) return "The service did not confirm the request. Its current status is being refreshed; avoid repeating it until the listing updates.";
  return "The request was not accepted. Refresh the listing and try again if the action remains available.";
}

export default function AllResearchPage() {
  const params = useParams();
  const workspaceId = typeof params.workspaceId === "string" ? params.workspaceId : "";
  const router = useRouter();
  const searchParams = useSearchParams();
  const queryClient = useQueryClient();
  const currentUserId = useAuthStore((state) => state.user?.id);
  const workspaceIdRef = useRef(workspaceId);
  const accountIdRef = useRef(currentUserId);
  workspaceIdRef.current = workspaceId;
  accountIdRef.current = currentUserId;
  const [filters, setFilters] = useState<ListingQueryState>(() => initialState(new URLSearchParams(searchParams.toString())));
  const [search, setSearch] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [cancelTargetId, setCancelTargetId] = useState<string | null>(null);
  const [cancelError, setCancelError] = useState<string | null>(null);
  const [cancelRefreshing, setCancelRefreshing] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const cancelInFlight = useRef<string | null>(null);
  const searchParamsText = searchParams.toString();

  useEffect(() => {
    setCancelTargetId(null);
    setCancelError(null);
    setCancelRefreshing(false);
    cancelInFlight.current = null;
  }, [workspaceId]);

  useEffect(() => {
    setCancelTargetId(null);
    setCancelError(null);
    setCancelRefreshing(false);
    cancelInFlight.current = null;
  }, [currentUserId]);

  useEffect(() => {
    const timer = window.setTimeout(() => setDebouncedSearch(search.trim()), 300);
    return () => window.clearTimeout(timer);
  }, [search]);

  useEffect(() => {
    const next = initialState(new URLSearchParams(searchParamsText));
    setFilters(next);
  }, [searchParamsText]);

  const updateUrl = useCallback((next: ListingQueryState) => {
    const query = new URLSearchParams();
    if (next.project_id) query.set("project_id", next.project_id);
    if (next.status !== "all") query.set("status", next.status);
    if (next.engine_family !== "all") query.set("engine_family", next.engine_family);
    if (next.sort !== "newest") query.set("sort", next.sort);
    if (next.view !== "table") query.set("view", next.view);
    if (next.skip > 0) query.set("skip", String(next.skip));
    const suffix = query.toString();
    router.replace(suffix ? `?${suffix}` : `/w/${workspaceId}/research`, { scroll: false });
  }, [router, workspaceId]);

  const changeFilters = useCallback((patch: Partial<ListingQueryState>) => {
    const next = { ...filters, ...patch };
    if (patch.project_id !== undefined || patch.status !== undefined || patch.engine_family !== undefined || patch.sort !== undefined) next.skip = 0;
    setFilters(next);
    updateUrl(next);
    if (!cancelInFlight.current && (patch.project_id !== undefined || patch.status !== undefined || patch.engine_family !== undefined || patch.sort !== undefined || patch.skip !== undefined)) { setCancelTargetId(null); setCancelError(null); }
  }, [filters, updateUrl]);

  const projectQuery = useQuery({
    queryKey: workspaceKeys.projects(workspaceId),
    queryFn: () => projectsApi.listProjects(workspaceId),
    enabled: Boolean(workspaceId),
  });
  const memberQuery = useQuery({
    queryKey: workspaceKeys.members(workspaceId),
    queryFn: () => workspacesApi.listMembers(workspaceId),
    enabled: Boolean(workspaceId && currentUserId),
  });
  const role = memberQuery.data?.find((member) => member.user_id === currentUserId)?.role;
  const canManage = !memberQuery.isLoading && !memberQuery.isFetching && !memberQuery.isError && (role === "workspace_admin" || role === "researcher");
  const projectIsInvalid = Boolean(filters.project_id && projectQuery.data && !projectQuery.data.some((project) => project.id === filters.project_id));
  const request: ResearchListingRequest = useMemo(() => ({
    search: debouncedSearch || undefined,
    project_id: filters.project_id || undefined,
    status: filters.status === "all" ? undefined : filters.status,
    engine_family: filters.engine_family === "all" ? undefined : filters.engine_family,
    sort: filters.sort,
    skip: filters.skip,
    limit: PAGE_SIZE,
  }), [debouncedSearch, filters]);
  const listingQuery = useQuery<ResearchListingResponse>({
    queryKey: [...workspaceKeys.research(workspaceId), "management-listing", request],
    queryFn: () => researchApi.listManagement(workspaceId, request),
    enabled: Boolean(workspaceId && !projectIsInvalid),
    refetchInterval: (query) => {
      const error = query.state.error;
      if (error instanceof ApiError && [401, 403].includes(error.status)) return false;
      return query.state.data?.items.some((job) => isActiveResearchJobStatus(job.status)) ? 8000 : false;
    },
    refetchIntervalInBackground: false,
    retry: false,
  });
  const isForbidden = listingQuery.error instanceof ApiError && [401, 403].includes(listingQuery.error.status);

  useEffect(() => {
    if (!isForbidden && listingQuery.data && filters.skip > 0 && filters.skip >= listingQuery.data.total) {
      changeFilters({ skip: listingQuery.data.total > 0 ? Math.floor((listingQuery.data.total - 1) / PAGE_SIZE) * PAGE_SIZE : 0 });
    }
  }, [isForbidden, listingQuery.data, filters.skip, changeFilters]);

  const cancelMutation = useMutation({
    mutationFn: ({ targetWorkspaceId, jobId }: { targetWorkspaceId: string; jobId: string; targetUserId: string }) => researchApi.cancelJob(targetWorkspaceId, jobId),
    onSuccess: async (_response, variables) => {
      if (workspaceIdRef.current === variables.targetWorkspaceId && accountIdRef.current === variables.targetUserId) {
        setCancelTargetId(null);
        setCancelError(null);
        setCancelRefreshing(false);
        setNotice("Cancellation request accepted. The research status will update when execution stops.");
      }
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: workspaceKeys.research(variables.targetWorkspaceId) }),
        queryClient.invalidateQueries({ queryKey: workspaceKeys.telemetry(variables.targetWorkspaceId) }),
        queryClient.invalidateQueries({ queryKey: workspaceKeys.analytics(variables.targetWorkspaceId) }),
      ]);
    },
    onError: async (error, variables) => {
      if (workspaceIdRef.current !== variables.targetWorkspaceId || accountIdRef.current !== variables.targetUserId) return;
      setCancelRefreshing(true);
      setCancelError("Refreshing the authoritative research status…");
      const refreshed = await listingQuery.refetch();
      if (workspaceIdRef.current === variables.targetWorkspaceId && accountIdRef.current === variables.targetUserId) {
        setCancelRefreshing(false);
        if (refreshed.isError) {
          setCancelError(`${safeMessage(error)} The authoritative status could not be refreshed; no retry was sent.`);
          return;
        }
        const current = refreshed.data?.items.find((item) => item.id === variables.jobId);
        if (!current || !["queued", "dispatching", "running"].includes(current.status)) {
          setCancelTargetId(null);
          setCancelError(null);
        } else setCancelError(safeMessage(error));
      }
    },
    onSettled: (_data, _error, variables) => {
      const operation = `${variables.targetWorkspaceId}:${variables.targetUserId}:${variables.jobId}`;
      if (cancelInFlight.current === operation) cancelInFlight.current = null;
    },
  });

  useEffect(() => {
    if (!cancelTargetId || !listingQuery.data) return;
    const latest = listingQuery.data.items.find((item) => item.id === cancelTargetId);
    if (!latest && !cancelMutation.isPending) {
      setCancelTargetId(null);
      setCancelError(null);
      setNotice("The selected research is no longer in the current results. Refresh or adjust filters to confirm its status.");
      return;
    }
    if (latest && !["queued", "dispatching", "running"].includes(latest.status) && !cancelMutation.isPending) {
      setCancelTargetId(null);
      setCancelError(null);
      setNotice(`The selected research status is now ${latest.status.replaceAll("_", " ")}.`);
    }
  }, [cancelTargetId, listingQuery.data, cancelMutation.isPending]);

  const closeCancel = useCallback(() => { if (!cancelMutation.isPending && !cancelRefreshing) { setCancelTargetId(null); setCancelError(null); } }, [cancelMutation.isPending, cancelRefreshing]);
  const askToCancel = (job: ResearchListingItem) => {
    if (!canManage || !["queued", "dispatching", "running"].includes(job.status) || cancelInFlight.current) return;
    setCancelError(null);
    setCancelTargetId(job.id);
  };
  const confirmCancel = () => {
    const cancelTarget = listingQuery.data?.items.find((item) => item.id === cancelTargetId);
    if (!cancelTarget || !workspaceId || !currentUserId || !canManage || listingQuery.isFetching || listingQuery.isError || cancelInFlight.current || !["queued", "dispatching", "running"].includes(cancelTarget.status)) return;
    const capturedWorkspaceId = workspaceId;
    const capturedJobId = cancelTarget.id;
    cancelInFlight.current = `${capturedWorkspaceId}:${currentUserId}:${capturedJobId}`;
    cancelMutation.mutate({ targetWorkspaceId: capturedWorkspaceId, jobId: capturedJobId, targetUserId: currentUserId });
  };
  const clearFilters = () => { setSearch(""); setDebouncedSearch(""); changeFilters({ project_id: "", status: "all", engine_family: "all", sort: "newest", skip: 0 }); };
  const newResearchHref = `/w/${workspaceId}/research/new${filters.project_id && !projectIsInvalid ? `?projectId=${encodeURIComponent(filters.project_id)}` : ""}`;
  const hasFilters = Boolean(search || filters.project_id || filters.status !== "all" || filters.engine_family !== "all" || filters.sort !== "newest");
  const data = isForbidden ? undefined : listingQuery.data;
  const jobs = data?.items ?? [];
  const summary = data?.summary;
  const pageNumber = Math.floor(filters.skip / PAGE_SIZE) + 1;

  return <div className="space-y-6 pb-12">
    <Breadcrumbs items={[{ label: "Workspace", href: `/w/${workspaceId}` }, { label: "All Research" }]} />
    <header className="flex flex-col gap-4 border-b axiom-border-soft pb-5 sm:flex-row sm:items-end sm:justify-between">
      <div><h1 className="text-2xl font-semibold axiom-text-primary">All Research</h1><p className="mt-1 text-sm axiom-text-muted">Manage and explore your research inquiries.</p></div>
      {canManage && <Link href={newResearchHref} className="inline-flex h-9 items-center gap-2 rounded-md axiom-btn-neutral-primary px-3 text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"><Plus className="h-4 w-4" aria-hidden="true" />New Research</Link>}
    </header>

    {notice && <div role="status" aria-live="polite" className="rounded-md border axiom-border-soft axiom-bg-secondary px-3 py-2 text-sm axiom-text-muted">{notice}<button type="button" aria-label="Dismiss notification" className="ml-3 underline" onClick={() => setNotice(null)}>Dismiss</button></div>}

    <section aria-label="Research summary" className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      {[["Inquiries", summary?.inquiries], ["Completed", summary?.completed], ["Active", summary?.active], ["Failed / Cancelled", summary?.failed_or_cancelled]].map(([label, value]) => <div key={String(label)} className="rounded-lg border axiom-border-soft axiom-bg-elevated px-4 py-3">
        <p className="text-xs axiom-text-muted">{label}</p><p className="mt-1 text-xl font-semibold axiom-text-primary">{listingQuery.isLoading ? <span aria-label="Loading">—</span> : listingQuery.isError && !data ? <span aria-label="Unavailable">—</span> : typeof value === "number" ? value.toLocaleString() : "—"}</p>
      </div>)}
    </section>
    <p className="-mt-4 text-xs axiom-text-muted">Summary covers {filters.project_id ? "the selected project" : "this workspace"}; matching results below reflect all active filters.</p>

    <section aria-label="Research filters" className="rounded-xl border axiom-border-soft axiom-bg-elevated p-3 sm:p-4">
      <div className="flex flex-col gap-3 xl:flex-row xl:items-center">
        <label className="relative min-w-0 flex-1"><span className="sr-only">Search research topics and projects</span><Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 axiom-text-muted" aria-hidden="true"/><input value={search} onChange={(event) => { setSearch(event.target.value); changeFilters({ skip: 0 }); }} maxLength={200} placeholder="Search research topics or projects" className="h-10 w-full rounded-md border axiom-border-soft axiom-bg-primary pl-9 pr-9 text-sm axiom-text-primary placeholder:axiom-text-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"/>{search && <button type="button" aria-label="Clear search" onClick={() => setSearch("")} className="absolute right-2 top-1/2 -translate-y-1/2 rounded p-1 axiom-text-muted hover:axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"><X className="h-4 w-4" aria-hidden="true"/></button>}</label>
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 xl:flex">
          <label className="text-xs axiom-text-muted"><span className="sr-only">Project</span><select aria-label="Project filter" value={filters.project_id} onChange={(e) => changeFilters({ project_id: e.target.value })} className="h-10 w-full min-w-0 rounded-md border axiom-border-soft axiom-bg-primary px-2 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus xl:w-40"><option value="">All projects</option>{projectQuery.data?.map((project) => <option key={project.id} value={project.id}>{project.name}</option>)}</select></label>
          <select aria-label="Status filter" value={filters.status} onChange={(e) => changeFilters({ status: e.target.value as Status })} className="h-10 min-w-0 rounded-md border axiom-border-soft axiom-bg-primary px-2 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"><option value="all">All statuses</option>{STATUSES.map((status) => <option key={status} value={status}>{status.replaceAll("_", " ").replace(/\b\w/g, (letter) => letter.toUpperCase())}</option>)}</select>
          <select aria-label="Engine filter" value={filters.engine_family} onChange={(e) => changeFilters({ engine_family: e.target.value as Engine })} className="h-10 min-w-0 rounded-md border axiom-border-soft axiom-bg-primary px-2 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"><option value="all">All engines</option><option value="native">AXIOM Native</option><option value="storm">Legacy STORM</option><option value="costorm">Legacy Co-STORM</option></select>
          <select aria-label="Sort order" value={filters.sort} onChange={(e) => changeFilters({ sort: e.target.value as "newest" | "oldest" })} className="h-10 min-w-0 rounded-md border axiom-border-soft axiom-bg-primary px-2 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"><option value="newest">Newest first</option><option value="oldest">Oldest first</option></select>
        </div>
      </div>
      <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t axiom-border-soft pt-3">
        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex rounded-md border axiom-border-soft p-0.5" role="group" aria-label="Research listing view"><button type="button" aria-label="Table view" aria-pressed={filters.view === "table"} onClick={() => changeFilters({ view: "table" })} className={`rounded px-3 py-1.5 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus ${filters.view === "table" ? "axiom-bg-hover axiom-text-primary" : "axiom-text-muted"}`}><List className="h-4 w-4" aria-hidden="true"/></button><button type="button" aria-label="Cards view" aria-pressed={filters.view === "cards"} onClick={() => changeFilters({ view: "cards" })} className={`rounded px-3 py-1.5 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus ${filters.view === "cards" ? "axiom-bg-hover axiom-text-primary" : "axiom-text-muted"}`}><LayoutGrid className="h-4 w-4" aria-hidden="true"/></button></div>
          <Button type="button" variant="neutralSecondary" size="sm" onClick={() => { setNotice(null); void listingQuery.refetch(); }} disabled={!workspaceId || projectIsInvalid || isForbidden || listingQuery.isFetching} className="gap-2"><RefreshCw className={`h-4 w-4 ${listingQuery.isFetching ? "animate-spin" : ""}`} aria-hidden="true"/>Refresh</Button>
          {hasFilters && <Button type="button" variant="neutralSecondary" size="sm" onClick={clearFilters}>Clear filters</Button>}
        </div>
        <p className="text-xs axiom-text-muted" aria-live="polite">{listingQuery.isFetching && !listingQuery.isLoading ? "Updating research…" : data ? `${data.total.toLocaleString()} matching ${data.total === 1 ? "inquiry" : "inquiries"}` : "Results unavailable"}</p>
      </div>
    </section>

    {listingQuery.isError && <Alert variant="danger" title={data ? "Refresh failed" : "Research could not be loaded"}><div className="flex flex-wrap items-center justify-between gap-2"><span>{data ? `Showing the last loaded results. ${safeMessage(listingQuery.error)}` : safeMessage(listingQuery.error)}</span>{!isForbidden && <Button type="button" variant="outline" size="sm" onClick={() => void listingQuery.refetch()}>Try again</Button>}</div></Alert>}
    {projectQuery.isError && <Alert variant="danger" title="Project filters unavailable">Project names and project filtering could not be refreshed. Research records remain workspace scoped.</Alert>}
    {memberQuery.isError && <Alert variant="danger" title="Management permissions unavailable">Cancellation and new research actions are hidden until workspace permissions can be confirmed.</Alert>}
    {projectIsInvalid && <Alert variant="warning" title="Project filter unavailable">This project is no longer available in the active project list. Clear the project filter to continue browsing research.</Alert>}
    {listingQuery.isLoading && <div className="flex justify-center py-16"><Spinner size="lg"/><span className="sr-only">Loading research</span></div>}
    {!listingQuery.isLoading && !listingQuery.isError && !projectIsInvalid && data && jobs.length === 0 && <div className="rounded-xl border axiom-border-soft axiom-bg-elevated px-6 py-14 text-center"><BookOpen className="mx-auto h-8 w-8 axiom-text-muted" aria-hidden="true"/><h2 className="mt-3 text-base font-semibold axiom-text-primary">{summary && summary.inquiries > 0 ? "No research matches these filters" : "No research inquiries yet"}</h2><p className="mx-auto mt-1 max-w-md text-sm axiom-text-muted">{summary && summary.inquiries > 0 ? "Adjust the search or filters to see other inquiries." : "Start a research inquiry to see it here."}</p>{summary && summary.inquiries > 0 ? <Button className="mt-4" type="button" variant="neutralSecondary" onClick={clearFilters}>Clear filters</Button> : canManage && <Link className="mt-4 inline-flex h-9 items-center rounded-md axiom-btn-neutral-primary px-3 text-sm font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus" href={newResearchHref}>New Research</Link>}</div>}

    {!listingQuery.isLoading && jobs.length > 0 && filters.view === "table" && <div className="overflow-hidden rounded-xl border axiom-border-soft axiom-bg-elevated"><div className="overflow-x-auto"><table className="w-full min-w-[760px] text-left text-sm"><thead className="border-b axiom-border-soft axiom-bg-secondary text-xs axiom-text-muted"><tr><th scope="col" className="px-4 py-3 font-medium">Research inquiry</th><th scope="col" className="px-4 py-3 font-medium">Status</th><th scope="col" className="px-4 py-3 font-medium">Submitted</th><th scope="col" className="px-4 py-3 text-right font-medium">Actions</th></tr></thead><tbody className="divide-y axiom-border-soft">{jobs.map((job) => <tr key={job.id} className="align-middle hover:axiom-bg-hover"><td className="max-w-[520px] px-4 py-3"><Link className="block truncate font-medium axiom-text-primary hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus" href={`/w/${workspaceId}/research/${job.id}`}>{job.topic_label}</Link><div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs axiom-text-muted"><span>{job.project_available ? job.project_name : "Project unavailable"}</span><span>{job.engine_family === "native" ? "AXIOM Native" : job.engine_family === "storm" ? "AXIOM Native (legacy STORM)" : job.engine_family === "costorm" ? "AXIOM Native (legacy Co-STORM)" : `Historical engine (${job.engine_type})`}</span>{job.completed_at && <span>Completed {new Date(job.completed_at).toLocaleString()}</span>}{job.execution_time_seconds !== null && <span>{job.execution_time_seconds}s</span>}</div></td><td className="px-4 py-3"><ResearchStatusBadge status={job.status} themeScope/></td><td className="whitespace-nowrap px-4 py-3 text-xs axiom-text-muted">{new Date(job.created_at).toLocaleString()}</td><td className="px-4 py-3 text-right"><ResearchListingActions workspaceId={workspaceId} job={job} canManage={canManage} onCancel={askToCancel}/></td></tr>)}</tbody></table></div></div>}
    {!listingQuery.isLoading && jobs.length > 0 && filters.view === "cards" && <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">{jobs.map((job) => <ResearchJobCard key={job.id} job={job} workspaceId={workspaceId} canManage={canManage} onCancel={askToCancel}/>)}</div>}

    {data && data.total > 0 && <nav aria-label="Research pagination" className="flex flex-wrap items-center justify-between gap-3"><p className="text-sm axiom-text-muted">Page {pageNumber} · {data.total.toLocaleString()} matching inquiries</p><div className="flex items-center gap-2"><Button type="button" variant="neutralSecondary" size="sm" disabled={filters.skip === 0 || listingQuery.isFetching} onClick={() => changeFilters({ skip: Math.max(0, filters.skip - PAGE_SIZE) })}><ArrowLeft className="mr-1 h-4 w-4" aria-hidden="true"/>Previous</Button><Button type="button" variant="neutralSecondary" size="sm" disabled={!data.has_more || listingQuery.isFetching} onClick={() => changeFilters({ skip: filters.skip + PAGE_SIZE })}>Next<ArrowRight className="ml-1 h-4 w-4" aria-hidden="true"/></Button></div></nav>}

    {cancelTargetId && listingQuery.data?.items.some((item) => item.id === cancelTargetId) && <ResearchCancellationDialog key={`${workspaceId}:${cancelTargetId}`} job={listingQuery.data.items.find((item) => item.id === cancelTargetId)!} pending={cancelMutation.isPending} refreshing={cancelRefreshing} canConfirm={!listingQuery.isFetching && !listingQuery.isError && canManage} error={cancelError} onClose={closeCancel} onConfirm={confirmCancel}/>}
  </div>;
}
