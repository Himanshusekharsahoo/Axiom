"use client";

import React, { useMemo, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CalendarDays, CheckCircle2, FileText, FlaskConical, FolderKanban, Pencil, Search, ArrowUpDown } from "lucide-react";
import { projectsApi } from "@/lib/api/projects";
import { researchApi } from "@/lib/api/research";
import { documentsApi, documentKeys } from "@/lib/api/documents";
import { workspaceKeys } from "@/lib/query-client";
import { ResearchStatusBadge } from "@/components/research/ResearchStatusBadge";
import { ProjectDocumentManager } from "@/components/documents/ProjectDocumentManager";
import { ProjectActionMenu, ProjectFormDialog, DeleteProjectDialog } from "@/components/projects/ProjectManagement";
import { Button } from "@/components/ui/Button";
import { Alert } from "@/components/ui/Alert";
import { Spinner } from "@/components/ui/Spinner";
import type { Project, ProjectUpdate } from "@/types/project";
import type { ResearchJobResponse, ResearchJobStatus } from "@/types/research";
import { isActiveResearchJobStatus, isTerminalEditableResearchJobStatus } from "@/types/research";
import { formatTopicLabel } from "@/lib/research/topic-label";
import { ApiError } from "@/types/api";
import { workspacesApi } from "@/lib/api/workspaces";
import { useAuthStore } from "@/lib/auth-store";
import { summarizeResearchJobs } from "@/lib/projects/project-utils";
import { Breadcrumbs } from "@/components/navigation/Breadcrumbs";

type ProjectTab = "research" | "documents";
const PAGE_SIZE = 100;
const MAX_METRIC_PAGES = 50;
const statuses: ResearchJobStatus[] = ["queued", "dispatching", "running", "cancel_requested", "completed", "failed", "cancelled"];

function MetricCard({ label, value, helper, icon: Icon }: { label: string; value: string | number; helper: string; icon: React.ComponentType<{ className?: string }> }) {
  return <article className="min-w-0 rounded-xl border axiom-border axiom-bg-elevated p-4 sm:p-5">
    <div className="flex items-center justify-between gap-2 text-sm axiom-text-muted"><span>{label}</span><Icon aria-hidden="true" className="h-4 w-4 shrink-0" /></div>
    <p className="mt-3 text-2xl font-semibold axiom-text-primary" aria-live="polite">{value}</p>
    <p className="mt-1 text-xs axiom-text-muted">{helper}</p>
  </article>;
}

