"use client";

import { useCallback, useEffect, useMemo, useState, type KeyboardEvent, type ReactNode } from "react";
import { useParams } from "next/navigation";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { BarChart3, CalendarDays, Clock3, RefreshCw } from "lucide-react";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { Spinner } from "@/components/ui/Spinner";
import { Breadcrumbs } from "@/components/navigation/Breadcrumbs";
import { analyticsApi, AnalyticsContractError, parseAnalyticsResponse, type AnalyticsRequest, type AnalyticsResponse, type AnalyticsTab, type BreakdownItem, type CitationSourceCount, type CountBucket, type DurationMeasurement, type KnowledgeBaseAnalyticsResponse, type PerformanceAnalyticsResponse, type ProjectResearchCount, type ResearchAnalyticsResponse, type ReportsCitationsAnalyticsResponse, type StatusCount, type TimeGranularity } from "@/lib/api/analytics";
import { projectsApi } from "@/lib/api/projects";
import { analyticsTimezone, buildAnalyticsRequest, dateRangeInputDefaults, formatBytes, formatDuration, formatPercent, humanize, localDateRange, type AnalyticsDatePreset, type DateRangeSelection } from "@/lib/analytics";
import { workspaceKeys } from "@/lib/query-client";
import type { Project } from "@/types/project";
import { ApiError } from "@/types/api";
import { CountTrendChart, DistributionChart, DurationTrend, HorizontalBreakdown } from "@/components/analytics/AnalyticsCharts";

const TABS: { id: AnalyticsTab; label: string }[] = [
  { id: "research", label: "Research" },
  { id: "performance", label: "Performance" },
  { id: "knowledge_base", label: "Knowledge Base" },
  { id: "reports_citations", label: "Reports & Citations" },
];
const TAB_LABELS: Record<AnalyticsTab, string> = {
  research: "Research", performance: "Performance", knowledge_base: "Knowledge Base", reports_citations: "Reports & Citations",
};
const MODE_OPTIONS = [
  { value: "all", label: "All modes" }, { value: "mock", label: "Mock" },
  { value: "real", label: "Real" }, { value: "unknown", label: "Unknown" },
] as const;

function isUnauthorized(error: unknown): boolean {
  return error instanceof ApiError && [401, 403, 404].includes(error.status);
}

function formatGeneratedAt(value: string): string {
  const date = new Date(value);
  return Number.isFinite(date.getTime())
    ? new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(date)
    : "time unavailable";
}

function MetricCard({ label, value, detail }: { label: string; value: ReactNode; detail?: ReactNode }) {
  return <div className="rounded-lg border axiom-border axiom-bg-elevated p-4">
    <p className="text-xs font-medium axiom-text-muted">{label}</p>
    <p className="mt-2 text-2xl font-semibold tracking-tight tabular-nums axiom-text-primary">{value}</p>
    {detail && <div className="mt-1 text-xs axiom-text-muted">{detail}</div>}
  </div>;
}

function Panel({ title, description, children }: { title: string; description?: string; children: ReactNode }) {
  return <section className="min-w-0 rounded-lg border axiom-border axiom-bg-elevated p-4 sm:p-5" aria-label={title}>
    <div className="mb-4"><h2 className="text-sm font-semibold axiom-text-primary">{title}</h2>{description && <p className="mt-1 text-xs leading-5 axiom-text-muted">{description}</p>}</div>
    {children}
  </section>;
}

function SmallStat({ label, value }: { label: string; value: ReactNode }) {
  return <div className="rounded-md border axiom-border-soft p-3"><p className="text-[11px] axiom-text-muted">{label}</p><p className="mt-1 text-sm font-semibold tabular-nums axiom-text-primary">{value}</p></div>;
}

function AnalyticsNotes({ data }: { data: AnalyticsResponse }) {
  return <div className="space-y-1">
    {data.limitations.map((limitation) => <p key={limitation} className="text-xs leading-5 axiom-text-muted">{limitation}</p>)}
    {data.unsupported_metrics.length > 0 && <p className="text-xs leading-5 axiom-text-muted">Not measured in this view: {data.unsupported_metrics.map(humanize).join(", ")}.</p>}
  </div>;
}

