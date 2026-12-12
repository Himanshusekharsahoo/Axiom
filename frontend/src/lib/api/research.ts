import { apiClient } from "./client";
import type {
  CitationResponse,
  ResearchJobCreate,
  ResearchJobResponse,
  ResearchListingRequest,
  ResearchListingResponse,
  ResearchResumeResponse,
} from "@/types/research";
import type { PaginationParams } from "@/types/api";

export interface ListResearchJobsParams extends PaginationParams {
  project_id?: string;
}

export const researchApi = {
  /**
   * Submits a research job with atomic transactional outbox creation.
   * Path: POST /api/v1/workspaces/{workspace_id}/research
   * Status Code: 201 Created (both initial submission and deduplication hit)
   */
  submitJob: async (
    workspaceId: string,
    data: ResearchJobCreate
  ): Promise<ResearchJobResponse> => {
    return apiClient<ResearchJobResponse>(`/api/v1/workspaces/${workspaceId}/research`, {
      method: "POST",
      body: JSON.stringify(data),
    });
  },

  /**
   * Lists research jobs in the workspace with pagination.
   * Path: GET /api/v1/workspaces/{workspace_id}/research
   */
  listJobs: async (
    workspaceId: string,
    params: ListResearchJobsParams = {}
  ): Promise<ResearchJobResponse[]> => {
    return apiClient<ResearchJobResponse[]>(`/api/v1/workspaces/${workspaceId}/research`, {
      params: {
        skip: params.skip ?? 0,
        limit: params.limit ?? 50,
        project_id: params.project_id,
      },
    });
  },

  /** Workspace-scoped lightweight management listing. Search is sent in the request body, not the URL. */
  listManagement: async (
    workspaceId: string,
    filters: ResearchListingRequest
  ): Promise<ResearchListingResponse> => apiClient<ResearchListingResponse>(
    `/api/v1/workspaces/${workspaceId}/research/listing`,
    { method: "POST", body: JSON.stringify(filters) }
  ),

  /**
   * Retrieves details and status for a specific research job.
   * Path: GET /api/v1/workspaces/{workspace_id}/research/{job_id}
   */
  getJob: async (
    workspaceId: string,
    jobId: string
  ): Promise<ResearchJobResponse> => {
    return apiClient<ResearchJobResponse>(
      `/api/v1/workspaces/${workspaceId}/research/${jobId}`
    );
  },

  /**
   * Requests cooperative cancellation of a research job.
   * Sets status="cancel_requested" in DB and sets Redis cancel flag.
   * Path: POST /api/v1/workspaces/{workspace_id}/research/{job_id}/cancel
   */
  cancelJob: async (
    workspaceId: string,
    jobId: string
  ): Promise<ResearchJobResponse> => {
    return apiClient<ResearchJobResponse>(
      `/api/v1/workspaces/${workspaceId}/research/${jobId}/cancel`,
      {
        method: "POST",
      }
    );
  },

  /** Accepts a same-job resume request from the backend-selected checkpoint. */
  resumeJob: async (
    workspaceId: string,
    jobId: string,
    idempotencyKey: string
  ): Promise<ResearchResumeResponse> => {
    return apiClient<ResearchResumeResponse>(
      `/api/v1/workspaces/${workspaceId}/research/${jobId}/resume`,
      {
        method: "POST",
        headers: { "Idempotency-Key": idempotencyKey },
      }
    );
  },

  /**
   * Retrieves fine-grained citations and source provenance records for a research job.
   * Path: GET /api/v1/workspaces/{workspace_id}/research/{job_id}/citations
   */
  listCitations: async (
    workspaceId: string,
    jobId: string,
    params: PaginationParams = {}
  ): Promise<CitationResponse[]> => {
    return apiClient<CitationResponse[]>(
      `/api/v1/workspaces/${workspaceId}/research/${jobId}/citations`,
      {
        params: {
          skip: params.skip ?? 0,
          limit: params.limit ?? 200,
        },
      }
    );
  },
};
