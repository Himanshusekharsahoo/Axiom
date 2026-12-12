import { apiClient } from "./client";

export type AnalyticsTab = "research" | "performance" | "knowledge_base" | "reports_citations";
export type ExecutionMode = "all" | "mock" | "real" | "unknown";
export type TimeGranularity = "day" | "week" | "month" | "year" | "decade";

export interface AnalyticsRequest {
  tab: AnalyticsTab;
  project_id?: string;
  date_from?: string;
  date_before?: string;
  timezone: string;
  execution_mode?: ExecutionMode;
}

export interface AnalyticsResponseBase {
  tab: AnalyticsTab;
  generated_at: string;
  date_from: string | null;
  date_before: string | null;
  timezone: string;
  project_id: string | null;
  project_name: string | null;
  cohort: string;
  sample_counts: Record<string, number>;
  missing_data: Record<string, number>;
  unsupported_metrics: string[];
  limitations: string[];
}

export interface RateMetrics {
  completion: number | null;
  failure: number | null;
  cancellation: number | null;
  denominator: number;
  unit: "fraction";
}

export interface StatusCount {
  status: string;
  category: "completed" | "active" | "failed" | "cancelled" | "unexpected";
  count: number;
}

export interface CountBucket {
  period_start: string;
  count: number;
}

export interface DurationBucket {
  period_start: string;
  average_seconds: number | null;
  measured_jobs: number;
}

export interface DurationMeasurement {
  measured_jobs: number;
  missing_or_invalid_measurements: number;
  measurement_coverage: number | null;
  average_seconds: number | null;
  median_seconds: number | null;
  minimum_seconds: number | null;
  maximum_seconds: number | null;
  trend_granularity: TimeGranularity;
  trend: DurationBucket[];
}

export interface ProjectResearchCount {
  project_id: string;
  project_name: string | null;
  project_deleted: boolean | null;
  project_unavailable: boolean;
  count: number;
}

export interface ResearchAnalyticsResponse extends AnalyticsResponseBase {
  tab: "research";
  total_inquiries: number;
  completed: number;
  failed: number;
  cancelled: number;
  active: number;
  terminal: number;
  unexpected_status_count: number;
  unexpected_statuses: StatusCount[];
  status_distribution_truncated: boolean;
  rates: RateMetrics;
  status_distribution: StatusCount[];
  submission_granularity: TimeGranularity;
  submission_trend: CountBucket[];
  completion_granularity: TimeGranularity;
  completion_trend: CountBucket[];
  completion_timestamp_missing: number;
  projects: ProjectResearchCount[];
  projects_truncated: boolean;
  project_count_total: number;
  research_inquiries_in_omitted_projects: number;
}

export interface ExecutionModeCount {
  mode: "mock" | "real" | "unknown";
  eligible_jobs: number;
  end_to_end_measured_jobs: number;
  final_attempt_measured_jobs: number;
}

export interface PerformanceAnalyticsResponse extends AnalyticsResponseBase {
  tab: "performance";
  execution_mode_filter: ExecutionMode;
  eligible_completed_jobs: number;
  end_to_end_completion_time: DurationMeasurement;
  final_attempt_execution_time: DurationMeasurement;
  execution_mode_distribution: ExecutionModeCount[];
}

export interface BreakdownItem {
  key: string;
  count: number;
}

export interface KnowledgeBaseAnalyticsResponse extends AnalyticsResponseBase {
  tab: "knowledge_base";
  total_documents: number;
  indexed_documents: number;
  pending_documents: number;
  processing_documents: number;
  failed_documents: number;
  unexpected_status_count: number;
  status_distribution: BreakdownItem[];
  status_distribution_truncated: boolean;
  format_distribution: BreakdownItem[];
  format_distribution_truncated: boolean;
  total_persisted_chunks: number;
  total_recorded_source_file_bytes: number;
  documents_with_known_file_size: number;
  documents_with_missing_file_size: number;
  current_project_associations: number;
  documents_associated_with_multiple_projects: number;
  shared_document_scope: string;
}