function BarItems({ items }: { items: ProjectResearchCount[] }) {
  return <HorizontalBreakdown items={items.map((item, index) => ({
    label: item.project_name
      ? `${item.project_name}${item.project_deleted ? " (deleted)" : ""}`
      : `Unavailable historical project group ${index + 1}`,
    count: item.count,
  }))} label="Research inquiries by project" />;
}

function StatusItems(items: ReadonlyArray<StatusCount>) {
  return items.map((item) => ({ label: item.category === "unexpected" ? `Other status: ${item.status}` : humanize(item.status), count: item.count }));
}

function CountPanel({ title, buckets, granularity }: { title: string; buckets: CountBucket[]; granularity: TimeGranularity }) {
  return <Panel title={title}>
    <CountTrendChart series={[{ label: title, buckets }]} granularity={granularity} />
  </Panel>;
}

function ResearchTab({ data }: { data: ResearchAnalyticsResponse }) {
  const completion = formatPercent(data.rates.completion);
  const chartItems = StatusItems(data.status_distribution);
  const shownUnexpected = data.status_distribution.filter((item) => item.category === "unexpected").reduce((sum, item) => sum + item.count, 0);
  return <div className="space-y-5">
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-3 2xl:grid-cols-6">
      <MetricCard label="Total inquiries" value={data.total_inquiries.toLocaleString()} />
      <MetricCard label="Completed" value={data.completed.toLocaleString()} />
      <MetricCard label="Active" value={data.active.toLocaleString()} detail="Includes queued, dispatching, running, and cancellation requested" />
      <MetricCard label="Completion rate" value={completion} detail={`Terminal outcomes: ${data.rates.denominator.toLocaleString()}`} />
      <MetricCard label="Failed" value={data.failed.toLocaleString()} />
      <MetricCard label="Cancelled" value={data.cancelled.toLocaleString()} />
    </div>
    <Alert variant="info" title="How this cohort is counted" className="shadow-none">
      Counts use jobs submitted in the selected period and their current status. This is not a history of status transitions. Completion rate uses completed, failed, and cancelled jobs; active jobs are excluded. {data.rates.denominator === 0 && "No terminal outcomes are available, so the rate is N/A."}
    </Alert>
    {data.total_inquiries === 0 && <p role="status" className="text-sm axiom-text-muted">No research jobs were submitted in this period.</p>}
    <div className="grid gap-4 xl:grid-cols-2">
      <CountPanel title="Research submitted" buckets={data.submission_trend} granularity={data.submission_granularity} />
      <CountPanel title="Research completed" buckets={data.completion_trend} granularity={data.completion_granularity} />
    </div>
    <div className="grid gap-4 xl:grid-cols-2">
      <Panel title="Current status distribution" description="Status distribution is based on the submitted-job cohort and reflects current statuses.">
        <DistributionChart items={chartItems} label="Research status distribution" />
        {data.unexpected_status_count > 0 && <p className="mt-3 text-xs axiom-text-warning">{data.unexpected_status_count.toLocaleString()} jobs have an unrecognized status; {shownUnexpected.toLocaleString()} are shown above.</p>}
        {data.status_distribution_truncated && <p className="mt-2 text-xs axiom-text-muted">The status list is truncated; the backend reports the total unexpected-status count separately.</p>}
      </Panel>
      <Panel title="Research by project" description="Counts preserve historical project context, including deleted or unavailable projects.">
        <BarItems items={data.projects} />
        {data.projects_truncated && <p className="mt-3 text-xs axiom-text-muted">Showing a bounded project list. {data.project_count_total.toLocaleString()} projects are in scope; {data.research_inquiries_in_omitted_projects.toLocaleString()} inquiries belong to omitted groups.</p>}
      </Panel>
    </div>
    {data.completion_timestamp_missing > 0 && <p className="text-xs axiom-text-muted">Completion trend excludes {data.completion_timestamp_missing.toLocaleString()} completed jobs without a persisted completion timestamp.</p>}
  </div>;
}

