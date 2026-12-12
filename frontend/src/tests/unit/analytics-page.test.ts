import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { workspaceKeys } from "@/lib/query-client";
import { AnalyticsContractError, parseAnalyticsResponse } from "@/lib/api/analytics";
import {
  buildAnalyticsRequest,
  formatDuration,
  formatPercent,
  localDateRange,
  type DateRangeSelection,
} from "@/lib/analytics";

const workspaceId = "43b2845b-f4a6-4636-9ff8-bd15a0d1b161";
const now = new Date(2026, 2, 10, 15, 30);
const defaults: DateRangeSelection = { preset: "30days", customFrom: "2026-02-09", customThrough: "2026-03-10" };

function base(tab: string) {
  return {
    tab, generated_at: "2026-12-06T12:00:00Z", date_from: null, date_before: null,
    timezone: "UTC", project_id: null, project_name: null, cohort: "test cohort",
    sample_counts: {}, missing_data: {}, unsupported_metrics: [], limitations: [],
  };
}

function validResponses() {
  const duration = {
    measured_jobs: 0, missing_or_invalid_measurements: 0, measurement_coverage: null,
    average_seconds: null, median_seconds: null, minimum_seconds: null, maximum_seconds: null,
    trend_granularity: "day", trend: [],
  };
  return [
    {
      ...base("research"), total_inquiries: 0, completed: 0, failed: 0, cancelled: 0, active: 0,
      terminal: 0, unexpected_status_count: 0, unexpected_statuses: [], status_distribution_truncated: false,
      rates: { completion: null, failure: null, cancellation: null, denominator: 0, unit: "fraction" },
      status_distribution: [], submission_granularity: "day", submission_trend: [],
      completion_granularity: "day", completion_trend: [], completion_timestamp_missing: 0,
      projects: [], projects_truncated: false, project_count_total: 0, research_inquiries_in_omitted_projects: 0,
    },
    {
      ...base("performance"), execution_mode_filter: "all", eligible_completed_jobs: 0,
      end_to_end_completion_time: { ...duration }, final_attempt_execution_time: { ...duration }, execution_mode_distribution: [],
    },
    {
      ...base("knowledge_base"), total_documents: 0, indexed_documents: 0, pending_documents: 0,
      processing_documents: 0, failed_documents: 0, unexpected_status_count: 0, status_distribution: [],
      status_distribution_truncated: false, format_distribution: [], format_distribution_truncated: false,
      total_persisted_chunks: 0, total_recorded_source_file_bytes: 0, documents_with_known_file_size: 0,
      documents_with_missing_file_size: 0, current_project_associations: 0,
      documents_associated_with_multiple_projects: 0, shared_document_scope: "workspace",
    },
    {
      ...base("reports_citations"), eligible_completed_jobs: 0, completed_jobs_missing_completion_timestamp: 0,
      jobs_with_report: 0, jobs_without_report: 0, report_availability_rate: null,
      report_distribution: { draft_only: 0, polished_only: 0, both: 0, neither: 0 },
      total_citations: 0, local_document_citations: 0, web_citations: 0, other_or_unknown_citations: 0,
      citation_source_distribution: [], citation_source_distribution_truncated: false,
      average_citations_per_completed_job: null, unique_cited_local_documents: 0,
    },
  ];
}

