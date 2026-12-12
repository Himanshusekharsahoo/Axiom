import { apiClient } from "./client";

export const ACTIVITY_CATEGORIES = ["research", "projects", "documents", "workspace"] as const;
export type ActivityCategory = (typeof ACTIVITY_CATEGORIES)[number];
export type ActivitySort = "newest" | "oldest";

export const ACTIVITY_EVENT_TYPES = [
  "research.submitted",
  "research.started",
  "research.completed",
  "research.failed",
  "research.cancellation_requested",
  "research.cancelled",
  "research.recovered",
  "research.report_generated",
  "project.created",
  "project.renamed",
  "project.description_updated",
  "project.soft_deleted",
  "document.uploaded",
  "document.processing_started",
  "document.indexed",
  "document.processing_failed",
  "document.attached_to_project",
  "document.detached_from_project",
  "workspace.created",
  "workspace.renamed",
] as const;
export type ActivityEventType = (typeof ACTIVITY_EVENT_TYPES)[number];

export function activityEventCategory(eventType: ActivityEventType): ActivityCategory {
  const prefix = eventType.split(".")[0];
  return prefix === "project" ? "projects" : prefix === "document" ? "documents" : prefix === "workspace" ? "workspace" : "research";
}

export interface ActivityListingRequest {
  search?: string;
  category?: ActivityCategory;
  event_type?: ActivityEventType;
  project_id?: string;
  occurred_from?: string;
  occurred_before?: string;
  sort: ActivitySort;
  page_size: number;
  cursor?: string;
}

export interface ActivityListingItem {
  id: string;
  category: string;
  event_type: string;
  schema_version: number;
  occurred_at: string;
  actor_type: string;
  actor_display_name: string | null;
  resource_type: string;
  resource_id: string;
  resource_label: string | null;
  related_project_id: string | null;
  related_project_name: string | null;
  metadata: Record<string, string>;
  metadata_supported: boolean;
  navigation_available: boolean;
  navigation_path: string | null;
  related_project_navigation_path: string | null;
}

export interface ActivityListingResponse {
  items: ActivityListingItem[];
  has_more: boolean;
  next_cursor: string | null;
  page_size: number;
}

export const activityApi = {
  listing: (workspaceId: string, request: ActivityListingRequest, signal?: AbortSignal) =>
    apiClient<ActivityListingResponse>(`/api/v1/workspaces/${workspaceId}/activity/listing`, {
      method: "POST",
      body: JSON.stringify(request),
      signal,
    }),
};