function MeasurementSection({ title, description, data }: { title: string; description: string; data: DurationMeasurement }) {
  return <Panel title={title} description={description}>
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      <SmallStat label="Average" value={formatDuration(data.average_seconds)} />
      <SmallStat label="Median" value={formatDuration(data.median_seconds)} />
      <SmallStat label="Minimum" value={formatDuration(data.minimum_seconds)} />
      <SmallStat label="Maximum" value={formatDuration(data.maximum_seconds)} />
    </div>
    <div className="mt-3 grid grid-cols-2 gap-3 lg:grid-cols-3">
      <SmallStat label="Measured jobs" value={data.measured_jobs.toLocaleString()} />
      <SmallStat label="Missing or invalid" value={data.missing_or_invalid_measurements.toLocaleString()} />
      <SmallStat label="Measurement coverage" value={formatPercent(data.measurement_coverage)} />
    </div>
    <div className="mt-5"><h3 className="mb-2 text-xs font-medium axiom-text-secondary">Average trend · {humanize(data.trend_granularity)}</h3><DurationTrend buckets={data.trend} granularity={data.trend_granularity} measurementLabel={title} /></div>
  </Panel>;
}

function PerformanceTab({ data }: { data: PerformanceAnalyticsResponse }) {
  return <div className="space-y-5">
    <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border axiom-border axiom-bg-elevated p-4">
      <div><p className="text-xs axiom-text-muted">Eligible completed jobs</p><p className="mt-1 text-xl font-semibold tabular-nums axiom-text-primary">{data.eligible_completed_jobs.toLocaleString()}</p></div>
      <p className="max-w-2xl text-xs leading-5 axiom-text-muted">{data.execution_mode_filter === "all" ? "All modes are pooled as descriptive measurements, not production benchmarks." : `Filtered to ${humanize(data.execution_mode_filter)} mode using persisted submission configuration.`}</p>
    </div>
    <div className="grid gap-4 2xl:grid-cols-2">
      <MeasurementSection title="End-to-end completion time" description="Elapsed time from research job creation to completion. It may include dispatch, queue, retry, and execution delays; it is not pure execution or provider latency." data={data.end_to_end_completion_time} />
      <MeasurementSection title="Final-attempt execution time" description="Duration of the matching final completed attempt only. Previous attempts are excluded; this is not cumulative execution time." data={data.final_attempt_execution_time} />
    </div>
    {(data.missing_data.completed_jobs_missing_completion_timestamp ?? 0) > 0 && <Alert variant="warning" title="Some completion times are unavailable" className="shadow-none">{data.missing_data.completed_jobs_missing_completion_timestamp.toLocaleString()} completed jobs lack a completion timestamp and cannot be assigned to the selected completion-date interval.</Alert>}
    <Panel title="Execution-mode distribution" description="Mode is classified from persisted submission configuration. Unknown historical configuration remains unknown.">
      <div className="overflow-x-auto"><table className="w-full min-w-[520px] text-left text-sm">
        <thead className="border-b axiom-border-soft text-xs axiom-text-muted"><tr><th className="py-2 pr-4 font-medium">Mode</th><th className="py-2 pr-4 font-medium">Eligible jobs</th><th className="py-2 pr-4 font-medium">End-to-end measured</th><th className="py-2 font-medium">Final-attempt measured</th></tr></thead>
        <tbody>{data.execution_mode_distribution.map((item) => <tr key={item.mode} className="border-b axiom-border-soft last:border-0"><th scope="row" className="py-2 pr-4 font-medium axiom-text-primary">{humanize(item.mode)}</th><td className="py-2 pr-4 tabular-nums axiom-text-secondary">{item.eligible_jobs}</td><td className="py-2 pr-4 tabular-nums axiom-text-secondary">{item.end_to_end_measured_jobs}</td><td className="py-2 tabular-nums axiom-text-secondary">{item.final_attempt_measured_jobs}</td></tr>)}</tbody>
      </table></div>
    </Panel>
  </div>;
}

