"use client";

import React, { useEffect, useRef, useState } from "react";
import { useParams } from "next/navigation";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { projectsApi } from "@/lib/api/projects";
import { researchApi } from "@/lib/api/research";
import { workspaceKeys } from "@/lib/query-client";
import { DashboardHeader } from "@/components/dashboard/DashboardHeader";
import { WorkspaceKpiGrid } from "@/components/dashboard/WorkspaceKpiGrid";
import { ProjectsSection } from "@/components/dashboard/ProjectsSection";
import { RecentActivitySection } from "@/components/dashboard/RecentActivitySection";
import { ResearchAnalyticsSection } from "@/components/dashboard/ResearchAnalyticsSection";
import { QuickResearchPanel } from "@/components/dashboard/QuickResearchPanel";
import type { Project, ProjectCreate } from "@/types/project";
import type { ResearchJobResponse } from "@/types/research";

export default function WorkspaceDashboardPage() {
  const params = useParams();
  const workspaceId = params.workspaceId as string;
  const queryClient = useQueryClient();
  const summaryUpdatedAtRef = useRef(0);

  const [searchQuery, setSearchQuery] = useState("");

  // 1. Fetch Projects for this workspace
  const {
    data: projects = [],
    isLoading: isProjectsLoading,
    isError: isProjectsError,
    refetch: refetchProjects,
  } = useQuery({
    queryKey: workspaceKeys.projects(workspaceId),
    queryFn: () => projectsApi.listProjects(workspaceId),
    enabled: !!workspaceId,
  });

  const activeSummaryQuery = useQuery({
    queryKey: [...workspaceKeys.research(workspaceId), "active-summary"],
    queryFn: () => researchApi.listManagement(workspaceId, { sort: "newest", skip: 0, limit: 1 }),
    enabled: Boolean(workspaceId),
    refetchInterval: (query) => query.state.data?.summary.active ? 8000 : false,
    refetchIntervalInBackground: false,
    retry: false,
  });

  useEffect(() => {
    const updatedAt = activeSummaryQuery.dataUpdatedAt;
    if (!updatedAt || !summaryUpdatedAtRef.current) {
      summaryUpdatedAtRef.current = updatedAt;
      return;
    }
    if (summaryUpdatedAtRef.current !== updatedAt) {
      summaryUpdatedAtRef.current = updatedAt;
      void queryClient.invalidateQueries({ queryKey: [...workspaceKeys.research(workspaceId), { limit: 100 }], exact: true });
    }
  }, [activeSummaryQuery.dataUpdatedAt, queryClient, workspaceId]);

  // 2. Fetch Research Jobs for this workspace (limit 100 for dashboard overview & analytics)
  const {
    data: jobs = [],
    isLoading: isJobsLoading,
    isError: isJobsError,
    refetch: refetchJobs,
  } = useQuery({
    queryKey: [...workspaceKeys.research(workspaceId), { limit: 100 }],
    queryFn: () => researchApi.listJobs(workspaceId, { limit: 100 }),
    enabled: !!workspaceId,
  });

  // 3. Project Creation Mutation
  const createProjectMutation = useMutation({
    mutationFn: (data: ProjectCreate) =>
      projectsApi.createProject(workspaceId, data),
    onMutate: () => ({ targetWorkspaceId: workspaceId }),
    onSuccess: (_data, _variables, context) => {
      const targetWorkspaceId = context?.targetWorkspaceId ?? workspaceId;
      queryClient.invalidateQueries({ queryKey: workspaceKeys.projects(targetWorkspaceId) });
    },
  });

  // Filter projects by search query if user searches
  const filteredProjects = React.useMemo(() => {
    if (!searchQuery.trim()) return projects;
    const q = searchQuery.toLowerCase();
    return projects.filter(
      (p) =>
        p.name.toLowerCase().includes(q) ||
        (p.description && p.description.toLowerCase().includes(q))
    );
  }, [projects, searchQuery]);

  // Filter research jobs by search query
  const filteredJobs = React.useMemo(() => {
    if (!searchQuery.trim()) return jobs;
    const q = searchQuery.toLowerCase();
    return jobs.filter((j) => j.topic.toLowerCase().includes(q));
  }, [jobs, searchQuery]);

  return (
    <div className="space-y-8">
      {/* Dashboard Top Header */}
      <DashboardHeader
        workspaceId={workspaceId}
        searchQuery={searchQuery}
        onSearchChange={setSearchQuery}
      />

      {/* Workspace KPI Cards */}
      {(isProjectsError || isJobsError || activeSummaryQuery.isError) ? (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border axiom-border-warning axiom-bg-warning p-3 text-xs axiom-text-warning" role="status">
          <span>Some dashboard totals are unavailable until the workspace data refreshes.</span>
          <div className="flex gap-2">
            {isProjectsError && <button type="button" onClick={() => refetchProjects()} className="underline underline-offset-4">Retry projects</button>}
            {isJobsError && <button type="button" onClick={() => refetchJobs()} className="underline underline-offset-4">Retry research activity</button>}
            {activeSummaryQuery.isError && <button type="button" onClick={() => void activeSummaryQuery.refetch()} className="underline underline-offset-4">Retry active research total</button>}
          </div>
        </div>
      ) : (
        <WorkspaceKpiGrid
          projects={projects}
          jobs={jobs}
          activeResearchCount={activeSummaryQuery.data?.summary.active}
          isLoading={isProjectsLoading || isJobsLoading}
        />
      )}

      {/* Hybrid 2-Column Dashboard Layout */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-8 items-start">
        {/* Main Column: Projects, Activity, Analytics */}
        <div className="lg:col-span-8 xl:col-span-9 space-y-8 min-w-0">
          {/* Projects Section with Cards / Table Toggle */}
          <ProjectsSection
            workspaceId={workspaceId}
            projects={filteredProjects}
            jobs={jobs}
            isLoading={isProjectsLoading}
            isError={isProjectsError}
            jobsUnavailable={isJobsError || isJobsLoading}
            onRetry={() => refetchProjects()}
            onCreateProject={(data) => createProjectMutation.mutateAsync(data).then(() => {})}
            isCreating={createProjectMutation.isPending}
          />

          {/* Recent Research Activity Section */}
          {isJobsError ? (
            <div className="rounded-lg border axiom-border-error axiom-bg-error p-3 text-xs axiom-text-error">
              Research activity and analytics could not be loaded. Use “Retry research activity” above to refresh these sections.
            </div>
          ) : (
            <>
              <RecentActivitySection
                workspaceId={workspaceId}
                jobs={filteredJobs}
                projects={projects}
                isLoading={isJobsLoading}
              />
              <ResearchAnalyticsSection
                jobs={jobs}
                projects={projects}
                isLoading={isJobsLoading}
              />
            </>
          )}
        </div>

        {/* Right Column: Start New Research Panel */}
        <div className="lg:col-span-4 xl:col-span-3 sticky top-6">
          <QuickResearchPanel
            workspaceId={workspaceId}
            projects={projects}
          />
        </div>
      </div>
    </div>
  );
}
