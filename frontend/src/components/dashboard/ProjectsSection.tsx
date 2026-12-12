"use client";

import React, { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  FolderKanban,
  LayoutGrid,
  Table as TableIcon,
  Plus,
  Search,
  ChevronDown,
  ArrowRight,
  Clock,
  FlaskConical,
  CheckCircle2,
} from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Input";
import { Alert } from "@/components/ui/Alert";
import { Card, CardHeader, CardTitle, CardContent } from "@/components/ui/Card";
import type { Project } from "@/types/project";
import type { ProjectCreate, ProjectUpdate } from "@/types/project";
import type { ResearchJobResponse } from "@/types/research";
import { ProjectActionMenu, ProjectFormDialog, DeleteProjectDialog } from "@/components/projects/ProjectManagement";
import { filterAndSortProjects, type ProjectSortOrder } from "@/lib/projects/project-utils";

interface ProjectsSectionProps {
  workspaceId: string;
  projects?: Project[];
  jobs?: ResearchJobResponse[];
  isLoading?: boolean;
  isError?: boolean;
  jobsUnavailable?: boolean;
  onRetry?: () => void;
  onCreateProject?: (data: ProjectCreate) => Promise<void>;
  isCreating?: boolean;
  managementEnabled?: boolean;
  onUpdateProject?: (project: Project, data: ProjectUpdate) => Promise<void>;
  onDeleteProject?: (project: Project) => Promise<void>;
  isUpdating?: boolean;
  isDeleting?: boolean;
  updateError?: string | null;
  deleteError?: string | null;
  canDeleteProjects?: boolean;
  canEditProjects?: boolean;
  canCreateProjects?: boolean;
}

