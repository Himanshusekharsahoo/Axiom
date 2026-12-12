import { QueryClient } from "@tanstack/react-query";
import { documentKeys } from "./api/documents";
import type { ActivityListingRequest } from "./api/activity";
import type { AnalyticsRequest } from "./api/analytics";
import { clearNotificationQueries } from "./notifications/query-keys";
import { useWorkspaceStore } from "./workspace-store";

/**
 * Global Query Key Factory for strict workspace-scoped caching.
 */
export const workspaceKeys = {
  all: ["workspaces"] as const,
  list: () => [...workspaceKeys.all, "list"] as const,
  detail: (id: string) => [...workspaceKeys.all, id] as const,
  settings: (id: string) => [...workspaceKeys.detail(id), "settings"] as const,
  members: (id: string) => [...workspaceKeys.detail(id), "members"] as const,
  projects: (id: string) => [...workspaceKeys.detail(id), "projects"] as const,
  activity: (id: string) => [...workspaceKeys.detail(id), "activity"] as const,
  analytics: (id: string) => [...workspaceKeys.detail(id), "analytics"] as const,
  analyticsSummary: (id: string, request: AnalyticsRequest) =>
    [...workspaceKeys.analytics(id), "summary", request] as const,
  projectDetail: (wsId: string, projId: string) => [...workspaceKeys.projects(wsId), projId] as const,
  research: (id: string) => [...workspaceKeys.detail(id), "research"] as const,
  researchJob: (wsId: string, jobId: string) => [...workspaceKeys.research(wsId), jobId] as const,
  artifacts: (wsId: string, jobId: string) => [...workspaceKeys.researchJob(wsId, jobId), "artifacts"] as const,
  citations: (wsId: string, jobId: string) => [...workspaceKeys.researchJob(wsId, jobId), "citations"] as const,
  aggregatedArtifacts: (wsId: string, jobIds: readonly string[]) =>
    [...workspaceKeys.research(wsId), "aggregated-artifacts", jobIds] as const,
  telemetry: (id: string) => [...workspaceKeys.detail(id), "telemetry"] as const,
  telemetryDocs: (id: string) => [...workspaceKeys.telemetry(id), "docs"] as const,
  telemetryJobs: (id: string) => [...workspaceKeys.telemetry(id), "jobs"] as const,
};

export const activityKeys = {
  workspace: (workspaceId: string) => workspaceKeys.activity(workspaceId),
  listing: (workspaceId: string, filters: Omit<ActivityListingRequest, "cursor" | "page_size">) =>
    [...workspaceKeys.activity(workspaceId), "listing", filters] as const,
  head: (workspaceId: string, filters: Omit<ActivityListingRequest, "cursor" | "page_size">) =>
    [...workspaceKeys.activity(workspaceId), "head", filters] as const,
};

/** User-scoped account data shared across workspaces; never include secrets in keys. */
export const accountKeys = {
  all: (userId: string) => ["account", userId] as const,
  profile: (userId: string) => [...accountKeys.all(userId), "profile"] as const,
  security: (userId: string) => [...accountKeys.all(userId), "security"] as const,
  sessions: (userId: string) => [...accountKeys.all(userId), "sessions"] as const,
  preferences: (userId: string) => [...accountKeys.all(userId), "preferences"] as const,
};

/** Cancels in-flight workspace queries and removes cached workspace and document entries. */
export function evictWorkspaceCache(qc: QueryClient, workspaceId: string): void {
  if (!workspaceId) return;
  void qc.cancelQueries({ queryKey: workspaceKeys.detail(workspaceId), exact: false });
  qc.removeQueries({
    queryKey: workspaceKeys.detail(workspaceId),
    exact: false,
  });
  void qc.cancelQueries({ queryKey: documentKeys.all(workspaceId), exact: false });
  qc.removeQueries({
    queryKey: documentKeys.all(workspaceId),
    exact: false,
  });
}

/** Cancels in-flight queries, clears React Query cache, and clears workspace store across account boundaries. */
export function clearAccountClientState(qc: QueryClient = getQueryClient()): void {
  clearNotificationQueries(qc);
  void qc.cancelQueries();
  qc.clear();
  useWorkspaceStore.getState().clear();
}

export function createQueryClient(): QueryClient {
  const qc = new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 60 * 1000, // 1 minute
        gcTime: 5 * 60 * 1000, // 5 minutes
        retry: (failureCount, error: unknown) => {
          // Do not retry 401, 403, or 404 errors
          if (error && typeof error === "object" && "status" in error) {
            const status = (error as { status: number }).status;
            if (status === 401 || status === 403 || status === 404) {
              return false;
            }
          }
          return failureCount < 2;
        },
        refetchOnWindowFocus: false,
      },
    },
  });

  // Attach workspace change listener: remove queries for the departed workspace
  useWorkspaceStore.getState().setOnWorkspaceChange((prevId) => {
    if (prevId) {
      evictWorkspaceCache(qc, prevId);
    }
  });

  return qc;
}

let browserQueryClient: QueryClient | undefined = undefined;

export function getQueryClient(): QueryClient {
  if (typeof window === "undefined") {
    return createQueryClient();
  }
  if (!browserQueryClient) {
    browserQueryClient = createQueryClient();
  }
  return browserQueryClient;
}

export const queryClient = getQueryClient();
