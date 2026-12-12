import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import AnalyticsPage from "@/app/w/[workspaceId]/analytics/page";
import { analyticsTimezone, buildAnalyticsRequest, localDateRange } from "@/lib/analytics";
import { useAuthStore } from "@/lib/auth-store";
import { workspaceKeys } from "@/lib/query-client";

const WORKSPACE_ID = "43b2845b-f4a6-4636-9ff8-bd15a0d1b161";

vi.mock("next/navigation", () => ({
  useParams: () => ({ workspaceId: WORKSPACE_ID }),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), prefetch: vi.fn() }),
  usePathname: () => `/w/${WORKSPACE_ID}/analytics`,
}));

function baseResponse(tab: string) {
  return {
    tab,
    generated_at: "2026-12-06T12:00:00Z",
    date_from: "2026-11-07T00:00:00Z",
    date_before: "2026-12-07T00:00:00Z",
    timezone: "UTC",
    project_id: null,
    project_name: null,
    cohort: "Test cohort",
    sample_counts: {},
    missing_data: {},
    unsupported_metrics: [],
    limitations: ["Test limitation."],
  };
}

function makeResearchResponse(overrides: Record<string, unknown> = {}) {
  return {
    ...baseResponse("research"),
    total_inquiries: 5,
    completed: 3,
    failed: 1,
    cancelled: 0,
    active: 0,
    terminal: 4,
    unexpected_status_count: 1,
    unexpected_statuses: [{ status: "custom_stage", category: "unexpected", count: 1 }],
    status_distribution_truncated: false,
    rates: {
      completion: 0.75,
      failure: 0.25,
      cancellation: 0,
      denominator: 4,
      unit: "fraction",
    },
    status_distribution: [
      { status: "completed", category: "completed", count: 3 },
      { status: "failed", category: "failed", count: 1 },
      { status: "custom_stage", category: "unexpected", count: 1 },
    ],
    submission_granularity: "day",
    submission_trend: [{ period_start: "2026-12-05", count: 5 }],
    completion_granularity: "day",
    completion_trend: [{ period_start: "2026-12-05", count: 3 }],
    completion_timestamp_missing: 0,
    projects: [
      {
        project_id: "proj-1",
        project_name: "Alpha Project",
        project_deleted: false,
        project_unavailable: false,
        count: 5,
      },
    ],
    projects_truncated: false,
    project_count_total: 1,
    research_inquiries_in_omitted_projects: 0,
    ...overrides,
  };
}

function makePerformanceResponse() {
  const duration = {
    measured_jobs: 2,
    missing_or_invalid_measurements: 0,
    measurement_coverage: 1,
    average_seconds: 45,
    median_seconds: 45,
    minimum_seconds: 30,
    maximum_seconds: 60,
    trend_granularity: "day",
    trend: [{ period_start: "2026-12-05", average_seconds: 45, measured_jobs: 2 }],
  };
  return {
    ...baseResponse("performance"),
    execution_mode_filter: "all",
    eligible_completed_jobs: 2,
    missing_data: {
      completed_jobs_missing_completion_timestamp: 0,
      end_to_end_missing_or_invalid: 0,
      final_attempt_missing_or_invalid: 0,
    },
    end_to_end_completion_time: duration,
    final_attempt_execution_time: { ...duration },
    execution_mode_distribution: [
      {
        mode: "real",
        eligible_jobs: 2,
        end_to_end_measured_jobs: 2,
        final_attempt_measured_jobs: 2,
      },
    ],
  };
}

function makeKnowledgeBaseResponse() {
  return {
    ...baseResponse("knowledge_base"),
    date_from: null,
    date_before: null,
    total_documents: 4,
    indexed_documents: 3,
    pending_documents: 1,
    processing_documents: 0,
    failed_documents: 0,
    unexpected_status_count: 0,
    status_distribution: [
      { key: "completed", count: 3 },
      { key: "pending", count: 1 },
    ],
    status_distribution_truncated: false,
    format_distribution: [{ key: "pdf", count: 4 }],
    format_distribution_truncated: false,
    total_persisted_chunks: 40,
    total_recorded_source_file_bytes: 2048,
    documents_with_known_file_size: 4,
    documents_with_missing_file_size: 0,
    current_project_associations: 4,
    documents_associated_with_multiple_projects: 1,
    shared_document_scope: "All eligible active workspace projects",
  };
}