describe("Analytics frontend contracts", () => {
  it("constructs local-calendar preset and custom boundaries, including the full end date", () => {
    const preset = localDateRange({ ...defaults, preset: "7days" }, now);
    expect(preset.error).toBeNull();
    const presetFrom = new Date(preset.range!.date_from!);
    const presetBefore = new Date(preset.range!.date_before!);
    expect([presetFrom.getFullYear(), presetFrom.getMonth(), presetFrom.getDate(), presetFrom.getHours()]).toEqual([2026, 2, 4, 0]);
    expect([presetBefore.getFullYear(), presetBefore.getMonth(), presetBefore.getDate(), presetBefore.getHours()]).toEqual([2026, 2, 11, 0]);

    const custom = localDateRange({ ...defaults, preset: "custom" }, now);
    const customBefore = new Date(custom.range!.date_before!);
    expect([customBefore.getFullYear(), customBefore.getMonth(), customBefore.getDate(), customBefore.getHours()]).toEqual([2026, 2, 11, 0]);
    expect(localDateRange({ ...defaults, preset: "all" }, now).range).toEqual({});
  });

  it("rejects invalid and reversed custom ranges before request construction", () => {
    expect(localDateRange({ ...defaults, preset: "custom", customFrom: "2026-02-30" }, now).range).toBeNull();
    expect(localDateRange({ ...defaults, preset: "custom", customFrom: "2026-03-11", customThrough: "2026-03-10" }, now).error).toMatch(/on or before/);
  });

  it("uses local midnight boundaries across a daylight-saving transition", () => {
    const priorTimezone = process.env.TZ;
    try {
      process.env.TZ = "America/New_York";
      const result = localDateRange({ preset: "custom", customFrom: "2026-03-08", customThrough: "2026-03-08" });
      const elapsedHours = (Date.parse(result.range!.date_before!) - Date.parse(result.range!.date_from!)) / 3_600_000;
      expect(elapsedHours).toBe(23);
    } finally {
      if (priorTimezone === undefined) delete process.env.TZ;
      else process.env.TZ = priorTimezone;
    }
  });

  it("omits date boundaries from current inventory and mode from non-performance requests", () => {
    const range = { date_from: "2026-01-01T00:00:00Z", date_before: "2026-02-01T00:00:00Z" };
    expect(buildAnalyticsRequest("knowledge_base", "project-1", "real", range, "UTC")).toEqual({
      tab: "knowledge_base", timezone: "UTC", project_id: "project-1",
    });
    expect(buildAnalyticsRequest("research", "", "real", range, "UTC")).toEqual({
      tab: "research", timezone: "UTC", date_from: range.date_from, date_before: range.date_before,
    });
    expect(buildAnalyticsRequest("performance", "", "mock", {}, "UTC").execution_mode).toBe("mock");
  });

  it("keeps N/A distinct from measured zero and formats rates as percentages", () => {
    expect(formatPercent(null)).toBe("N/A");
    expect(formatPercent(0)).toBe("0%");
    expect(formatDuration(null)).toBe("N/A");
    expect(formatDuration(0)).toBe("0 sec");
  });

  it("accepts a valid empty Research status distribution without manufacturing entries", () => {
    const [research] = validResponses();
    const parsed = parseAnalyticsResponse(research);
    expect(parsed.tab).toBe("research");
    if (parsed.tab === "research") expect(parsed.status_distribution).toEqual([]);
  });

  it("rejects the missing or malformed status distribution that would break StatusItems", () => {
    const [research] = validResponses();
    const missing = { ...research } as Record<string, unknown>;
    delete missing.status_distribution;
    expect(() => parseAnalyticsResponse(missing)).toThrow(AnalyticsContractError);
    expect(() => parseAnalyticsResponse(missing)).toThrow("status_distribution");

    expect(() => parseAnalyticsResponse({ ...research, status_distribution: [{ status: "completed", category: "completed", count: "1" }] })).toThrow("status_distribution[0].count");
    expect(() => parseAnalyticsResponse({ data: research })).toThrow("tab");
  });

  it("validates required arrays and nested trends for the other Analytics tabs", () => {
    const [, performance, knowledgeBase, reports] = validResponses();
    for (const response of validResponses()) expect(() => parseAnalyticsResponse(response)).not.toThrow();
    expect(() => parseAnalyticsResponse({ ...performance, execution_mode_distribution: undefined })).toThrow("execution_mode_distribution");
    expect(() => parseAnalyticsResponse({ ...knowledgeBase, format_distribution: undefined })).toThrow("format_distribution");
    expect(() => parseAnalyticsResponse({ ...reports, citation_source_distribution: undefined })).toThrow("citation_source_distribution");
    const performanceObject = performance as unknown as Record<string, unknown>;
    const durationObject = performanceObject.end_to_end_completion_time as Record<string, unknown>;
    const badDuration = { ...durationObject, trend: undefined };
    expect(() => parseAnalyticsResponse({ ...performance, end_to_end_completion_time: badDuration })).toThrow("end_to_end_completion_time.trend");
  });

  it("scopes Analytics cache entries by workspace, tab, and request filters", () => {
    const request = { tab: "performance" as const, timezone: "UTC", execution_mode: "mock" as const };
    expect(workspaceKeys.analyticsSummary(workspaceId, request)).not.toEqual(workspaceKeys.analyticsSummary("other", request));
    expect(workspaceKeys.analyticsSummary(workspaceId, request)).not.toEqual(workspaceKeys.analyticsSummary(workspaceId, { ...request, execution_mode: "real" }));
  });

  it("keeps the dedicated page on the authenticated aggregate API and preserves safe UI boundaries", () => {
    const page = readFileSync("src/app/w/[workspaceId]/analytics/page.tsx", "utf8");
    const api = readFileSync("src/lib/api/analytics.ts", "utf8");
    const sidebar = readFileSync("src/components/dashboard/Sidebar.tsx", "utf8");
    const cache = readFileSync("src/lib/query-client.ts", "utf8");
    const charts = readFileSync("src/components/analytics/AnalyticsCharts.tsx", "utf8");
    const analyticsApi = readFileSync("src/lib/api/analytics.ts", "utf8");
    expect(api).toContain("/analytics/summary");
    expect(api).toContain("method: \"POST\"");
    expect(page).toContain('useState<AnalyticsTab>("research")');
    expect(page).toContain('role="tablist"');
    expect(page).toContain('aria-selected={tab === item.id}');
    expect(page).toContain("workspaceKeys.analyticsSummary(workspaceId, request)");
    expect(page).toContain("!authorizationBlocked");
    expect(page).toContain("setAuthorizationBlocked(true)");
    expect(page).toContain("queryClient.removeQueries({ queryKey: workspaceKeys.analytics(workspaceId) })");
    expect(page).toContain("data.status_distribution_truncated");
    expect(page).toContain("data.projects_truncated");
    expect(page).toContain("data.citation_source_distribution_truncated");
    expect(page).toContain("missing_or_invalid_measurements");
    expect(page).toContain("average_seconds");
    expect(page).toContain("data.report_distribution");
    expect(page).toContain("data.citation_source_distribution");
    expect(page).toContain("data.unexpected_status_count");
    expect(page).toContain("function StatusItems(items: ReadonlyArray<StatusCount>)");
    expect(page).toContain("StatusItems(data.status_distribution)");
    expect(page).toContain("AnalyticsContractError, parseAnalyticsResponse");
    expect(page).toContain("select: parseAnalyticsResponse");
    expect(page).toContain("Analytics returned data in an unexpected format");
    expect((page.match(/StatusItems\(/g) ?? [])).toHaveLength(2);
    expect(analyticsApi).toContain("apiClient<unknown>");
    expect(analyticsApi).toContain("return parseAnalyticsResponse(response)");
    expect(analyticsApi).toContain("function assertPerformance");
    expect(analyticsApi).toContain("function assertKnowledgeBase");
    expect(analyticsApi).toContain("function assertReportsCitations");
    expect(page).toContain("responseMatchesTab");
    expect(page).toContain("projectQuery.isError");
    expect(charts).toContain("if (!point)");
    expect(charts).toContain("bucket.average_seconds === null");
    expect(charts).toContain("var(--axiom-accent-fill");
    expect(sidebar).toContain('href: `${basePath}/analytics`');
    expect(cache).toContain('analytics: (id: string) => [...workspaceKeys.detail(id), "analytics"]');
  });
});