function BreakdownPanel({ title, items, truncated, description }: { title: string; items: BreakdownItem[]; truncated: boolean; description?: string }) {
  return <Panel title={title} description={description}>
    <HorizontalBreakdown items={items.map((item) => ({ label: item.key || "Unknown format", count: item.count }))} label={title} />
    {truncated && <p className="mt-3 text-xs axiom-text-muted">This distribution is truncated; aggregate totals remain authoritative.</p>}
  </Panel>;
}

function KnowledgeBaseTab({ data }: { data: KnowledgeBaseAnalyticsResponse }) {
  const metrics = [
    ["Total documents", data.total_documents], ["Indexed", data.indexed_documents],
    ["Pending", data.pending_documents], ["Processing", data.processing_documents],
    ["Failed", data.failed_documents], ["Persisted chunks", data.total_persisted_chunks],
    ["Project associations", data.current_project_associations],
    ["Shared across active projects", data.documents_associated_with_multiple_projects],
  ] as const;
  return <div className="space-y-5">
    <Alert variant="info" title="Current inventory snapshot" className="shadow-none">These values describe the current persisted inventory, not historical totals. Project filtering includes current associations only.</Alert>
    {data.total_documents === 0 && <p role="status" className="text-sm axiom-text-muted">No documents are currently in this inventory scope.</p>}
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">{metrics.map(([label, value]) => <MetricCard key={label} label={label} value={value.toLocaleString()} />)}</div>
    <div className="grid gap-4 xl:grid-cols-2">
      <Panel title="Recorded source-file size" description="Recorded file sizes only; this is not physical disk, database, vector, or infrastructure storage usage.">
        <p className="text-2xl font-semibold tabular-nums axiom-text-primary">{formatBytes(data.total_recorded_source_file_bytes)}</p>
        <div className="mt-3 flex flex-wrap gap-3 text-xs axiom-text-muted"><span>{data.documents_with_known_file_size.toLocaleString()} documents with known size</span><span>{data.documents_with_missing_file_size.toLocaleString()} missing size</span></div>
      </Panel>
      <BreakdownPanel title="Document status" items={data.status_distribution} truncated={data.status_distribution_truncated} description="Indexed documents are not necessarily eligible for every research job." />
      <BreakdownPanel title="File formats" items={data.format_distribution} truncated={data.format_distribution_truncated} />
      <Panel title="Document reuse" description={data.shared_document_scope}>
        <div className="grid grid-cols-2 gap-3"><SmallStat label="Documents" value={data.total_documents.toLocaleString()} /><SmallStat label="Current project associations" value={data.current_project_associations.toLocaleString()} /><SmallStat label="Documents shared across multiple projects" value={data.documents_associated_with_multiple_projects.toLocaleString()} /><SmallStat label="Persisted document chunks" value={data.total_persisted_chunks.toLocaleString()} /></div>
        <p className="mt-3 text-xs axiom-text-muted">Associations, corpus inclusion, retrieved evidence, and citation use are distinct measures.</p>
      </Panel>
    </div>
    {data.unexpected_status_count > 0 && <p className="text-xs axiom-text-warning">{data.unexpected_status_count.toLocaleString()} documents have statuses outside the known categories; their returned status labels are preserved.</p>}
  </div>;
}

const REPORT_LABELS: Record<keyof ReportsCitationsAnalyticsResponse["report_distribution"], string> = {
  draft_only: "Draft only", polished_only: "Polished only", both: "Draft and polished", neither: "Neither",
};

