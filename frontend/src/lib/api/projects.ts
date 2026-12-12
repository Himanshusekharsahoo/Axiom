import { apiClient } from "./client";
import type { Project, ProjectCreate, ProjectDeleteResponse, ProjectUpdate } from "@/types/project";

export const projectsApi = {
  /**
   * Lists projects within an authorized workspace.
   * Path: GET /api/v1/workspaces/{workspace_id}/projects
   */
  listProjects: async (workspaceId: string): Promise<Project[]> => {
    return apiClient<Project[]>(`/api/v1/workspaces/${workspaceId}/projects`);
  },

  /**
   * Creates a new project in the workspace.
   * Path: POST /api/v1/workspaces/{workspace_id}/projects
   */
  createProject: async (
    workspaceId: string,
    data: ProjectCreate
  ): Promise<Project> => {
    return apiClient<Project>(`/api/v1/workspaces/${workspaceId}/projects`, {
      method: "POST",
      body: JSON.stringify(data),
    });
  },

  /**
   * Retrieves project details.
   * Path: GET /api/v1/workspaces/{workspace_id}/projects/{project_id}
   */
  getProject: async (
    workspaceId: string,
    projectId: string
  ): Promise<Project> => {
    return apiClient<Project>(`/api/v1/workspaces/${workspaceId}/projects/${projectId}`);
  },

  updateProject: async (workspaceId: string, projectId: string, data: ProjectUpdate): Promise<Project> =>
    apiClient<Project>(`/api/v1/workspaces/${workspaceId}/projects/${projectId}`, {
      method: "PATCH",
      body: JSON.stringify(data),
    }),

  deleteProject: async (workspaceId: string, projectId: string): Promise<ProjectDeleteResponse> =>
    apiClient<ProjectDeleteResponse>(`/api/v1/workspaces/${workspaceId}/projects/${projectId}`, {
      method: "DELETE",
    }),
};
