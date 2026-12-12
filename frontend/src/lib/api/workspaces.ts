import { apiClient } from "./client";
import type {
  Workspace,
  WorkspaceCreate,
  WorkspaceMember,
  WorkspaceMemberAddRequest,
  WorkspaceSettings,
  WorkspaceUpdate,
  WorkspaceDeleteResponse,
} from "@/types/workspace";

export const workspacesApi = {
  /**
   * Lists all workspaces where the current user has active membership.
   * Path: GET /api/v1/workspaces
   */
  listWorkspaces: async (): Promise<Workspace[]> => {
    return apiClient<Workspace[]>("/api/v1/workspaces");
  },

  /**
   * Creates a new workspace. Caller becomes workspace_admin.
   * Path: POST /api/v1/workspaces
   */
  createWorkspace: async (data: WorkspaceCreate): Promise<Workspace> => {
    return apiClient<Workspace>("/api/v1/workspaces", {
      method: "POST",
      body: JSON.stringify(data),
    });
  },

  /**
   * Retrieves workspace details by ID.
   * Path: GET /api/v1/workspaces/{workspace_id}
   */
  getWorkspace: async (workspaceId: string): Promise<Workspace> => {
    return apiClient<Workspace>(`/api/v1/workspaces/${workspaceId}`);
  },

  /** Retrieves workspace Settings metadata and the authenticated member's permissions. */
  getWorkspaceSettings: async (workspaceId: string): Promise<WorkspaceSettings> =>
    apiClient<WorkspaceSettings>(`/api/v1/workspaces/${workspaceId}/settings`),

  /**
   * Updates workspace details (e.g. rename).
   * Path: PATCH /api/v1/workspaces/{workspace_id}
   */
  updateWorkspace: async (
    workspaceId: string,
    data: WorkspaceUpdate
  ): Promise<Workspace> => {
    return apiClient<Workspace>(`/api/v1/workspaces/${workspaceId}`, {
      method: "PATCH",
      body: JSON.stringify(data),
    });
  },

  /**
   * Deletes a workspace.
   * Path: DELETE /api/v1/workspaces/{workspace_id}
   */
  deleteWorkspace: async (workspaceId: string): Promise<WorkspaceDeleteResponse> => {
    return apiClient<WorkspaceDeleteResponse>(`/api/v1/workspaces/${workspaceId}`, {
      method: "DELETE",
      retryAuthOn401: false,
    });
  },

  /**
   * Lists members of a workspace.
   * Path: GET /api/v1/workspaces/{workspace_id}/members
   */
  listMembers: async (workspaceId: string): Promise<WorkspaceMember[]> => {
    return apiClient<WorkspaceMember[]>(`/api/v1/workspaces/${workspaceId}/members`);
  },

  /**
   * Adds a member to the workspace. Requires workspace_admin.
   * Path: POST /api/v1/workspaces/{workspace_id}/members
   */
  addMember: async (
    workspaceId: string,
    data: WorkspaceMemberAddRequest
  ): Promise<WorkspaceMember> => {
    return apiClient<WorkspaceMember>(`/api/v1/workspaces/${workspaceId}/members`, {
      method: "POST",
      body: JSON.stringify(data),
    });
  },
};