function ReportsCitationsTab({ data }: { data: ReportsCitationsAnalyticsResponse }) {
  const reportItems = (Object.keys(REPORT_LABELS) as (keyof typeof REPORT_LABELS)[]).map((key) => ({
    label: REPORT_LABELS[key],
    count: data.report_distribution[key],
  }));
  const citationItems = data.citation_source_distribution.map((item: CitationSourceCount) => ({
    label: item.source_type === "local_document" ? "Local document" : item.source_type === "web" ? "Web" : `Other: ${item.source_type}`,
    count: item.count,
  }));
  return <div className="space-y-5">
    {data.eligible_completed_jobs === 0 && <p role="status" className="text-sm axiom-text-muted">No completed jobs with an eligible completion timestamp are in this period.</p>}
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      <MetricCard label="Eligible completed jobs" value={data.eligible_completed_jobs.toLocaleString()} />
      <MetricCard label="Jobs with reports" value={data.jobs_with_report.toLocaleString()} />
      <MetricCard label="Jobs without reports" value={data.jobs_without_report.toLocaleString()} />
      <MetricCard label="Report availability" value={formatPercent(data.report_availability_rate)} />
      <MetricCard label="Total citations" value={data.total_citations.toLocaleString()} />
      <MetricCard label="Average citations per completed job" value={data.average_citations_per_completed_job === null ? "N/A" : data.average_citations_per_completed_job.toLocaleString(undefined, { maximumFractionDigits: 1 })} detail="Includes eligible completed jobs with zero recorded citations" />
      <MetricCard label="Unique cited local documents" value={data.unique_cited_local_documents.toLocaleString()} />
      <MetricCard label="Completed jobs missing completion time" value={data.completed_jobs_missing_completion_timestamp.toLocaleString()} />
    </div>
    <div className="grid gap-4 xl:grid-cols-2">
      <Panel title="Report availability" description="Mutually exclusive persisted report-availability categories; availability does not verify artifact downloadability or file integrity.">
        <DistributionChart items={reportItems} label="Report availability distribution" />
      </Panel>
      <Panel title="Citation sources" description="Counts come from persisted citation records for the completed-job cohort. They do not measure citation quality or research accuracy.">
        <HorizontalBreakdown items={citationItems} label="Citation source distribution" />
        {data.citation_source_distribution_truncated && <p className="mt-3 text-xs axiom-text-muted">Citation source categories are truncated; the total and known source totals remain available.</p>}
      </Panel>
    </div>
    <div className="grid grid-cols-3 gap-3"><SmallStat label="Local-document citations" value={data.local_document_citations.toLocaleString()} /><SmallStat label="Web citations" value={data.web_citations.toLocaleString()} /><SmallStat label="Other or unknown citations" value={data.other_or_unknown_citations.toLocaleString()} /></div>
    {data.limitations.map((limitation) => <p key={limitation} className="text-xs leading-5 axiom-text-muted">{limitation}</p>)}
  </div>;
}

function isTabResponse<T extends AnalyticsResponse["tab"]>(data: AnalyticsResponse | undefined, tab: T): data is Extract<AnalyticsResponse, { tab: T }> {
  return data?.tab === tab;
}