function makeReportsCitationsResponse() {
  return {
    ...baseResponse("reports_citations"),
    eligible_completed_jobs: 3,
    completed_jobs_missing_completion_timestamp: 0,
    jobs_with_report: 2,
    jobs_without_report: 1,
    report_availability_rate: 2 / 3,
    report_distribution: {
      draft_only: 0,
      polished_only: 1,
      both: 1,
      neither: 1,
    },
    total_citations: 6,
    local_document_citations: 4,
    web_citations: 2,
    other_or_unknown_citations: 0,
    citation_source_distribution: [
      { source_type: "local_document", count: 4 },
      { source_type: "web", count: 2 },
    ],
    citation_source_distribution_truncated: false,
    average_citations_per_completed_job: 2,
    unique_cited_local_documents: 2,
  };
}

function createJsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 200 ? "OK" : "Error",
    json: async () => body,
  } as Response;
}

describe("AnalyticsPage behavioral rendering regression tests", () => {
  let queryClient: QueryClient;

  beforeEach(() => {
    queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });

    useAuthStore.getState().setSession("test-access-token", 900, {
      id: "user-1",
      email: "researcher@axiom.ai",
      full_name: "Researcher",
      role: "user",
      is_active: true,
      created_at: "2026-12-01T00:00:00Z",
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  function renderAnalyticsPage() {
    return render(
      <QueryClientProvider client={queryClient}>
        <AnalyticsPage />
      </QueryClientProvider>
    );
  }

  it("renders Research tab and maps status_distribution via StatusItems without crashing", async () => {
    const researchPayload = makeResearchResponse();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith(`/workspaces/${WORKSPACE_ID}/projects`)) {
          return createJsonResponse([]);
        }
        if (url.endsWith(`/workspaces/${WORKSPACE_ID}/analytics/summary`)) {
          return createJsonResponse(researchPayload);
        }
        throw new Error(`Unexpected fetch URL: ${url}`);
      })
    );

    renderAnalyticsPage();

    const statusList = await screen.findByRole("list", {
      name: "Research status distribution values",
    });

    expect(within(statusList).getByText("Completed")).toBeDefined();
    expect(within(statusList).getByText("Failed")).toBeDefined();
    expect(within(statusList).getByText("Other status: custom_stage")).toBeDefined();
    expect(screen.getByText("Alpha Project")).toBeDefined();
    expect(screen.getByText("75%")).toBeDefined();
  });

  it("renders valid Research responses with empty status_distribution without throwing", async () => {
    const emptyResearch = makeResearchResponse({
      total_inquiries: 0,
      completed: 0,
      failed: 0,
      cancelled: 0,
      active: 0,
      terminal: 0,
      unexpected_status_count: 0,
      unexpected_statuses: [],
      rates: {
        completion: null,
        failure: null,
        cancellation: null,
        denominator: 0,
        unit: "fraction",
      },
      status_distribution: [],
      submission_trend: [],
      completion_trend: [],
      projects: [],
      project_count_total: 0,
    });

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith(`/workspaces/${WORKSPACE_ID}/projects`)) {
          return createJsonResponse([]);
        }
        if (url.endsWith(`/workspaces/${WORKSPACE_ID}/analytics/summary`)) {
          return createJsonResponse(emptyResearch);
        }
        throw new Error(`Unexpected fetch URL: ${url}`);
      })
    );

    renderAnalyticsPage();

    expect(
      await screen.findByText("No research jobs were submitted in this period.")
    ).toBeDefined();
    const statusList = screen.getByRole("list", {
      name: "Research status distribution values",
    });
    expect(within(statusList).getByText("No distribution data.")).toBeDefined();
  });

  it("rejects malformed Research payloads via parseAnalyticsResponse before ResearchTab/StatusItems renders", async () => {
    const malformedResearch = makeResearchResponse();
    delete (malformedResearch as Record<string, unknown>).status_distribution;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith(`/workspaces/${WORKSPACE_ID}/projects`)) {
          return createJsonResponse([]);
        }
        if (url.endsWith(`/workspaces/${WORKSPACE_ID}/analytics/summary`)) {
          return createJsonResponse(malformedResearch);
        }
        throw new Error(`Unexpected fetch URL: ${url}`);
      })
    );

    renderAnalyticsPage();

    expect(
      await screen.findByText(
        "Analytics returned data in an unexpected format. No partial results were displayed."
      )
    ).toBeDefined();
    expect(screen.queryByText("Current status distribution")).toBeNull();
  });

  it("re-validates cached responses in React Query select before reaching ResearchTab", async () => {
    queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: 60_000 } },
    });

    const rangeResult = localDateRange({
      preset: "30days",
      customFrom: "",
      customThrough: "",
    });
    const request = buildAnalyticsRequest(
      "research",
      "",
      "all",
      rangeResult.range,
      analyticsTimezone()
    );
    const staleMalformed = makeResearchResponse();
    delete (staleMalformed as Record<string, unknown>).status_distribution;

    queryClient.setQueryData(
      workspaceKeys.analyticsSummary(WORKSPACE_ID, request),
      staleMalformed
    );

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith(`/workspaces/${WORKSPACE_ID}/projects`)) {
        return createJsonResponse([]);
      }
      if (url.endsWith(`/workspaces/${WORKSPACE_ID}/analytics/summary`)) {
        return createJsonResponse(makeResearchResponse());
      }
      throw new Error(`Unexpected fetch URL: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderAnalyticsPage();

    expect(
      await screen.findByText(
        "Analytics returned data in an unexpected format. No partial results were displayed."
      )
    ).toBeDefined();
    expect(screen.queryByText("Current status distribution")).toBeNull();
  });

  it("renders all four Analytics tabs cleanly with validated responses", async () => {
    const payloads = {
      research: makeResearchResponse(),
      performance: makePerformanceResponse(),
      knowledge_base: makeKnowledgeBaseResponse(),
      reports_citations: makeReportsCitationsResponse(),
    };

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith(`/workspaces/${WORKSPACE_ID}/projects`)) {
          return createJsonResponse([]);
        }
        if (url.endsWith(`/workspaces/${WORKSPACE_ID}/analytics/summary`)) {
          const body = JSON.parse(String(init?.body ?? "{}")) as { tab: keyof typeof payloads };
          return createJsonResponse(payloads[body.tab]);
        }
        throw new Error(`Unexpected fetch URL: ${url}`);
      })
    );

    renderAnalyticsPage();

    expect(await screen.findByText("Current status distribution")).toBeDefined();

    fireEvent.click(screen.getByRole("tab", { name: /Performance/i }));
    expect(await screen.findByText("End-to-end completion time")).toBeDefined();
    expect(screen.getByText("Execution-mode distribution")).toBeDefined();

    fireEvent.click(screen.getByRole("tab", { name: /Knowledge Base/i }));
    expect(await screen.findByText("Current inventory snapshot")).toBeDefined();
    expect(screen.getByText("Recorded source-file size")).toBeDefined();

    fireEvent.click(screen.getByRole("tab", { name: /Reports & Citations/i }));
    expect(await screen.findByRole("heading", { name: "Report availability" })).toBeDefined();
    expect(screen.getByText("Citation sources")).toBeDefined();

    await waitFor(() => {
      expect(screen.getByText("Local document")).toBeDefined();
      expect(screen.getByText("Polished only")).toBeDefined();
    });
  });
});