export interface ReportAvailabilityDistribution {
  draft_only: number;
  polished_only: number;
  both: number;
  neither: number;
}

export interface CitationSourceCount {
  source_type: string;
  count: number;
}

export interface ReportsCitationsAnalyticsResponse extends AnalyticsResponseBase {
  tab: "reports_citations";
  eligible_completed_jobs: number;
  completed_jobs_missing_completion_timestamp: number;
  jobs_with_report: number;
  jobs_without_report: number;
  report_availability_rate: number | null;
  report_distribution: ReportAvailabilityDistribution;
  total_citations: number;
  local_document_citations: number;
  web_citations: number;
  other_or_unknown_citations: number;
  citation_source_distribution: CitationSourceCount[];
  citation_source_distribution_truncated: boolean;
  average_citations_per_completed_job: number | null;
  unique_cited_local_documents: number;
}

export type AnalyticsResponse =
  | ResearchAnalyticsResponse
  | PerformanceAnalyticsResponse
  | KnowledgeBaseAnalyticsResponse
  | ReportsCitationsAnalyticsResponse;

type JsonObject = Record<string, unknown>;

export class AnalyticsContractError extends Error {
  constructor(path: string) {
    super(`Analytics response is missing or malformed required field: ${path}`);
    this.name = "AnalyticsContractError";
  }
}

function objectAt(value: unknown, path: string): JsonObject {
  if (value === null || typeof value !== "object" || Array.isArray(value)) throw new AnalyticsContractError(path);
  return value as JsonObject;
}

function stringAt(value: unknown, path: string): void {
  if (typeof value !== "string") throw new AnalyticsContractError(path);
}

function nullableStringAt(value: unknown, path: string): void {
  if (value !== null) stringAt(value, path);
}

function numberAt(value: unknown, path: string): void {
  if (typeof value !== "number" || !Number.isFinite(value)) throw new AnalyticsContractError(path);
}

function nullableNumberAt(value: unknown, path: string): void {
  if (value !== null) numberAt(value, path);
}

function booleanAt(value: unknown, path: string): void {
  if (typeof value !== "boolean") throw new AnalyticsContractError(path);
}

function arrayAt<T>(value: unknown, path: string, validate: (item: unknown, itemPath: string) => item is T): asserts value is T[] {
  if (!Array.isArray(value)) throw new AnalyticsContractError(path);
  value.forEach((item, index) => {
    if (!validate(item, `${path}[${index}]`)) throw new AnalyticsContractError(`${path}[${index}]`);
  });
}

function stringArrayAt(value: unknown, path: string): void {
  arrayAt(value, path, (item): item is string => typeof item === "string");
}

function countBucketAt(value: unknown, path: string): value is CountBucket {
  const item = objectAt(value, path);
  stringAt(item.period_start, `${path}.period_start`);
  numberAt(item.count, `${path}.count`);
  return true;
}

function durationBucketAt(value: unknown, path: string): value is DurationBucket {
  const item = objectAt(value, path);
  stringAt(item.period_start, `${path}.period_start`);
  nullableNumberAt(item.average_seconds, `${path}.average_seconds`);
  numberAt(item.measured_jobs, `${path}.measured_jobs`);
  return true;
}

function statusCountAt(value: unknown, path: string): value is StatusCount {
  const item = objectAt(value, path);
  stringAt(item.status, `${path}.status`);
  if (!["completed", "active", "failed", "cancelled", "unexpected"].includes(String(item.category))) throw new AnalyticsContractError(`${path}.category`);
  numberAt(item.count, `${path}.count`);
  return true;
}

function breakdownAt(value: unknown, path: string): value is BreakdownItem {
  const item = objectAt(value, path);
  stringAt(item.key, `${path}.key`);
  numberAt(item.count, `${path}.count`);
  return true;
}