export function ProjectsSection({
  workspaceId,
  projects = [],
  jobs = [],
  isLoading = false,
  isError = false,
  jobsUnavailable = false,
  onRetry,
  onCreateProject,
  isCreating = false,
  managementEnabled = false,
  onUpdateProject,
  onDeleteProject,
  isUpdating = false,
  isDeleting = false,
  updateError,
  deleteError,
  canDeleteProjects = false,
  canEditProjects = false,
  canCreateProjects = false,
}: ProjectsSectionProps) {
  const router = useRouter();
  const [viewMode, setViewMode] = useState<"cards" | "table">("cards");
  const [showCreateModal, setShowCreateModal] = useState(false);
  const [newProjectName, setNewProjectName] = useState("");
  const [newProjectDesc, setNewProjectDesc] = useState("");
  const [formError, setFormError] = useState<string | null>(null);
  const [sortBy, setSortBy] = useState<ProjectSortOrder>("created-desc");
  const [managementSearch, setManagementSearch] = useState("");
  const [editProject, setEditProject] = useState<Project | null>(null);
  const [deleteProject, setDeleteProject] = useState<Project | null>(null);

  const sortedProjects = React.useMemo(() => filterAndSortProjects(projects, managementSearch, sortBy), [projects, sortBy, managementSearch]);

  // Derive per-project metrics from available research jobs
  const projectStats = React.useMemo(() => {
    const stats = new Map<
      string,
      { totalJobs: number; completedJobs: number; lastActivity: string | null }
    >();

    projects.forEach((p) => {
      const pJobs = jobs.filter((j) => j.project_id === p.id);
      const totalJobs = pJobs.length;
      const completedJobs = pJobs.filter((j) => j.status === "completed").length;

      // Find most recent timestamp
      let lastActivity: string | null = p.updated_at || p.created_at;
      if (pJobs.length > 0) {
        const sortedJobs = [...pJobs].sort(
          (a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime()
        );
        lastActivity = sortedJobs[0].created_at;
      }

      stats.set(p.id, { totalJobs, completedJobs, lastActivity });
    });

    return stats;
  }, [projects, jobs]);

  const handleCreateSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setFormError(null);
    if (!newProjectName.trim()) {
      setFormError("Project name is required");
      return;
    }

    try {
      if (onCreateProject) {
        await onCreateProject({
          name: newProjectName.trim(),
          description: newProjectDesc.trim() || undefined,
        });
        setShowCreateModal(false);
        setNewProjectName("");
        setNewProjectDesc("");
      }
    } catch (err) {
      setFormError(err instanceof Error ? err.message : "Failed to create project");
    }
  };

  if (managementEnabled) {
    return (
      <section id="projects" className="space-y-5">
        <div className="flex flex-col gap-4 xl:flex-row xl:items-center xl:justify-between">
          <div className="min-w-0">
            <h2 className="text-lg font-semibold axiom-text-primary">
              {managementSearch.trim()
                ? `Showing ${sortedProjects.length} of ${projects.length} projects`
                : `${projects.length} ${projects.length === 1 ? "project" : "projects"}`}
            </h2>
            <p className="mt-1 text-sm axiom-text-muted">Search and organize your research projects.</p>
          </div>
          <div className="flex w-full flex-wrap items-center gap-2.5 lg:flex-nowrap xl:w-auto xl:flex-1 xl:justify-end">
            <div className="relative w-full lg:w-auto lg:min-w-[220px] lg:max-w-xs lg:flex-1">
              <label htmlFor="research-project-search" className="sr-only">
                Search projects
              </label>
              <Search
                className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 axiom-text-muted"
                aria-hidden="true"
              />
              <input
                id="research-project-search"
                type="text"
                placeholder="Search projects..."
                value={managementSearch}
                onChange={(event) => setManagementSearch(event.target.value)}
                className="h-10 w-full rounded-md border axiom-border axiom-bg-elevated pl-9 pr-3 text-sm axiom-text-primary placeholder:axiom-text-muted-soft focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"
              />
            </div>
            <div className="relative min-w-[160px] flex-1 shrink-0 sm:flex-none">
              <select
                aria-label="Sort projects"
                value={sortBy}
                onChange={(event) => setSortBy(event.target.value as ProjectSortOrder)}
                className="h-10 w-full appearance-none rounded-md border axiom-border axiom-bg-elevated pl-3 pr-9 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"
              >
                <option value="created-desc">Newest created</option>
                <option value="created-asc">Oldest created</option>
                <option value="updated-desc">Recently updated</option>
                <option value="name-asc">Name A–Z</option>
                <option value="name-desc">Name Z–A</option>
              </select>
              <ChevronDown
                className="pointer-events-none absolute right-2.5 top-1/2 h-4 w-4 -translate-y-1/2 axiom-text-muted"
                aria-hidden="true"
              />
            </div>
            <div
              className="inline-flex h-10 shrink-0 items-center gap-0.5 rounded-md border axiom-border axiom-bg-elevated p-1"
              aria-label="Project presentation"
            >
              <button
                type="button"
                onClick={() => setViewMode("cards")}
                aria-pressed={viewMode === "cards"}
                aria-label="Grid view"
                className={`inline-flex h-8 w-8 items-center justify-center rounded-sm transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus ${
                  viewMode === "cards"
                    ? "axiom-bg-secondary axiom-text-primary"
                    : "axiom-text-muted hover:axiom-text-primary"
                }`}
              >
                <LayoutGrid className="h-4 w-4 shrink-0" aria-hidden="true" />
              </button>
              <button
                type="button"
                onClick={() => setViewMode("table")}
                aria-pressed={viewMode === "table"}
                aria-label="Table view"
                className={`inline-flex h-8 w-8 items-center justify-center rounded-sm transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus ${
                  viewMode === "table"
                    ? "axiom-bg-secondary axiom-text-primary"
                    : "axiom-text-muted hover:axiom-text-primary"
                }`}
              >
                <TableIcon className="h-4 w-4 shrink-0" aria-hidden="true" />
              </button>
            </div>
            {canCreateProjects && (
              <Button
                type="button"
                variant="neutralPrimary"
                size="md"
                className="shrink-0 whitespace-nowrap"
                onClick={() => {
                  setFormError(null);
                  setNewProjectName("");
                  setNewProjectDesc("");
                  setShowCreateModal(true);
                }}
              >
                <Plus className="mr-2 h-4 w-4 shrink-0" aria-hidden="true" />
                <span>New Project</span>
              </Button>
            )}
          </div>
        </div>
        {showCreateModal && <ProjectFormDialog mode="create" pending={isCreating} error={formError} onClose={() => !isCreating && setShowCreateModal(false)} onSubmit={async (data) => {
          if (typeof data.name !== "string") return;
          try { await onCreateProject?.({ name: data.name, description: data.description }); setShowCreateModal(false); setNewProjectName(""); setNewProjectDesc(""); }
          catch (cause) { setFormError("Could not create the project. Check your connection and permissions, then retry."); throw cause; }
        }} />}
        <ProjectFormDialog mode="edit" project={editProject} pending={isUpdating} error={updateError} onClose={() => setEditProject(null)} onSubmit={async (data) => { await onUpdateProject?.(editProject!, data as ProjectUpdate); setEditProject(null); }} />
        <DeleteProjectDialog project={deleteProject} pending={isDeleting} error={deleteError} onClose={() => setDeleteProject(null)} onConfirm={async () => { await onDeleteProject?.(deleteProject!); setDeleteProject(null); }} />
        {isError && <Alert variant="danger" title="Projects could not be refreshed"><div className="flex items-center justify-between gap-3"><span>Project data is unavailable. Retry to load this workspace’s active projects.</span>{onRetry && <Button type="button" variant="outline" size="sm" onClick={onRetry}>Retry</Button>}</div></Alert>}
        {isLoading ? <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">{[1,2,3].map((item) => <div key={item} className="h-40 animate-pulse rounded-xl border axiom-border axiom-bg-elevated" />)}</div> : isError && projects.length === 0 ? null : projects.length === 0 ? <div className="rounded-xl border axiom-border axiom-bg-elevated p-10 text-center"><FolderKanban className="mx-auto h-8 w-8 axiom-text-muted"/><h3 className="mt-3 font-semibold axiom-text-primary">No projects in this workspace yet</h3><p className="mt-1 text-sm axiom-text-muted">Create a project to organize related research.</p>{canCreateProjects && <Button type="button" variant="neutralPrimary" className="mt-4" onClick={() => { setFormError(null); setNewProjectName(""); setNewProjectDesc(""); setShowCreateModal(true); }}>Create project</Button>}</div> : sortedProjects.length === 0 ? null : viewMode === "cards" ? (
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">{sortedProjects.map((project) => {
            const url = `/w/${workspaceId}/projects/${project.id}`;
            return <article key={project.id} className="group relative min-w-0 rounded-xl border axiom-border axiom-bg-elevated transition-colors hover:axiom-border-interactive hover:axiom-bg-hover focus-within:ring-2 focus-within:ring-axiom-500">
              <Link href={url} aria-label={`Open project ${project.name}`} className="absolute inset-0 z-0 rounded-xl focus-visible:outline-none" />
              <div className="relative z-10 flex items-start justify-between gap-3 p-5 pointer-events-none"><div className="flex min-w-0 items-start gap-3"><span className="rounded-lg border axiom-border-soft axiom-bg-secondary p-2 axiom-text-muted"><FolderKanban className="h-4 w-4" /></span><div className="min-w-0"><h3 className="break-words text-base font-semibold axiom-text-primary" title={project.name}>{project.name}</h3><p className="mt-2 whitespace-pre-wrap break-words text-sm axiom-text-muted line-clamp-3" title={project.description ?? "No description provided."}>{project.description || "No description provided."}</p></div></div>
                <div className="pointer-events-auto shrink-0"><ProjectActionMenu workspaceId={workspaceId} project={project} canEdit={canEditProjects} canDelete={canDeleteProjects} onEdit={setEditProject} onDelete={setDeleteProject} /></div>
              </div>
              <div className="relative z-10 pointer-events-none border-t axiom-border-soft px-5 py-3 text-xs axiom-text-muted">Updated {new Date(project.updated_at).toLocaleDateString()}</div>
            </article>;
          })}</div>
        ) : (
          <div className="overflow-x-auto rounded-xl border axiom-border axiom-bg-elevated"><table className="w-full min-w-[720px] text-left text-sm"><thead className="border-b axiom-border-soft axiom-bg-secondary text-xs axiom-text-muted"><tr><th scope="col" className="px-4 py-3">Project</th><th scope="col" className="px-4 py-3">Description</th><th scope="col" className="px-4 py-3">Created</th><th scope="col" className="px-4 py-3">Updated</th><th scope="col" className="px-4 py-3 text-right">Actions</th></tr></thead><tbody className="divide-y axiom-divide">{sortedProjects.map((project) => { const url = `/w/${workspaceId}/projects/${project.id}`; return <tr key={project.id} aria-label={`Open project ${project.name}`} className="cursor-pointer hover:axiom-bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-axiom-500" onClick={() => router.push(url)} onKeyDown={(event) => { if (event.target === event.currentTarget && (event.key === "Enter" || event.key === " ")) { event.preventDefault(); router.push(url); } }} tabIndex={0}>
            <td className="max-w-[220px] px-4 py-3 font-medium axiom-text-primary"><Link href={url} onClick={(event) => event.stopPropagation()} className="flex items-center gap-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"><FolderKanban className="h-4 w-4 shrink-0" /><span className="truncate" title={project.name}>{project.name}</span></Link></td><td className="max-w-sm px-4 py-3 axiom-text-muted"><span className="block truncate" title={project.description ?? ""}>{project.description || "—"}</span></td><td className="px-4 py-3 axiom-text-muted whitespace-nowrap">{new Date(project.created_at).toLocaleDateString()}</td><td className="px-4 py-3 axiom-text-muted whitespace-nowrap">{new Date(project.updated_at).toLocaleDateString()}</td><td className="px-4 py-3 text-right" onClick={(event) => event.stopPropagation()}><ProjectActionMenu workspaceId={workspaceId} project={project} canEdit={canEditProjects} canDelete={canDeleteProjects} onEdit={setEditProject} onDelete={setDeleteProject} /></td>
          </tr>; })}</tbody></table></div>
        )}
        {!isLoading && projects.length > 0 && sortedProjects.length === 0 && <div className="rounded-xl border axiom-border axiom-bg-elevated p-8 text-center"><p className="text-sm axiom-text-muted">No projects match your search.</p><Button type="button" variant="ghost" className="mt-2" onClick={() => setManagementSearch("")}>Clear search</Button></div>}
      </section>
    );
  }

  return (
    <section id="projects" className="space-y-4">
      {/* Section Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div className="flex items-center space-x-2">
          <FolderKanban className="h-4 w-4 axiom-text-muted" />
          <h2 className="text-sm sm:text-base font-bold axiom-text-primary">
            Your Projects
          </h2>
          <span className="rounded-full axiom-bg-secondary border axiom-border-soft px-2 py-0.5 text-[10px] font-mono axiom-text-muted">
            {projects.length}
          </span>
        </div>

        <div className="flex items-center space-x-2">
          {/* View Toggle */}
          <div className="flex items-center rounded-lg border axiom-border axiom-bg-elevated p-0.5">
            <button
              type="button"
              onClick={() => setViewMode("cards")}
              title="Cards View"
              aria-label="Cards View"
              className={`rounded-md p-1.5 transition-colors ${
                viewMode === "cards"
                  ? "axiom-bg-secondary axiom-text-primary shadow-sm border axiom-border-soft"
                  : "axiom-text-muted hover:axiom-text-primary hover:axiom-bg-hover"
              }`}
            >
              <LayoutGrid className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={() => setViewMode("table")}
              title="Table View"
              aria-label="Table View"
              className={`rounded-md p-1.5 transition-colors ${
                viewMode === "table"
                  ? "axiom-bg-secondary axiom-text-primary shadow-sm border axiom-border-soft"
                  : "axiom-text-muted hover:axiom-text-primary hover:axiom-bg-hover"
              }`}
            >
              <TableIcon className="h-3.5 w-3.5" />
            </button>
          </div>

          {/* New Project Button */}
          <Button
            size="sm"
            onClick={() => setShowCreateModal((prev) => !prev)}
            className="text-xs axiom-bg-elevated hover:axiom-bg-secondary border axiom-border axiom-text-primary inline-flex items-center space-x-1.5 transition-colors"
          >
            <Plus className="h-3.5 w-3.5 axiom-text-accent" />
            <span>New Project</span>
          </Button>
        </div>
      </div>

      {isError && (
        <Alert variant="danger" title="Projects could not be refreshed" className="axiom-alert-error">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span>Project data is unavailable. Existing data remains visible when available.</span>
            {onRetry && <Button type="button" variant="outline" size="sm" onClick={onRetry}>Retry</Button>}
          </div>
        </Alert>
      )}

      {/* Inline Create Project Form */}
      {showCreateModal && (
        <Card className="border axiom-border axiom-bg-elevated rounded-xl shadow-lg">
          <CardHeader className="pb-3 border-b axiom-border-soft">
            <CardTitle className="text-sm font-semibold axiom-text-primary">
              Create New Project
            </CardTitle>
          </CardHeader>
          <CardContent className="pt-4">
            <form onSubmit={handleCreateSubmit} className="space-y-3">
              {formError && (
                <Alert variant="danger" title="Error" className="axiom-alert-error">
                  {formError}
                </Alert>
              )}
              <Input
                label="Project Name"
                placeholder="e.g. LLM Inference Optimization"
                value={newProjectName}
                onChange={(e) => setNewProjectName(e.target.value)}
                className="axiom-bg-secondary axiom-border axiom-text-primary placeholder:axiom-text-muted-50 focus:ring-1 focus:axiom-ring-focus focus:axiom-border-interactive"
                required
              />
              <Input
                label="Description (Optional)"
                placeholder="Scope, methodologies, or research inquiries"
                value={newProjectDesc}
                onChange={(e) => setNewProjectDesc(e.target.value)}
                className="axiom-bg-secondary axiom-border axiom-text-primary placeholder:axiom-text-muted-50 focus:ring-1 focus:axiom-ring-focus focus:axiom-border-interactive"
              />
              <div className="flex justify-end space-x-2 pt-2">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => setShowCreateModal(false)}
                  className="text-xs bg-transparent axiom-border axiom-text-muted hover:axiom-text-primary hover:axiom-bg-hover"
                >
                  Cancel
                </Button>
                <Button
                  type="submit"
                  size="sm"
                  isLoading={isCreating}
                  className="text-xs axiom-bg-button axiom-button-foreground hover:axiom-bg-button-hover active:axiom-bg-button-pressed disabled:axiom-bg-disabled disabled:axiom-text-disabled font-semibold border-0 transition-colors shadow-none"
                >
                  Create Project
                </Button>
              </div>
            </form>
          </CardContent>
        </Card>
      )}

      {/* Loading State */}
      {isLoading && (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
          {[1, 2, 3].map((i) => (
            <div
              key={i}
              className="h-36 rounded-xl border axiom-border axiom-bg-elevated p-4 animate-pulse space-y-3"
            >
              <div className="flex justify-between items-center">
                <div className="h-7 w-7 rounded-lg axiom-bg-secondary border axiom-border-soft" />
                <div className="h-4 w-12 rounded axiom-bg-secondary" />
              </div>
              <div className="h-4 w-3/4 rounded axiom-bg-secondary" />
              <div className="h-3 w-1/2 rounded axiom-bg-secondary" />
            </div>
          ))}
        </div>
      )}

      {/* Empty State */}
      {!isLoading && !isError && projects.length === 0 && (
        <div className="rounded-xl border axiom-border axiom-bg-elevated p-8 sm:p-10 text-center">
          <div className="mx-auto flex h-10 w-10 items-center justify-center rounded-lg axiom-bg-secondary border axiom-border-soft axiom-text-muted mb-3">
            <FolderKanban className="h-5 w-5" />
          </div>
          <h3 className="text-sm font-semibold axiom-text-primary">
            No projects found in this workspace
          </h3>
          <p className="mt-1 text-xs axiom-text-muted max-w-sm mx-auto">
            Projects organize research topics, generated reports, and external citations.
          </p>
          <Button
            size="sm"
            onClick={() => setShowCreateModal(true)}
            className="mt-4 text-xs axiom-bg-button axiom-button-foreground hover:axiom-bg-button-hover active:axiom-bg-button-pressed disabled:axiom-bg-disabled disabled:axiom-text-disabled font-semibold border-0 transition-colors shadow-none"
          >
            Create Your First Project
          </Button>
        </div>
      )}

      {/* Cards View */}
      {!isLoading && projects.length > 0 && viewMode === "cards" && (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
          {projects.map((project) => {
            const stats = projectStats.get(project.id) || {
              totalJobs: 0,
              completedJobs: 0,
              lastActivity: null,
            };
            const projectUrl = `/w/${workspaceId}/projects/${project.id}`;

            return (
              <div
                key={project.id}
                className="group flex flex-col justify-between rounded-xl border axiom-border axiom-bg-elevated p-4 sm:p-5 shadow-sm transition-all hover:axiom-border-interactive hover:axiom-bg-secondary-50"
              >
                <div>
                  <div className="flex items-center justify-between mb-3">
                    <div className="flex h-7 w-7 items-center justify-center rounded-lg axiom-bg-secondary border axiom-border-soft axiom-text-muted group-hover:axiom-text-primary group-hover:axiom-border-interactive transition-colors">
                      <FolderKanban className="h-3.5 w-3.5" />
                    </div>
                    <Link
                      href={projectUrl}
                      className="text-xs axiom-text-muted group-hover:axiom-text-primary transition-colors flex items-center space-x-1"
                    >
                      <span>Open</span>
                      <ArrowRight className="h-3 w-3" />
                    </Link>
                  </div>

                  <Link href={projectUrl}>
                    <h3 className="text-sm font-semibold axiom-text-primary group-hover:axiom-text-primary transition-colors line-clamp-1">
                      {project.name}
                    </h3>
                  </Link>

                  <p className="mt-1.5 text-xs axiom-text-muted line-clamp-2 leading-relaxed">
                    {project.description || "No description provided."}
                  </p>
                </div>

                <div className="mt-4 pt-3 border-t axiom-border-soft flex items-center justify-between text-[11px] axiom-text-muted">
                  <div className="flex items-center space-x-3">
                    <span className="flex items-center space-x-1" title="Total research inquiries">
                      <FlaskConical className="h-3 w-3 axiom-text-muted" />
                      <span className="font-mono axiom-text-primary">{jobsUnavailable ? "—" : stats.totalJobs}</span>
                    </span>
                    <span className="flex items-center space-x-1" title="Completed reports">
                      <CheckCircle2 className="h-3 w-3 axiom-text-muted" />
                      <span className="font-mono axiom-text-primary">{jobsUnavailable ? "—" : stats.completedJobs}</span>
                    </span>
                  </div>

                  {!jobsUnavailable && stats.lastActivity && (
                    <span className="flex items-center space-x-1 axiom-text-muted font-mono text-[10px]">
                      <Clock className="h-3 w-3" />
                      <span>{new Date(stats.lastActivity).toLocaleDateString()}</span>
                    </span>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Table View */}
      {!isLoading && projects.length > 0 && viewMode === "table" && (
        <div className="overflow-x-auto rounded-xl border axiom-border axiom-bg-elevated shadow-sm">
          <table className="w-full text-left text-xs axiom-text-muted">
            <thead className="border-b axiom-border-soft axiom-bg-table-head text-[10px] uppercase font-mono tracking-wider axiom-text-muted">
              <tr>
                <th scope="col" className="px-4 py-3">Project</th>
                <th scope="col" className="px-4 py-3">Description</th>
                <th scope="col" className="px-4 py-3 text-center">Inquiries</th>
                <th scope="col" className="px-4 py-3 text-center">Completed</th>
                <th scope="col" className="px-4 py-3">Last Activity</th>
                <th scope="col" className="px-4 py-3 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y axiom-divide">
              {projects.map((project) => {
                const stats = projectStats.get(project.id) || {
                  totalJobs: 0,
                  completedJobs: 0,
                  lastActivity: null,
                };
                const projectUrl = `/w/${workspaceId}/projects/${project.id}`;

                return (
                  <tr
                    key={project.id}
                    className="hover:axiom-bg-hover transition-colors"
                  >
                    <td className="px-4 py-3.5 font-medium axiom-text-primary whitespace-nowrap">
                      <Link
                        href={projectUrl}
                        className="hover:axiom-text-accent transition-colors flex items-center space-x-2"
                      >
                        <FolderKanban className="h-3.5 w-3.5 axiom-text-muted" />
                        <span>{project.name}</span>
                      </Link>
                    </td>
                    <td className="px-4 py-3.5 axiom-text-muted max-w-xs truncate">
                      {project.description || "—"}
                    </td>
                    <td className="px-4 py-3.5 text-center font-mono axiom-text-primary">
                      {jobsUnavailable ? "—" : stats.totalJobs}
                    </td>
                    <td className="px-4 py-3.5 text-center font-mono axiom-text-primary">
                      {jobsUnavailable ? "—" : stats.completedJobs}
                    </td>
                    <td className="px-4 py-3.5 axiom-text-muted font-mono whitespace-nowrap text-[11px]">
                      {jobsUnavailable ? "Unavailable" : stats.lastActivity
                        ? new Date(stats.lastActivity).toLocaleDateString()
                        : "—"}
                    </td>
                    <td className="px-4 py-3.5 text-right whitespace-nowrap">
                      <Link
                        href={projectUrl}
                        className="text-xs font-mono axiom-text-muted hover:axiom-text-primary transition-colors"
                      >
                        Open &rarr;
                      </Link>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
