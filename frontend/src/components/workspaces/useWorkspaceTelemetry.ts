"use client";

import { useQuery } from "@tanstack/react-query";
import { documentsApi } from "@/lib/api/documents";
import { researchApi } from "@/lib/api/research";
import { workspaceKeys } from "@/lib/query-client";

export interface WorkspaceTelemetry {
  sourceCount: number;
  reportCount: number;
  isLoading: boolean;
}

/**
 * Iterates through paginated research jobs to determine the genuine total count.
 * The FastAPI endpoint GET /api/v1/workspaces/{id}/research returns List[ResearchJobResponse]
 * (with pagination parameters skip and limit up to 100) rather than a wrapped response with total.
 *
 * This function queries with limit=100 and iterates across pages if required,
 * ensuring telemetry displays the genuine count without truncating or fabricating data.
 */
export async function fetchActualReportCount(workspaceId: string): Promise<number> {
  const PAGE_SIZE = 100; // Maximum allowed by backend Query(le=100)
  let total = 0;
  let skip = 0;
  const MAX_PAGES = 10; // Defensive ceiling: supports up to 1,000 jobs per workspace

  for (let page = 0; page < MAX_PAGES; page++) {
    const jobs = await researchApi.listJobs(workspaceId, { skip, limit: PAGE_SIZE });
    if (!Array.isArray(jobs) || jobs.length === 0) {
      break;
    }
    total += jobs.length;
    // If the returned batch is smaller than PAGE_SIZE, we have reached the end
    if (jobs.length < PAGE_SIZE) {
      break;
    }
    skip += PAGE_SIZE;
  }

  return total;
}

/**
 * Retrieves actual telemetry counts (sources and research reports)
 * for an individual workspace without fabricated metrics.
 */
export function useWorkspaceTelemetry(workspaceId: string): WorkspaceTelemetry {
  const { data: docsData, isLoading: isDocsLoading } = useQuery({
    queryKey: workspaceKeys.telemetryDocs(workspaceId),
    queryFn: () => documentsApi.listDocuments(workspaceId, { limit: 1 }),
    enabled: !!workspaceId,
    staleTime: 60_000,
    retry: 1,
  });

  const { data: reportCount, isLoading: isJobsLoading } = useQuery({
    queryKey: workspaceKeys.telemetryJobs(workspaceId),
    queryFn: () => fetchActualReportCount(workspaceId),
    enabled: !!workspaceId,
    staleTime: 60_000,
    retry: 1,
  });

  return {
    sourceCount: docsData?.total ?? 0,
    reportCount: reportCount ?? 0,
    isLoading: isDocsLoading || isJobsLoading,
  };
}