export default function IndividualProjectDashboardPage() {
  const params = useParams();
  const router = useRouter();
  const queryClient = useQueryClient();
  const currentUserId = useAuthStore((state) => state.user?.id);
  const workspaceId = params.workspaceId as string;
  const projectId = params.projectId as string;
  const [activeTab, setActiveTab] = useState<ProjectTab>("research");
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState<"all" | ResearchJobStatus>("all");
  const [sortOrder, setSortOrder] = useState<"newest" | "oldest">("newest");
  const [editOpen, setEditOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);

  const projectQuery = useQuery({
    queryKey: workspaceKeys.projectDetail(workspaceId, projectId),
    queryFn: () => projectsApi.getProject(workspaceId, projectId),
    enabled: Boolean(workspaceId && projectId),
  });
  const membersQuery = useQuery({
    queryKey: workspaceKeys.members(workspaceId),
    queryFn: () => workspacesApi.listMembers(workspaceId),
    enabled: Boolean(workspaceId && currentUserId),
  });
  const currentRole = membersQuery.data?.find((member) => member.user_id === currentUserId)?.role;
  const canManage = !membersQuery.isLoading && !membersQuery.isFetching && !membersQuery.isError && (currentRole === "workspace_admin" || currentRole === "researcher");
  const researchQuery = useInfiniteQuery({
    queryKey: [...workspaceKeys.research(workspaceId), { project_id: projectId, limit: PAGE_SIZE }],
    queryFn: ({ pageParam }) => researchApi.listJobs(workspaceId, { project_id: projectId, skip: pageParam, limit: PAGE_SIZE }),
    enabled: Boolean(workspaceId && projectId),
    initialPageParam: 0,
    getNextPageParam: (lastPage, pages) => lastPage.length === PAGE_SIZE ? pages.reduce((n, page) => n + page.length, 0) : undefined,
    refetchInterval: (query) => query.state.data?.pages.some((page) => page.some((job) => isActiveResearchJobStatus(job.status))) ? 8000 : false,
    refetchIntervalInBackground: false,
  });
  const documentTotalQuery = useQuery({
    queryKey: [...documentKeys.project(workspaceId, projectId), "association-total"],
    queryFn: () => documentsApi.listProjectDocuments(workspaceId, projectId, { skip: 0, limit: 1 }),
    enabled: Boolean(workspaceId && projectId),
  });

  const jobs = useMemo(() => {
    const unique = new Map<string, ResearchJobResponse>();
    researchQuery.data?.pages.flat().forEach((job) => unique.set(job.id, job));
    return [...unique.values()].sort((a, b) => sortOrder === "newest"
      ? Date.parse(b.created_at) - Date.parse(a.created_at)
      : Date.parse(a.created_at) - Date.parse(b.created_at));
  }, [researchQuery.data, sortOrder]);
  const metricsComplete = researchQuery.data !== undefined && !researchQuery.hasNextPage && !researchQuery.isError;
  const researchMetrics = useMemo(() => summarizeResearchJobs(jobs), [jobs]);
  const filteredJobs = useMemo(() => jobs.filter((job) =>
    (statusFilter === "all" || job.status === statusFilter) &&
    (!search.trim() || formatTopicLabel(job.topic).toLocaleLowerCase().includes(search.trim().toLocaleLowerCase()))
  ), [jobs, search, statusFilter]);

  const updateMutation = useMutation({
    mutationFn: (input: { workspaceId: string; projectId: string; data: ProjectUpdate }) => projectsApi.updateProject(input.workspaceId, input.projectId, input.data),
    onSuccess: async (updated, input) => {
      queryClient.setQueryData(workspaceKeys.projectDetail(input.workspaceId, updated.id), updated);
      await queryClient.invalidateQueries({ queryKey: workspaceKeys.projects(input.workspaceId) });
    },
  });
  const deleteMutation = useMutation({
    mutationFn: (input: { workspaceId: string; projectId: string }) => projectsApi.deleteProject(input.workspaceId, input.projectId),
    onSuccess: async (_result, input) => {
      queryClient.removeQueries({ queryKey: workspaceKeys.projectDetail(input.workspaceId, input.projectId) });
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: workspaceKeys.projects(input.workspaceId) }),
        queryClient.invalidateQueries({ queryKey: documentKeys.project(input.workspaceId, input.projectId) }),
        queryClient.invalidateQueries({ queryKey: documentKeys.all(input.workspaceId) }),
      ]);
      queryClient.removeQueries({ queryKey: [...workspaceKeys.research(input.workspaceId), { project_id: input.projectId, limit: PAGE_SIZE }] });
      router.push(`/w/${input.workspaceId}/projects`);
    },
  });
  const safeError = (error: unknown, fallback: string) => error instanceof ApiError && error.status === 403
    ? "Your workspace role does not allow this project action."
    : error instanceof ApiError && error.status === 409
      ? "This project still has active research or documents being processed. Try again when those operations finish."
      : fallback;

  const loadFullResearch = async () => {
    let pagesFetched = researchQuery.data?.pages.length ?? 0;
    let lastPageLength = researchQuery.data?.pages.at(-1)?.length ?? 0;
    while (lastPageLength === PAGE_SIZE && pagesFetched < MAX_METRIC_PAGES) {
      const result = await researchQuery.fetchNextPage();
      const pages = result.data?.pages ?? [];
      pagesFetched = pages.length;
      lastPageLength = pages.at(-1)?.length ?? 0;
      if (result.isFetchNextPageError) break;
    }
  };
  const historyCapReached = (researchQuery.data?.pages.length ?? 0) >= MAX_METRIC_PAGES && researchQuery.hasNextPage;

  const projectAccessWasRejected = projectQuery.error instanceof ApiError && [401, 403, 404].includes(projectQuery.error.status);
  if (projectQuery.isLoading) return <div className="flex min-h-[50vh] items-center justify-center"><Spinner size="lg" /></div>;
  if (!projectQuery.data || (projectQuery.isError && projectAccessWasRejected)) return <div className="max-w-2xl py-10"><Alert variant="danger" title="Project unavailable"><p>{projectQuery.error instanceof ApiError && [401, 403].includes(projectQuery.error.status) ? "You do not have access to this project." : projectQuery.error instanceof ApiError && projectQuery.error.status === 404 ? "This project is no longer available in this workspace." : "The project could not be loaded."}</p><Button className="mt-3" type="button" variant="outline" size="sm" onClick={() => projectQuery.refetch()}>Retry</Button></Alert><Link className="mt-4 inline-block text-sm underline" href={`/w/${workspaceId}/projects`}>Back to Research Projects</Link></div>;
  const project = projectQuery.data;

  const handleTabKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    setActiveTab((current) => current === "research" ? "documents" : "research");
    const next = event.key === "ArrowRight" ? "documents" : "research";
    requestAnimationFrame(() => document.getElementById(`project-tab-${next}`)?.focus());
  };
  const reportAvailable = (job: ResearchJobResponse) => job.status === "completed" && Boolean(job.polished_article || job.draft_article);

  return <div className="space-y-6">
    {projectQuery.isError && <Alert variant="warning" title="Showing the last loaded project"><div className="flex items-center justify-between gap-3"><span>Latest project details could not be refreshed.</span><Button type="button" variant="outline" size="sm" onClick={() => projectQuery.refetch()}>Retry</Button></div></Alert>}
    {membersQuery.isError && <Alert variant="warning" title="Project management actions unavailable"><div className="flex items-center justify-between gap-3"><span>Workspace role information could not be loaded, so edit and delete controls are hidden.</span><Button type="button" variant="outline" size="sm" onClick={() => membersQuery.refetch()}>Retry</Button></div></Alert>}
    <Breadcrumbs items={[{ label: "Workspace", href: `/w/${workspaceId}` }, { label: "Research Projects", href: `/w/${workspaceId}/projects` }, { label: project.name }]} />
    <header className="rounded-xl border axiom-border axiom-bg-elevated p-4 sm:p-5">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="flex min-w-0 items-start gap-3"><span className="mt-0.5 rounded-lg border axiom-border-soft axiom-bg-secondary p-2 axiom-text-muted"><FolderKanban aria-hidden="true" className="h-5 w-5" /></span><div className="min-w-0"><h1 className="break-words text-xl font-semibold axiom-text-primary sm:text-2xl">{project.name}</h1><p className="mt-1 max-w-3xl whitespace-pre-wrap break-words text-sm axiom-text-muted">{project.description || "No project description provided."}</p><div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs axiom-text-muted"><span><CalendarDays className="mr-1 inline h-3.5 w-3.5" />Created {new Date(project.created_at).toLocaleDateString()}</span><span>Updated {new Date(project.updated_at).toLocaleDateString()}</span></div></div></div>
        <div className="flex shrink-0 items-center gap-2"><Link href={`/w/${workspaceId}/research/new?projectId=${encodeURIComponent(project.id)}`} className="inline-flex h-10 items-center justify-center rounded-md axiom-btn-neutral-primary px-4 text-sm font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus">New Research</Link><ProjectActionMenu workspaceId={workspaceId} project={project} canEdit={currentRole === "workspace_admin" || currentRole === "researcher"} canDelete={currentRole === "workspace_admin"} onEdit={() => { updateMutation.reset(); setEditOpen(true); }} onDelete={() => { deleteMutation.reset(); setDeleteOpen(true); }} /></div>
      </div>
    </header>
    <ProjectFormDialog mode="edit" project={editOpen ? project : null} pending={updateMutation.isPending} error={updateMutation.error ? safeError(updateMutation.error, "Could not update this project.") : null} onClose={() => setEditOpen(false)} onSubmit={async (data) => { await updateMutation.mutateAsync({ workspaceId, projectId: project.id, data: data as ProjectUpdate }); setEditOpen(false); }} />
    <DeleteProjectDialog project={deleteOpen ? project : null} pending={deleteMutation.isPending} error={deleteMutation.error ? safeError(deleteMutation.error, "Could not delete this project.") : null} onClose={() => setDeleteOpen(false)} onConfirm={async () => { await deleteMutation.mutateAsync({ workspaceId, projectId: project.id }); setDeleteOpen(false); }} />

    <section aria-label="Project metrics" className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
      <MetricCard label="Inquiries" value={researchQuery.isLoading ? "…" : metricsComplete ? researchMetrics.inquiries : "—"} helper={researchQuery.isError ? "Unavailable: research history could not be loaded" : researchQuery.isLoading ? "Loading project research history" : metricsComplete ? "All project research inquiries" : "Load full history to calculate"} icon={FlaskConical} />
      <MetricCard label="Completed" value={researchQuery.isLoading ? "…" : metricsComplete ? researchMetrics.completed : "—"} helper={researchQuery.isError ? "Unavailable: research history could not be loaded" : researchQuery.isLoading ? "Loading project research history" : metricsComplete ? "Completed research jobs" : "Load full history to calculate"} icon={CheckCircle2} />
      <MetricCard label="Active" value={researchQuery.isLoading ? "…" : metricsComplete ? researchMetrics.active : "—"} helper={researchQuery.isError ? "Unavailable: research history could not be loaded" : researchQuery.isLoading ? "Loading project research history" : metricsComplete ? "Includes cancel requested jobs" : "Load full history to calculate"} icon={ArrowUpDown} />
      <MetricCard label="Documents" value={documentTotalQuery.isError ? "—" : documentTotalQuery.data?.total ?? "…"} helper={documentTotalQuery.isError ? "Unavailable: project document count failed" : documentTotalQuery.isLoading ? "Loading project associations" : "Documents associated with this project"} icon={FileText} />
    </section>
    {(researchQuery.isError || documentTotalQuery.isError) && <div className="flex flex-wrap gap-2" role="status">{researchQuery.isError && <Button type="button" variant="neutralSecondary" size="sm" onClick={() => researchQuery.refetch()} disabled={researchQuery.isFetching}>Retry research metrics</Button>}{documentTotalQuery.isError && <Button type="button" variant="neutralSecondary" size="sm" onClick={() => documentTotalQuery.refetch()} disabled={documentTotalQuery.isFetching}>Retry document metric</Button>}</div>}
    {researchQuery.hasNextPage && !researchQuery.isError && <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border axiom-border-soft axiom-bg-secondary p-3"><p className="text-sm axiom-text-muted">Research totals remain unavailable until all project history is loaded.</p><Button type="button" variant="neutralSecondary" size="sm" isLoading={researchQuery.isFetchingNextPage} disabled={researchQuery.isFetchingNextPage || historyCapReached} onClick={() => void loadFullResearch()}>{historyCapReached ? "History exceeds metric retrieval limit" : "Load full history for metrics"}</Button></div>}

    <div role="tablist" aria-label="Project sections" onKeyDown={handleTabKeyDown} className="flex gap-1 border-b axiom-border-soft">
      {(["research", "documents"] as const).map((tab) => <button key={tab} id={`project-tab-${tab}`} role="tab" type="button" aria-selected={activeTab === tab} aria-controls={`project-panel-${tab}`} tabIndex={activeTab === tab ? 0 : -1} onClick={() => setActiveTab(tab)} className={`border-b-2 px-4 py-3 text-sm font-medium capitalize focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus ${activeTab === tab ? "border-current axiom-text-primary" : "border-transparent axiom-text-muted hover:axiom-text-primary"}`}>{tab}</button>)}
    </div>
    <section id="project-panel-research" role="tabpanel" aria-labelledby="project-tab-research" hidden={activeTab !== "research"} className="space-y-4">
      <div><h2 className="text-lg font-semibold axiom-text-primary">Research Inquiries</h2><p className="mt-1 text-sm axiom-text-muted">Research created in this project. Search and filters apply to loaded inquiries.</p></div>
      <div className="grid gap-3 sm:grid-cols-[minmax(0,1fr)_auto_auto]"><label className="sr-only" htmlFor="project-research-search">Search loaded research topics</label><div className="relative"><Search aria-hidden="true" className="absolute left-3 top-3 h-4 w-4 axiom-text-muted"/><input id="project-research-search" value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search loaded topics" className="h-10 w-full rounded-md border axiom-border axiom-bg-elevated pl-9 pr-3 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus" /></div>
        <label className="sr-only" htmlFor="project-research-status">Filter by status</label><select id="project-research-status" value={statusFilter} onChange={(event) => setStatusFilter(event.target.value as "all" | ResearchJobStatus)} className="h-10 rounded-md border axiom-border axiom-bg-elevated px-3 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"><option value="all">All statuses</option>{statuses.map((status) => <option key={status} value={status}>{status.replaceAll("_", " ")}</option>)}</select>
        <label className="sr-only" htmlFor="project-research-sort">Sort research</label><select id="project-research-sort" value={sortOrder} onChange={(event) => setSortOrder(event.target.value as "newest" | "oldest")} className="h-10 rounded-md border axiom-border axiom-bg-elevated px-3 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"><option value="newest">Newest first</option><option value="oldest">Oldest first</option></select></div>
      {researchQuery.data?.pages.length && researchQuery.hasNextPage ? <p className="text-xs axiom-text-muted" role="status">Search, status filtering, and sorting cover loaded inquiries only. Load older inquiries to expand the search.</p> : null}
      {researchQuery.isError && <Alert variant="danger" title="Research history could not be loaded"><div className="flex items-center justify-between gap-3"><span>Retry the project-scoped research request.</span><Button type="button" variant="outline" size="sm" onClick={() => researchQuery.refetch()}>Retry</Button></div></Alert>}
      {researchQuery.isLoading ? <div className="flex justify-center p-8"><Spinner /></div> : researchQuery.isError && jobs.length === 0 ? null : filteredJobs.length === 0 ? <div className="rounded-xl border axiom-border axiom-bg-elevated p-8 text-center"><p className="text-sm axiom-text-muted">{jobs.length === 0 ? "No research inquiries have been created in this project." : "No loaded inquiries match these filters."}</p></div> : <ul className="divide-y axiom-divide rounded-xl border axiom-border axiom-bg-elevated">{filteredJobs.map((job) => { const detail = `/w/${workspaceId}/research/${job.id}`; return <li key={job.id} className="flex min-w-0 flex-col gap-3 p-4 sm:flex-row sm:items-center sm:justify-between"><div className="min-w-0"><div className="flex flex-wrap items-center gap-2"><ResearchStatusBadge themeScope status={job.status} /><span className="text-[11px] uppercase axiom-text-muted">{job.engine_type}</span></div><Link href={detail} className="mt-2 block break-words text-sm font-medium axiom-text-primary hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus">{formatTopicLabel(job.topic)}</Link><p className="mt-1 text-xs axiom-text-muted">Submitted {new Date(job.created_at).toLocaleString()}</p></div><div className="flex shrink-0 flex-wrap gap-2"><Link href={detail} className="inline-flex h-8 items-center justify-center rounded-md border axiom-border px-3 text-xs axiom-text-primary hover:axiom-bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus">View details</Link>{canManage && isTerminalEditableResearchJobStatus(job.status) && <Link href={`/w/${workspaceId}/research/new?prefillJobId=${encodeURIComponent(job.id)}`} className="inline-flex h-8 items-center justify-center gap-1.5 rounded-md border axiom-border px-3 text-xs axiom-text-primary hover:axiom-bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"><Pencil className="h-3.5 w-3.5" aria-hidden="true" />Edit research</Link>}{reportAvailable(job) && <Link href={`${detail}/report`} className="inline-flex h-8 items-center justify-center rounded-md axiom-btn-neutral-primary px-3 text-xs font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus">View report</Link>}</div></li>; })}</ul>}
      {researchQuery.hasNextPage && <Button type="button" variant="neutralSecondary" disabled={researchQuery.isFetchingNextPage} isLoading={researchQuery.isFetchingNextPage} onClick={() => void researchQuery.fetchNextPage()}>Load more research</Button>}
      {historyCapReached && <p className="text-sm axiom-text-warning" role="status">Metrics are unavailable because the project history exceeds the safe 5,000-record retrieval bound. The paginated list remains available.</p>}
    </section>
    <section id="project-panel-documents" role="tabpanel" aria-labelledby="project-tab-documents" hidden={activeTab !== "documents"} className="space-y-4">
      <ProjectDocumentManager workspaceId={workspaceId} projectId={project.id} projectName={project.name} />
    </section>
  </div>;
}
