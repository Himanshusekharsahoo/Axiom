/**
 * Workspace and RBAC Types matching backend Pydantic schemas.
 */

export type WorkspaceRole = "workspace_admin" | "researcher" | "viewer";

export interface Workspace {
  id: string;
  name: string;
  slug: string;
  description?: string | null;
  owner_id?: string | null;
  organization_id: string | null;
  created_at: string;
}

export interface WorkspaceCreate {
  name: string;
  slug?: string | null;
  description?: string | null;
  organization_id?: string | null;
}

export interface WorkspaceSettings {
  id: string;
  name: string;
  description: string | null;
  created_at: string;
  current_user_role: WorkspaceRole;
  can_update_settings: boolean;
  can_delete_workspace: boolean;
}

export interface WorkspaceUpdate {
  name: string;
  description?: string | null;
}

export interface WorkspaceDeleteResponse {
  message: string;
  id: string;
}

export interface WorkspaceMember {
  id: string;
  workspace_id: string;
  user_id: string;
  role: WorkspaceRole;
  created_at: string;
}

export interface WorkspaceMemberAddRequest {
  user_id: string;
  role: WorkspaceRole;
}