export default function AnalyticsPage() {
  const params = useParams();
  const workspaceId = typeof params.workspaceId === "string" ? params.workspaceId : "";
  const queryClient = useQueryClient();
  const [tab, setTab] = useState<AnalyticsTab>("research");
  const [dateSelection, setDateSelection] = useState<DateRangeSelection>({ preset: "30days", customFrom: "", customThrough: "" });
  const [filtersReady, setFiltersReady] = useState(false);
  const [projectId, setProjectId] = useState("");
  const [executionMode, setExecutionMode] = useState<"all" | "mock" | "real" | "unknown">("all");
  const [authorizationBlocked, setAuthorizationBlocked] = useState(false);
  const dateResult = useMemo(() => localDateRange(dateSelection), [dateSelection]);
  const timezone = useMemo(() => analyticsTimezone(), []);
  useEffect(() => {
    setDateSelection({ preset: "30days", ...dateRangeInputDefaults() });
    setFiltersReady(true);
  }, []);
  const projectQuery = useQuery({
    queryKey: workspaceKeys.projects(workspaceId),
    queryFn: () => projectsApi.listProjects(workspaceId),
    enabled: !!workspaceId,
    refetchOnWindowFocus: false,
  });
  const projectSelectionUnlisted = !!projectId && !!projectQuery.data && !projectQuery.data.some((project: Project) => project.id === projectId);
  const kbProjectFilterUnavailable = tab === "knowledge_base" && !!projectId && (projectSelectionUnlisted || projectQuery.isError);
  const request = useMemo<AnalyticsRequest>(() => {
    return buildAnalyticsRequest(tab, projectId, executionMode, dateResult.range, timezone);
  }, [dateResult.range, executionMode, projectId, tab, timezone]);
  const requestInvalid = tab !== "knowledge_base" && (!dateResult.range || !!dateResult.error);
  const analyticsQuery = useQuery({
    queryKey: workspaceKeys.analyticsSummary(workspaceId, request),
    queryFn: ({ signal }) => analyticsApi.summary(workspaceId, request, signal),
    select: parseAnalyticsResponse,
    enabled: !!workspaceId && filtersReady && !requestInvalid && !kbProjectFilterUnavailable && !authorizationBlocked,
    refetchOnWindowFocus: false,
    retry: (failureCount, error: unknown) => {
      if (error instanceof AnalyticsContractError) return false;
      if (isUnauthorized(error)) return false;
      return failureCount < 2;
    },
  });
  const unauthorized = isUnauthorized(analyticsQuery.error) || isUnauthorized(projectQuery.error);

  useEffect(() => {
    setAuthorizationBlocked(false);
  }, [workspaceId]);

  useEffect(() => {
    if (unauthorized && workspaceId) setAuthorizationBlocked(true);
  }, [unauthorized, workspaceId]);

  useEffect(() => {
    if (authorizationBlocked && workspaceId) {
      void (async () => {
        await queryClient.cancelQueries({ queryKey: workspaceKeys.analytics(workspaceId) });
        queryClient.removeQueries({ queryKey: workspaceKeys.analytics(workspaceId) });
      })();
    }
  }, [authorizationBlocked, queryClient, workspaceId]);

  const refresh = useCallback(() => { void analyticsQuery.refetch(); }, [analyticsQuery.refetch]);
  const onTabKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const current = TABS.findIndex((item) => item.id === tab);
    const next = event.key === "Home" ? 0 : event.key === "End" ? TABS.length - 1 : (current + (event.key === "ArrowRight" ? 1 : TABS.length - 1)) % TABS.length;
    setTab(TABS[next].id);
    document.getElementById(`analytics-tab-${TABS[next].id}`)?.focus();
  };

  const generatedAt = analyticsQuery.data?.generated_at;
  const response = analyticsQuery.data;
  const responseMatchesTab = response?.tab === tab;

  return <main className="mx-auto w-full max-w-[1500px] min-w-0 space-y-6 p-4 pb-12 sm:p-6 lg:p-8">
    <header className="space-y-4">
      <Breadcrumbs items={[{ label: "Workspace", href: `/w/${workspaceId}` }, { label: "Analytics" }]} />
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0"><div className="flex items-center gap-2"><BarChart3 className="h-5 w-5 axiom-text-muted" aria-hidden="true" /><h1 className="text-2xl font-semibold tracking-tight axiom-text-primary">Analytics</h1></div><p className="mt-1 text-sm axiom-text-muted">Understand research outcomes, execution measurements, and knowledge usage across your workspace.</p></div>
        <div className="flex flex-wrap items-center gap-3">
          {generatedAt && <span className="inline-flex items-center gap-1.5 text-xs axiom-text-muted"><Clock3 className="h-3.5 w-3.5" aria-hidden="true" />Updated {formatGeneratedAt(generatedAt)}</span>}
          <Button type="button" variant="outline" size="sm" onClick={refresh} disabled={analyticsQuery.isFetching || !responseMatchesTab} aria-label="Refresh Analytics"><RefreshCw className={`mr-2 h-4 w-4 ${analyticsQuery.isFetching ? "animate-spin motion-reduce:animate-none" : ""}`} aria-hidden="true" />Refresh</Button>
        </div>
      </div>
      <div className="grid gap-3 rounded-lg border axiom-border axiom-bg-elevated p-3 sm:grid-cols-2 lg:grid-cols-[minmax(12rem,1fr)_minmax(15rem,1.5fr)_minmax(12rem,1fr)]">
        <label className="flex flex-col gap-1.5 text-xs font-medium axiom-text-secondary">Project
          <select value={unauthorized ? "" : projectId} onChange={(event) => setProjectId(event.target.value)} disabled={unauthorized || (projectQuery.isLoading && !projectQuery.data)} className="h-10 rounded-md border axiom-border axiom-bg-primary px-3 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus">
            <option value="">All projects</option>{!unauthorized && projectQuery.data?.map((project: Project) => <option key={project.id} value={project.id}>{project.name}</option>)}
          </select>
        </label>
        <div className="flex flex-col gap-1.5 text-xs font-medium axiom-text-secondary">
          <span className="flex items-center gap-1.5"><CalendarDays className="h-3.5 w-3.5" aria-hidden="true" />Date range {tab === "knowledge_base" && <span className="font-normal axiom-text-muted">(current snapshot)</span>}</span>
          {tab === "knowledge_base" ? <div className="flex h-10 items-center rounded-md border axiom-border-soft px-3 text-sm axiom-text-muted">Date filters do not apply to current inventory.</div> : <div className="flex flex-wrap gap-2">
            <select aria-label="Date range" value={dateSelection.preset} onChange={(event) => setDateSelection((current) => ({ ...current, preset: event.target.value as AnalyticsDatePreset }))} className="h-10 min-w-36 flex-1 rounded-md border axiom-border axiom-bg-primary px-3 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus">
              <option value="7days">Last 7 days</option><option value="30days">Last 30 days</option><option value="90days">Last 90 days</option><option value="all">All time</option><option value="custom">Custom range</option>
            </select>
            {dateSelection.preset === "custom" && <div className="flex min-w-0 flex-1 flex-wrap gap-2"><label className="sr-only" htmlFor="analytics-date-from">Start date</label><input id="analytics-date-from" type="date" value={dateSelection.customFrom} onChange={(event) => setDateSelection((current) => ({ ...current, customFrom: event.target.value }))} className="h-10 min-w-32 flex-1 rounded-md border axiom-border axiom-bg-primary px-2 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus" /><label className="sr-only" htmlFor="analytics-date-through">End date</label><input id="analytics-date-through" type="date" value={dateSelection.customThrough} onChange={(event) => setDateSelection((current) => ({ ...current, customThrough: event.target.value }))} className="h-10 min-w-32 flex-1 rounded-md border axiom-border axiom-bg-primary px-2 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus" /></div>}
          </div>}
        </div>
        {tab === "performance" ? <label className="flex flex-col gap-1.5 text-xs font-medium axiom-text-secondary">Execution mode
          <select value={executionMode} onChange={(event) => setExecutionMode(event.target.value as typeof executionMode)} className="h-10 rounded-md border axiom-border axiom-bg-primary px-3 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus">{MODE_OPTIONS.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}</select>
        </label> : <div className="hidden lg:block" aria-hidden="true" />}
      </div>
      {projectQuery.isError && <Alert variant="warning" title="Project filter unavailable" className="shadow-none">Projects could not be loaded. Analytics remains workspace-scoped; <button type="button" className="underline underline-offset-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus" onClick={() => void projectQuery.refetch()}>retry the project list</button> before selecting a project.{projectId && !projectQuery.data && <button type="button" className="ml-2 underline underline-offset-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus" onClick={() => setProjectId("")}>Clear selected filter</button>}</Alert>}
      {projectSelectionUnlisted && tab !== "knowledge_base" && <Alert variant="warning" title="Historical project filter" className="shadow-none">This project is not in the current active project list. Analytics will request its workspace-scoped historical records; the server remains authoritative about whether it is accessible. <button type="button" className="ml-1 underline underline-offset-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus" onClick={() => setProjectId("")}>Clear filter</button>.</Alert>}
      {kbProjectFilterUnavailable && <Alert variant="warning" title="Active project required" className="shadow-none">Knowledge Base inventory can be filtered only by a confirmed active project. <button type="button" className="ml-1 underline underline-offset-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus" onClick={() => { setProjectId(""); if (projectQuery.isError) void projectQuery.refetch(); }}>Clear the project filter</button> to view the workspace inventory.</Alert>}
      {requestInvalid && <Alert variant="warning" title="Date range needs attention" className="shadow-none">{dateResult.error ?? "Choose a valid date range."}</Alert>}
      {tab !== "knowledge_base" && dateSelection.preset === "custom" && !requestInvalid && <p className="text-xs axiom-text-muted">Dates use {timezone}; the selected end date is included through local midnight of the following day.</p>}
      {tab === "knowledge_base" && projectId && <p className="text-xs axiom-text-muted">Inventory includes current document associations with this active project only.</p>}
      {projectQuery.isLoading && <p role="status" className="text-xs axiom-text-muted">Loading workspace projects…</p>}
    </header>

    <div role="tablist" aria-label="Analytics categories" aria-orientation="horizontal" className="flex max-w-full gap-1 overflow-x-auto border-b axiom-border-soft">
      {TABS.map((item, index) => <button key={item.id} id={`analytics-tab-${item.id}`} type="button" role="tab" aria-selected={tab === item.id} aria-controls={`analytics-panel-${item.id}`} tabIndex={tab === item.id ? 0 : -1} onClick={() => setTab(item.id)} onKeyDown={onTabKeyDown} className={`min-h-11 shrink-0 border-b-2 px-3 text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus motion-reduce:transition-none ${tab === item.id ? "border-current axiom-text-primary" : "border-transparent axiom-text-muted hover:axiom-text-secondary"}`}>
        <span className="sr-only">{index + 1} of 4: </span>{item.label}
      </button>)}
    </div>

    <div id={`analytics-panel-${tab}`} role="tabpanel" aria-labelledby={`analytics-tab-${tab}`} tabIndex={0} className="min-w-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus">
      {unauthorized ? <Alert variant="danger" title="Analytics unavailable" className="shadow-none">This workspace is unavailable to your account. Refresh the page after confirming workspace access.</Alert>
        : authorizationBlocked ? <Alert variant="danger" title="Analytics unavailable" className="shadow-none">Workspace access is no longer authorized. Cached Analytics results have been cleared.</Alert>
          : kbProjectFilterUnavailable ? null
            : requestInvalid ? null
            : analyticsQuery.isPending ? <div role="status" className="flex min-h-56 items-center justify-center gap-3 text-sm axiom-text-muted"><Spinner size="sm" className="motion-reduce:animate-none" />Loading {TAB_LABELS[tab].toLowerCase()} analytics…</div>
              : analyticsQuery.isError && !responseMatchesTab ? <div className="rounded-lg border axiom-border axiom-bg-elevated p-8 text-center"><p className="text-sm axiom-text-primary">{analyticsQuery.error instanceof AnalyticsContractError ? "Analytics returned data in an unexpected format. No partial results were displayed." : analyticsQuery.error instanceof ApiError && analyticsQuery.error.status >= 500 ? "Analytics could not be loaded right now." : "Analytics request failed."}</p><Button type="button" variant="outline" size="sm" className="mt-3" onClick={refresh}>Retry</Button></div>
        : response && !responseMatchesTab ? <Alert variant="danger" title="Unexpected Analytics response" className="shadow-none">The server returned a response for a different Analytics tab. Refresh this page to try again.</Alert>
          : responseMatchesTab && response ? <div className="space-y-4">
                  {analyticsQuery.isError && <Alert variant="warning" title="Refresh failed" className="shadow-none">Showing the last successful results from {generatedAt ? formatGeneratedAt(generatedAt) : "an earlier request"}. Retry when ready.</Alert>}
                  {tab === "research" && isTabResponse(response, "research") && <ResearchTab data={response} />}
                  {tab === "performance" && isTabResponse(response, "performance") && <PerformanceTab data={response} />}
                  {tab === "knowledge_base" && isTabResponse(response, "knowledge_base") && <KnowledgeBaseTab data={response} />}
                  {tab === "reports_citations" && isTabResponse(response, "reports_citations") && <ReportsCitationsTab data={response} />}
                  <AnalyticsNotes data={response} />
                </div> : null}
    </div>
  </main>;
}