function assertBase(value: JsonObject): void {
  if (!["research", "performance", "knowledge_base", "reports_citations"].includes(String(value.tab))) throw new AnalyticsContractError("tab");
  stringAt(value.generated_at, "generated_at");
  nullableStringAt(value.date_from, "date_from");
  nullableStringAt(value.date_before, "date_before");
  stringAt(value.timezone, "timezone");
  nullableStringAt(value.project_id, "project_id");
  nullableStringAt(value.project_name, "project_name");
  stringAt(value.cohort, "cohort");
  const samples = objectAt(value.sample_counts, "sample_counts");
  Object.entries(samples).forEach(([key, count]) => numberAt(count, `sample_counts.${key}`));
  const missing = objectAt(value.missing_data, "missing_data");
  Object.entries(missing).forEach(([key, count]) => numberAt(count, `missing_data.${key}`));
  stringArrayAt(value.unsupported_metrics, "unsupported_metrics");
  stringArrayAt(value.limitations, "limitations");
}

function assertDurationMeasurement(value: unknown, path: string): void {
  const item = objectAt(value, path);
  numberAt(item.measured_jobs, `${path}.measured_jobs`);
  numberAt(item.missing_or_invalid_measurements, `${path}.missing_or_invalid_measurements`);
  nullableNumberAt(item.measurement_coverage, `${path}.measurement_coverage`);
  nullableNumberAt(item.average_seconds, `${path}.average_seconds`);
  nullableNumberAt(item.median_seconds, `${path}.median_seconds`);
  nullableNumberAt(item.minimum_seconds, `${path}.minimum_seconds`);
  nullableNumberAt(item.maximum_seconds, `${path}.maximum_seconds`);
  if (!["day", "week", "month", "year", "decade"].includes(String(item.trend_granularity))) throw new AnalyticsContractError(`${path}.trend_granularity`);
  arrayAt<DurationBucket>(item.trend, `${path}.trend`, durationBucketAt);
}

function assertResearch(value: JsonObject): void {
  ["total_inquiries", "completed", "failed", "cancelled", "active", "terminal", "unexpected_status_count", "completion_timestamp_missing", "project_count_total", "research_inquiries_in_omitted_projects"].forEach((key) => numberAt(value[key], key));
  ["status_distribution_truncated", "projects_truncated"].forEach((key) => booleanAt(value[key], key));
  arrayAt<StatusCount>(value.status_distribution, "status_distribution", statusCountAt);
  arrayAt<StatusCount>(value.unexpected_statuses, "unexpected_statuses", statusCountAt);
  arrayAt<CountBucket>(value.submission_trend, "submission_trend", countBucketAt);
  arrayAt<CountBucket>(value.completion_trend, "completion_trend", countBucketAt);
  ["submission_granularity", "completion_granularity"].forEach((key) => {
    if (!["day", "week", "month", "year", "decade"].includes(String(value[key]))) throw new AnalyticsContractError(key);
  });
  const rates = objectAt(value.rates, "rates");
  ["completion", "failure", "cancellation"].forEach((key) => nullableNumberAt(rates[key], `rates.${key}`));
  numberAt(rates.denominator, "rates.denominator");
  if (rates.unit !== "fraction") throw new AnalyticsContractError("rates.unit");
  arrayAt<ProjectResearchCount>(value.projects, "projects", (entry, path): entry is ProjectResearchCount => {
    const project = objectAt(entry, path);
    stringAt(project.project_id, `${path}.project_id`);
    nullableStringAt(project.project_name, `${path}.project_name`);
    if (project.project_deleted !== null) booleanAt(project.project_deleted, `${path}.project_deleted`);
    booleanAt(project.project_unavailable, `${path}.project_unavailable`);
    numberAt(project.count, `${path}.count`);
    return true;
  });
}

