import { apiClient } from "./client";
import { useAuthStore } from "@/lib/auth-store";
import { coordinateTokenRefresh } from "@/lib/auth-sync";
import type { ResearchArtifact } from "@/types/artifact";

export const artifactsApi = {
  /**
   * Lists compiled research artifacts for a job.
   * Path: GET /api/v1/workspaces/{workspace_id}/research/{job_id}/artifacts
   */
  listArtifacts: async (
    workspaceId: string,
    jobId: string
  ): Promise<ResearchArtifact[]> => {
    return apiClient<ResearchArtifact[]>(
      `/api/v1/workspaces/${workspaceId}/research/${jobId}/artifacts`
    );
  },

  /**
   * Downloads a compiled artifact using authenticated fetch.
   * Standard <a> links cannot attach Bearer authorization headers;
   * this method fetches binary data as a Blob and triggers programmatic download.
   * 
   * Path: GET /api/v1/workspaces/{workspace_id}/research/{job_id}/artifacts/{artifact_id}/download
   */
  downloadArtifact: async (
    workspaceId: string,
    jobId: string,
    artifactId: string,
    fileName: string
  ): Promise<void> => {
    let token = useAuthStore.getState().accessToken;
    const expiresAt = useAuthStore.getState().expiresAt;

    if (!token || (expiresAt && expiresAt - Date.now() < 30_000)) {
      token = await coordinateTokenRefresh();
    }

    const headers: Record<string, string> = {};
    if (token) {
      headers["Authorization"] = `Bearer ${token}`;
    }

    const response = await fetch(
      `/api/v1/workspaces/${workspaceId}/research/${jobId}/artifacts/${artifactId}/download`,
      { headers }
    );

    if (!response.ok) {
      throw new Error(`Failed to download artifact: ${response.status} ${response.statusText}`);
    }

    const blob = await response.blob();
    const objectUrl = window.URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = objectUrl;
    link.download = fileName;
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.URL.revokeObjectURL(objectUrl);
  },
};
