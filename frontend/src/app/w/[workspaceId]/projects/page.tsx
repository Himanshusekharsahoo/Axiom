"use client";

import { useParams } from "next/navigation";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { projectsApi } from "@/lib/api/projects";
import { workspaceKeys } from "@/lib/query-client";
import { ProjectsSection } from "@/components/dashboard/ProjectsSection";
import { Breadcrumbs } from "@/components/navigation/Breadcrumbs";
import { documentKeys } from "@/lib/api/documents";
import type { Project, ProjectCreate, ProjectUpdate } from "@/types/project";
import { ApiError } from "@/types/api";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { workspacesApi } from "@/lib/api/workspaces";
import { useAuthStore } from "@/lib/auth-store";

export default function WorkspaceProjectsPage() {
  const params = useParams();
  const workspaceId = params.workspaceId as string;
  const queryClient = useQueryClient();
  const currentUserId = useAuthStore((state) => state.user?.id);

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
  const membersQuery = useQuery({
    queryKey: workspaceKeys.members(workspaceId),
    queryFn: () => workspacesApi.listMembers(workspaceId),
    enabled: Boolean(workspaceId && currentUserId),
  });
  const currentRole = membersQuery.data?.find((member) => member.user_id === currentUserId)?.role;

  const createProjectMutation = useMutation({
    mutationFn: (data: ProjectCreate) =>
      projectsApi.createProject(workspaceId, data),
    onMutate: () => ({ targetWorkspaceId: workspaceId }),
    onSuccess: (_data, _variables, context) => {
      const targetWorkspaceId = context?.targetWorkspaceId ?? workspaceId;
      queryClient.invalidateQueries({ queryKey: workspaceKeys.projects(targetWorkspaceId) });
    },
  });
  const updateProjectMutation = useMutation({
    mutationFn: (input: { project: Project; data: ProjectUpdate; workspaceId: string }) =>
      projectsApi.updateProject(input.workspaceId, input.project.id, input.data),
    onSuccess: async (updated, input) => {
      queryClient.setQueryData(workspaceKeys.projectDetail(input.workspaceId, updated.id), updated);
      await queryClient.invalidateQueries({ queryKey: workspaceKeys.projects(input.workspaceId) });
    },
  });
  const deleteProjectMutation = useMutation({
    mutationFn: (input: { project: Project; workspaceId: string }) =>
      projectsApi.deleteProject(input.workspaceId, input.project.id),
    onSuccess: async (_result, input) => {
      queryClient.removeQueries({ queryKey: workspaceKeys.projectDetail(input.workspaceId, input.project.id) });
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: workspaceKeys.projects(input.workspaceId) }),
        queryClient.invalidateQueries({ queryKey: documentKeys.project(input.workspaceId, input.project.id) }),
        queryClient.invalidateQueries({ queryKey: documentKeys.all(input.workspaceId) }),
      ]);
    },
  });
  const safeError = (error: unknown, fallback: string) => error instanceof ApiError && error.status === 403
    ? "Your workspace role does not allow this project action."
    : error instanceof ApiError && error.status === 409
      ? "This project still has active research or documents being processed. Try again when those operations finish."
      : fallback;

  return (
    <div className="space-y-6">
      <Breadcrumbs items={[
        { label: "Workspace", href: `/w/${workspaceId}` },
        { label: "Projects" },
      ]} />
      {/* Page title and description */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 border-b axiom-border-soft pb-5">
        <div>
          <h1 className="text-2xl font-bold tracking-tight axiom-text-primary">Research Projects</h1>
          <p className="mt-1 text-sm axiom-text-muted">Organize related research and source documents into projects.</p>
        </div>
      </div>

      {membersQuery.isError && <Alert variant="warning" title="Project actions could not be authorized"><div className="flex items-center justify-between gap-3"><span>Role information is unavailable, so create, edit, and delete controls are hidden.</span><Button type="button" size="sm" variant="outline" onClick={() => membersQuery.refetch()}>Retry</Button></div></Alert>}

      {/* Projects Section with Cards / Table Toggle */}
      <ProjectsSection
        workspaceId={workspaceId}
        projects={projects}
        isLoading={isProjectsLoading}
        isError={isProjectsError}
        onRetry={() => refetchProjects()}
        onCreateProject={(data) => createProjectMutation.mutateAsync(data).then(() => {})}
        isCreating={createProjectMutation.isPending}
        managementEnabled
        canCreateProjects={currentRole === "workspace_admin" || currentRole === "researcher"}
        canEditProjects={currentRole === "workspace_admin" || currentRole === "researcher"}
        canDeleteProjects={currentRole === "workspace_admin"}
        onUpdateProject={(project, data) => { updateProjectMutation.reset(); return updateProjectMutation.mutateAsync({ workspaceId, project, data }).then(() => {}); }}
        onDeleteProject={(project) => { deleteProjectMutation.reset(); return deleteProjectMutation.mutateAsync({ workspaceId, project }).then(() => {}); }}
        isUpdating={updateProjectMutation.isPending}
        isDeleting={deleteProjectMutation.isPending}
        updateError={updateProjectMutation.error ? updateProjectMutation.error instanceof ApiError && updateProjectMutation.error.status === 403 ? "You need researcher or administrator access to update a project." : safeError(updateProjectMutation.error, "Could not update the project.") : null}
        deleteError={deleteProjectMutation.error ? deleteProjectMutation.error instanceof ApiError && deleteProjectMutation.error.status === 403 ? "You need workspace administrator access to delete a project." : safeError(deleteProjectMutation.error, "Could not delete the project.") : null}
      />
    </div>
  );
}