function assertPerformance(value: JsonObject): void {
  numberAt(value.eligible_completed_jobs, "eligible_completed_jobs");
  if (!["all", "mock", "real", "unknown"].includes(String(value.execution_mode_filter))) throw new AnalyticsContractError("execution_mode_filter");
  assertDurationMeasurement(value.end_to_end_completion_time, "end_to_end_completion_time");
  assertDurationMeasurement(value.final_attempt_execution_time, "final_attempt_execution_time");
  arrayAt<ExecutionModeCount>(value.execution_mode_distribution, "execution_mode_distribution", (entry, path): entry is ExecutionModeCount => {
    const item = objectAt(entry, path);
    if (!["mock", "real", "unknown"].includes(String(item.mode))) throw new AnalyticsContractError(`${path}.mode`);
    numberAt(item.eligible_jobs, `${path}.eligible_jobs`);
    numberAt(item.end_to_end_measured_jobs, `${path}.end_to_end_measured_jobs`);
    numberAt(item.final_attempt_measured_jobs, `${path}.final_attempt_measured_jobs`);
    return true;
  });
}

function assertKnowledgeBase(value: JsonObject): void {
  ["total_documents", "indexed_documents", "pending_documents", "processing_documents", "failed_documents", "unexpected_status_count", "total_persisted_chunks", "total_recorded_source_file_bytes", "documents_with_known_file_size", "documents_with_missing_file_size", "current_project_associations", "documents_associated_with_multiple_projects"].forEach((key) => numberAt(value[key], key));
  ["status_distribution_truncated", "format_distribution_truncated"].forEach((key) => booleanAt(value[key], key));
  arrayAt<BreakdownItem>(value.status_distribution, "status_distribution", breakdownAt);
  arrayAt<BreakdownItem>(value.format_distribution, "format_distribution", breakdownAt);
  stringAt(value.shared_document_scope, "shared_document_scope");
}

function assertReportsCitations(value: JsonObject): void {
  ["eligible_completed_jobs", "completed_jobs_missing_completion_timestamp", "jobs_with_report", "jobs_without_report", "total_citations", "local_document_citations", "web_citations", "other_or_unknown_citations", "unique_cited_local_documents"].forEach((key) => numberAt(value[key], key));
  nullableNumberAt(value.report_availability_rate, "report_availability_rate");
  nullableNumberAt(value.average_citations_per_completed_job, "average_citations_per_completed_job");
  booleanAt(value.citation_source_distribution_truncated, "citation_source_distribution_truncated");
  const reports = objectAt(value.report_distribution, "report_distribution");
  ["draft_only", "polished_only", "both", "neither"].forEach((key) => numberAt(reports[key], `report_distribution.${key}`));
  arrayAt<CitationSourceCount>(value.citation_source_distribution, "citation_source_distribution", (entry, path): entry is CitationSourceCount => {
    const item = objectAt(entry, path);
    stringAt(item.source_type, `${path}.source_type`);
    numberAt(item.count, `${path}.count`);
    return true;
  });
}

/** Validate required runtime fields before a tab component can render untrusted JSON. */
export function parseAnalyticsResponse(value: unknown): AnalyticsResponse {
  const response = objectAt(value, "response");
  assertBase(response);
  switch (response.tab) {
    case "research": assertResearch(response); break;
    case "performance": assertPerformance(response); break;
    case "knowledge_base": assertKnowledgeBase(response); break;
    case "reports_citations": assertReportsCitations(response); break;
    default: throw new AnalyticsContractError("tab");
  }
  return response as unknown as AnalyticsResponse;
}

export const analyticsApi = {
  summary: async (workspaceId: string, request: AnalyticsRequest, signal?: AbortSignal): Promise<AnalyticsResponse> => {
    const response = await apiClient<unknown>(`/api/v1/workspaces/${workspaceId}/analytics/summary`, {
      method: "POST",
      body: JSON.stringify(request),
      signal,
    });
    return parseAnalyticsResponse(response);
  },
};
