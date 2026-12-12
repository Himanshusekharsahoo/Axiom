"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Pencil } from "lucide-react";
import { researchApi } from "@/lib/api/research";
import { artifactsApi } from "@/lib/api/artifacts";
import { projectsApi } from "@/lib/api/projects";
import { workspaceKeys } from "@/lib/query-client";
import { useResearchStream } from "@/lib/sse/use-research-stream";
import { ResearchStatusBadge } from "@/components/research/ResearchStatusBadge";
import { ResearchTimeline } from "@/components/research/ResearchTimeline";
import { ReportReader } from "@/components/research/ReportReader";
import { ArtifactDownloadButton } from "@/components/research/ArtifactDownloadButton";
import { Button } from "@/components/ui/Button";
import { Alert } from "@/components/ui/Alert";
import { ResearchCancellationDialog } from "@/components/research/ResearchCancellationDialog";
import { Spinner } from "@/components/ui/Spinner";
import { formatTopicLabel, MAX_TOPIC_DISPLAY_LABEL_LENGTH } from "@/lib/research/topic-label";
import type { ResearchJobResponse, ResearchArtifact, ResearchJobStatus } from "@/types";
import { ApiError } from "@/types/api";
import { isActiveResearchJobStatus, isTerminalEditableResearchJobStatus } from "@/types/research";
import { Breadcrumbs } from "@/components/navigation/Breadcrumbs";
import { workspacesApi } from "@/lib/api/workspaces";
import { useAuthStore } from "@/lib/auth-store";

type TabType = "timeline" | "report" | "artifacts";

const CHECKPOINT_STAGE_LABELS: Record<string, string> = {
  evidence_ready: "Evidence collection completed",
  knowledge_ready: "Knowledge synthesis completed",
  report_ready: "Report generation completed",
};

function safeResumeError(error: unknown): string {
  if (!(error instanceof ApiError) || error.status === 0) {
    return "The resume request outcome is uncertain. Retry this same request to safely reconcile it.";
  }
  if (error.status === 401) return "Your session needs to be refreshed before resuming research.";
  if (error.status === 403) return "You do not have permission to resume this research job.";
  if (error.status === 404) return "This research job is no longer available in this workspace.";
  if (error.status === 409) return "This job may no longer be eligible to resume. Its current status is being checked.";
  if (error.status === 503) return "Research recovery is temporarily unavailable. Try again later.";
  return "The resume request could not be completed. The job has not been replaced.";
}

function safeJobLoadError(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 401 || error.status === 403) return "You do not have access to this research job.";
    if (error.status === 404) return "This research job is no longer available in this workspace.";
    if (error.status === 0 || error.status >= 500) return "A connection or service problem prevented the latest job state from loading.";
  }
  return "The latest research job state could not be loaded. Retry to refresh it.";
}

function safeCancelError(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 401) return "Your session is no longer authorized. Sign in again, then refresh this research status.";
    if (error.status === 403) return "You do not have permission to cancel this research.";
    if (error.status === 404) return "This research is no longer accessible in the active workspace.";
    if (error.status === 409) return "The job changed before cancellation could be accepted. Its current status has been refreshed.";
    if (error.status === 0 || error.status >= 500) return "The cancellation outcome is uncertain because the service could not confirm the request.";
  }
  return "The cancellation outcome could not be confirmed. Review the refreshed job status before trying again.";
}

export default function ResearchJobDetailPage() {
  const params = useParams();
  const workspaceId = params.workspaceId as string;
  const jobId = params.jobId as string;
  const queryClient = useQueryClient();
  const currentUserId = useAuthStore((state) => state.user?.id);
  const routeIdentityRef = useRef(`${workspaceId}:${jobId}:${currentUserId ?? ""}`);
  routeIdentityRef.current = `${workspaceId}:${jobId}:${currentUserId ?? ""}`;

  const [activeTab, setActiveTab] = useState<TabType>("timeline");
  const [cancelFeedback, setCancelFeedback] = useState<{ scope: string; text: string } | null>(null);
  const [cancelDialogOpen, setCancelDialogOpen] = useState(false);
  const [cancelRefreshing, setCancelRefreshing] = useState(false);
  const cancelInFlightRef = useRef<string | null>(null);
  const cancelTriggerRef = useRef<HTMLButtonElement>(null);
  const [resumeFeedback, setResumeFeedback] = useState<{ scope: string; text: string } | null>(null);
  const resumeAttemptRef = useRef<{ scope: string; key: string } | null>(null);
  const resumePendingScopeRef = useRef<string | null>(null);

  useEffect(() => {
    setCancelDialogOpen(false);
    setCancelRefreshing(false);
    setCancelFeedback(null);
    cancelInFlightRef.current = null;
    setResumeFeedback(null);
  }, [workspaceId, jobId, currentUserId]);

  const membersQuery = useQuery({
    queryKey: workspaceKeys.members(workspaceId),
    queryFn: () => workspacesApi.listMembers(workspaceId),
    enabled: Boolean(workspaceId && currentUserId),
  });
  const currentRole = membersQuery.data?.find((member) => member.user_id === currentUserId)?.role;
  const canManage = !membersQuery.isLoading && !membersQuery.isFetching && !membersQuery.isError && (currentRole === "workspace_admin" || currentRole === "researcher");

  // 1. Fetch current job details from backend REST API
  const {
    data: job,
    isLoading: isJobLoading,
    isFetching: isJobFetching,
    isError: isJobError,
    error: jobError,
    refetch: refetchJob,
  } = useQuery({
    queryKey: workspaceKeys.researchJob(workspaceId, jobId),
    queryFn: () => researchApi.getJob(workspaceId, jobId),
    enabled: !!workspaceId && !!jobId,
    refetchOnMount: "always",
    refetchInterval: (query) => {
      const data = query.state.data;
      if (isActiveResearchJobStatus(data?.status)) return 8000;
      return data?.status === "failed" && data.resume_eligible === true ? 30_000 : false;
    },
  });

  useEffect(() => {
    if (!job) return;
    const scope = `${workspaceId}:${jobId}`;
    if (cancelFeedback && cancelFeedback.scope !== scope) setCancelFeedback(null);
    if (!["queued", "dispatching", "running"].includes(job.status)) {
      setCancelDialogOpen(false);
      setCancelRefreshing(false);
      if (cancelFeedback?.scope === scope) setCancelFeedback(null);
    }
  }, [job, workspaceId, jobId, cancelFeedback]);

  // 2. Fetch project metadata
  const { data: project } = useQuery({
    queryKey: workspaceKeys.projectDetail(workspaceId, job?.project_id || ""),
    queryFn: () => projectsApi.getProject(workspaceId, job!.project_id),
    enabled: !!workspaceId && !!job?.project_id,
  });

  // 3. Fetch artifacts for this job
  const { data: artifacts, isLoading: isArtifactsLoading } = useQuery({
    queryKey: workspaceKeys.artifacts(workspaceId, jobId),
    queryFn: () => artifactsApi.listArtifacts(workspaceId, jobId),
    enabled: !!workspaceId && !!jobId,
  });

  // 4. Connect to live SSE event stream (wait until initial job status resolves)
  const handleTerminalStatus = useCallback(() => {
    // Invalidate job queries to fetch compiled article and final execution time
    queryClient.invalidateQueries({
      queryKey: workspaceKeys.researchJob(workspaceId, jobId),
    });
    queryClient.invalidateQueries({
      queryKey: workspaceKeys.artifacts(workspaceId, jobId),
    });
    queryClient.invalidateQueries({
      queryKey: workspaceKeys.citations(workspaceId, jobId),
    });
    queryClient.invalidateQueries({
      queryKey: workspaceKeys.research(workspaceId),
    });
    queryClient.invalidateQueries({
      queryKey: workspaceKeys.telemetry(workspaceId),
    });
    queryClient.invalidateQueries({ queryKey: workspaceKeys.analytics(workspaceId) });
  }, [queryClient, workspaceId, jobId]);

  const {
    events,
    connectionStatus,
    isHistoryExpired,
    error: streamError,
    reloadStream,
    reconnectStream,
  } = useResearchStream({
    workspaceId,
    jobId,
    initialStatus: job?.status,
    enabled: !!workspaceId && !!jobId && !isJobLoading,
    onTerminalStatus: handleTerminalStatus,
  });

  // 5. Cooperative Cancellation Mutation
  const cancelMutation = useMutation({
    mutationFn: async (variables: { workspaceId: string; jobId: string; userId: string }) => {
      const response = await researchApi.cancelJob(variables.workspaceId, variables.jobId);
      if (response.id !== variables.jobId || response.workspace_id !== variables.workspaceId) {
        throw new Error("Cancellation response did not match the requested research job.");
      }
      return response;
    },
    onSuccess: async (updatedJob: ResearchJobResponse, variables) => {
      if (routeIdentityRef.current !== `${variables.workspaceId}:${variables.jobId}:${variables.userId}`) return;
      queryClient.setQueryData(
        workspaceKeys.researchJob(variables.workspaceId, variables.jobId),
        updatedJob
      );
      setCancelFeedback(null);
      setCancelDialogOpen(false);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: workspaceKeys.research(variables.workspaceId) }),
        queryClient.invalidateQueries({ queryKey: workspaceKeys.telemetry(variables.workspaceId) }),
        queryClient.invalidateQueries({ queryKey: workspaceKeys.analytics(variables.workspaceId) }),
      ]);
    },
    onError: async (error, variables) => {
      if (routeIdentityRef.current !== `${variables.workspaceId}:${variables.jobId}:${variables.userId}`) return;
      setCancelRefreshing(true);
      setCancelFeedback({
        scope: `${variables.workspaceId}:${variables.jobId}`,
        text: "Refreshing the authoritative research status…",
      });
      const result = await refetchJob();
      if (routeIdentityRef.current !== `${variables.workspaceId}:${variables.jobId}:${variables.userId}`) return;
      setCancelRefreshing(false);
      const current = result.isError ? undefined : result.data;
      if (current && !["queued", "dispatching", "running"].includes(current.status)) setCancelDialogOpen(false);
      if (!current || ["queued", "dispatching", "running"].includes(current.status)) {
        setCancelFeedback({
          scope: `${variables.workspaceId}:${variables.jobId}`,
          text: `${safeCancelError(error)}${current ? " Current status remains active; review it before trying again." : ""}`,
        });
      } else {
        setCancelFeedback(null);
      }
    },
    onSettled: (_data, _error, variables) => {
      const operation = `${variables.workspaceId}:${variables.userId}:${variables.jobId}`;
      if (cancelInFlightRef.current === operation) cancelInFlightRef.current = null;
    },
  });

  const resumeMutation = useMutation({
    mutationFn: async (variables: { workspaceId: string; jobId: string; idempotencyKey: string }) => {
      const result = await researchApi.resumeJob(
        variables.workspaceId,
        variables.jobId,
        variables.idempotencyKey
      );
      const validStatuses: ResearchJobStatus[] = [
        "queued", "dispatching", "running", "cancel_requested", "cancelled", "completed", "failed",
      ];
      if (
        !result.accepted ||
        result.job_id !== variables.jobId ||
        result.workspace_id !== variables.workspaceId ||
        !validStatuses.includes(result.status)
      ) {
        throw new Error("Resume acceptance could not be confirmed.");
      }
      return result;
    },
    onSuccess: (result, variables) => {
      queryClient.setQueryData<ResearchJobResponse>(
        workspaceKeys.researchJob(variables.workspaceId, variables.jobId),
        (previous) => previous && previous.id === variables.jobId && previous.workspace_id === variables.workspaceId
          ? {
              ...previous,
              status: result.status,
              error_message: null,
              execution_time_seconds: null,
              resume_eligible: false,
              resume_unavailable_reason: null,
              resume_checkpoint_stage: null,
              resume_checkpoint_created_at: null,
            }
          : previous
      );
      queryClient.invalidateQueries({ queryKey: workspaceKeys.research(variables.workspaceId) });
      queryClient.invalidateQueries({ queryKey: workspaceKeys.telemetryJobs(variables.workspaceId) });
      setResumeFeedback({
        scope: `${variables.workspaceId}:${variables.jobId}`,
        text: "Resume request accepted. Research will continue from the saved checkpoint when execution begins.",
      });
      if (resumeAttemptRef.current?.scope === `${variables.workspaceId}:${variables.jobId}`) {
        resumeAttemptRef.current = null;
      }
    },
    onError: (error, variables) => {
      queryClient.invalidateQueries({
        queryKey: workspaceKeys.research(variables.workspaceId),
      });
      setResumeFeedback({
        scope: `${variables.workspaceId}:${variables.jobId}`,
        text: safeResumeError(error),
      });
    },
    onSettled: (_data, _error, variables) => {
      const scope = `${variables.workspaceId}:${variables.jobId}`;
      if (resumePendingScopeRef.current === scope) resumePendingScopeRef.current = null;
    },
  });

  const handleResumeClick = () => {
    const scope = `${workspaceId}:${jobId}`;
    if (
      resumePendingScopeRef.current === scope || !job || job.id !== jobId || job.workspace_id !== workspaceId ||
      isJobFetching || job.status !== "failed" || job.resume_eligible !== true || job.engine_type !== "native"
    ) return;
    let attempt = resumeAttemptRef.current;
    if (!attempt || attempt.scope !== scope) {
      attempt = { scope, key: crypto.randomUUID() };
      resumeAttemptRef.current = attempt;
    }
    resumePendingScopeRef.current = scope;
    setResumeFeedback(null);
    resumeMutation.mutate({ workspaceId, jobId, idempotencyKey: attempt.key });
  };

  const handleCancelClick = () => {
    if (!canManage || !currentUserId || isJobFetching || !job || !["queued", "dispatching", "running"].includes(job.status)) return;
    setCancelFeedback(null);
    setCancelRefreshing(false);
    setCancelDialogOpen(true);
  };

  if (isJobLoading) {
    return (
      <div className="min-h-[60vh] flex flex-col items-center justify-center space-y-3">
        <Spinner size="lg" className="axiom-text-accent" />
        <p className="text-xs axiom-text-muted">Loading research job...</p>
      </div>
    );
  }

  const jobAccessWasRejected = jobError instanceof ApiError &&
    (jobError.status === 401 || jobError.status === 403 || jobError.status === 404);

  if (!job || (isJobError && jobAccessWasRejected)) {
    return (
      <div className="max-w-2xl mx-auto py-12">
        <Alert variant="danger" title="Unable to find research job">
          <div className="space-y-3">
            <p>{safeJobLoadError(jobError)}</p>
            <Button type="button" variant="outline" size="sm" onClick={() => refetchJob()}>Retry</Button>
          </div>
        </Alert>
        <div className="mt-4">
          <Link href={`/w/${workspaceId}/research`}>
            <Button variant="outline" size="sm">
              &larr; Back to All Research
            </Button>
          </Link>
        </div>
      </div>
    );
  }

  const resumePendingForJob = resumeMutation.isPending &&
    resumeMutation.variables?.workspaceId === workspaceId && resumeMutation.variables?.jobId === jobId;
  const isCancelable = canManage && !membersQuery.isLoading && ["queued", "dispatching", "running"].includes(job.status);
  const canEditResearch = canManage && !membersQuery.isLoading && isTerminalEditableResearchJobStatus(job.status);
  const resumeEligible = !isJobFetching && job.status === "failed" && job.engine_type === "native" && job.resume_eligible === true;
  const canResumeResearch = canManage && !membersQuery.isLoading && resumeEligible;
  const feedbackScope = `${workspaceId}:${jobId}`;
  const cancelPendingForJob = cancelMutation.isPending &&
    cancelMutation.variables?.workspaceId === workspaceId && cancelMutation.variables?.jobId === jobId && cancelMutation.variables?.userId === currentUserId;

  return (
    <div className="space-y-6">
      {isJobError && job && !jobAccessWasRejected && (
        <Alert variant="warning" title="Showing the last loaded job state">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span>{safeJobLoadError(jobError)}</span>
            <Button type="button" variant="outline" size="sm" onClick={() => refetchJob()}>Retry</Button>
          </div>
        </Alert>
      )}
      {/* Breadcrumb Navigation */}
      <Breadcrumbs items={[
        { label: "Workspace", href: `/w/${workspaceId}` },
        { label: "All Research", href: `/w/${workspaceId}/research` },
        { label: formatTopicLabel(job.topic) },
        { label: "Execution" },
      ]} />

      {/* Header Card */}
      <div className="rounded-xl border axiom-border axiom-bg-elevated p-6 shadow-lg">
        <div className="flex flex-col md:flex-row md:items-start justify-between gap-4">
          <div className="space-y-2 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <ResearchStatusBadge status={job.status} themeScope />
              <span className="text-[10px] font-mono px-2 py-0.5 rounded axiom-bg-secondary axiom-text-secondary border axiom-border-soft">
                {job.engine_type === "native"
                  ? "AXIOM Native"
                  : job.engine_type === "storm"
                  ? "AXIOM Native (legacy STORM)"
                  : job.engine_type === "costorm"
                  ? "AXIOM Native (legacy Co-STORM)"
                  : (job.engine_type as string).toUpperCase()}
              </span>
              {project && (
                <span className="text-xs axiom-text-muted">
                  Project: <strong className="axiom-text-primary">{project.name}</strong>
                </span>
              )}
            </div>

            <h1 className="text-2xl font-bold tracking-tight axiom-text-primary">
              {formatTopicLabel(job.topic)}
            </h1>
            {job.topic.trim().length > MAX_TOPIC_DISPLAY_LABEL_LENGTH && (
              <details className="text-xs axiom-text-muted">
                <summary className="cursor-pointer hover:axiom-text-primary select-none">
                  View full research brief ({job.topic.length.toLocaleString()} characters)
                </summary>
                <div className="mt-2 max-h-48 overflow-y-auto rounded-lg border axiom-border-soft axiom-bg-secondary p-3 text-xs axiom-text-secondary whitespace-pre-wrap break-words">
                  {job.topic}
                </div>
              </details>
            )}

            <div className="flex flex-wrap items-center gap-4 text-xs axiom-text-muted pt-1">
              <span>Submitted: {new Date(job.created_at).toLocaleString()}</span>
              {job.execution_time_seconds !== null && (
                <span>&bull; Duration: {job.execution_time_seconds}s</span>
              )}
              <span className="font-mono axiom-text-muted-soft">
                ID: {job.id.slice(0, 8)}...
              </span>
            </div>
          </div>

          {/* Action buttons */}
          <div className="flex flex-wrap items-center gap-2 self-start md:self-center">
            {isCancelable && (
              <Button
                ref={cancelTriggerRef}
                variant="mutedDanger"
                size="sm"
                onClick={handleCancelClick}
                isLoading={cancelPendingForJob}
                disabled={cancelPendingForJob}
                className="text-xs"
              >
                Cancel research
              </Button>
            )}

            {canEditResearch && (
              <Link href={`/w/${workspaceId}/research/new?prefillJobId=${encodeURIComponent(job.id)}`}>
                <Button variant={canResumeResearch ? "neutralSecondary" : "neutralPrimary"} size="sm" className="text-xs">
                  <Pencil className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
                  Edit research
                </Button>
              </Link>
            )}

            {canResumeResearch && (
              <Button
                type="button"
                variant="neutralPrimary"
                size="sm"
                onClick={handleResumeClick}
                isLoading={resumePendingForJob}
                disabled={resumePendingForJob}
                aria-label="Resume research from the saved checkpoint"
                className="text-xs"
              >
                {resumePendingForJob ? "Resuming research…" : "Resume research"}
              </Button>
            )}

            {job.status === "completed" && (job.polished_article || job.draft_article) && (
              <Link href={`/w/${workspaceId}/research/${job.id}/report`}>
                <Button size="sm" variant="neutralPrimary" className="text-xs" aria-label="View completed research report">
                  View report
                </Button>
              </Link>
            )}
          </div>
        </div>

        {job.status === "cancelled" && <section role="status" className="mt-5 rounded-lg border axiom-border-soft axiom-bg-secondary p-4">
          <h2 className="text-sm font-semibold axiom-text-primary">Research cancelled</h2>
          <p className="mt-1 text-sm axiom-text-secondary">This research was stopped before completion. Your research history and existing saved data have been preserved.</p>
          <p className="mt-2 text-xs axiom-text-muted">No completed report is available.</p>
          <Link href={`/w/${workspaceId}/research`} className="mt-3 inline-flex text-sm font-medium underline underline-offset-4 axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus">Back to research</Link>
        </section>}

        {job.status === "failed" && resumeEligible && (
          <section className="mt-5 rounded-lg border axiom-border-warning axiom-bg-warning p-4" aria-labelledby="resume-heading">
            <h2 id="resume-heading" className="text-sm font-semibold axiom-text-warning">Research interrupted</h2>
            <p className="mt-1 text-xs axiom-text-secondary">A saved checkpoint is available. Resolve the underlying issue before continuing your research.</p>
            {job.resume_checkpoint_stage && CHECKPOINT_STAGE_LABELS[job.resume_checkpoint_stage] && (
              <p className="mt-2 text-xs axiom-text-warning">Last saved stage: {CHECKPOINT_STAGE_LABELS[job.resume_checkpoint_stage]}</p>
            )}
            {job.resume_checkpoint_created_at && Number.isFinite(Date.parse(job.resume_checkpoint_created_at)) && (
              <p className="mt-1 text-xs axiom-text-muted">Saved {new Date(job.resume_checkpoint_created_at).toLocaleString()}</p>
            )}
          </section>
        )}

        {job.status === "failed" && job.resume_eligible === false && job.resume_unavailable_reason && (
          <p className="mt-4 text-xs axiom-text-muted">
            {job.resume_unavailable_reason === "recovery_disabled" || job.resume_unavailable_reason === "recovery_not_ready"
              ? "Resume research is currently unavailable. You can start a new research request instead."
              : "This research cannot continue from a saved checkpoint. You can start a new research request instead."}
          </p>
        )}

        {resumeFeedback?.scope === feedbackScope && (
          <div role="status" aria-live="polite" className={`mt-4 rounded border p-3 text-xs ${resumeFeedback.text.includes("could not") || resumeFeedback.text.includes("uncertain") || resumeFeedback.text.includes("no longer") ? "axiom-border-warning axiom-bg-warning axiom-text-warning" : "border-zinc-700 bg-zinc-900 text-zinc-200"}`}>
            {resumeFeedback.text}
          </div>
        )}

        {cancelFeedback?.scope === feedbackScope && (
          <div className="mt-4 p-2.5 rounded axiom-bg-warning border axiom-border-warning text-xs axiom-text-warning">
            {cancelFeedback.text}
          </div>
        )}

        {job.status === "failed" && job.error_message && (
          <div className="mt-4 p-3 rounded axiom-bg-error border axiom-border-error text-xs axiom-text-error font-mono">
            Research could not be completed. Review the available recovery actions or start a new request.
          </div>
        )}
      </div>

      {/* Navigation Tabs */}
      <div className="flex border-b axiom-border space-x-6 text-sm font-medium">
        <button
          type="button"
          onClick={() => setActiveTab("timeline")}
          className={`pb-3 border-b-2 transition-colors flex items-center space-x-1.5 ${
            activeTab === "timeline"
              ? "axiom-border-interactive axiom-text-accent"
              : "border-transparent axiom-text-muted hover:axiom-text-primary"
          }`}
        >
          <span>Live Timeline</span>
          <span className="text-xs font-mono px-1.5 py-0.2 rounded-full axiom-bg-secondary">
            {events.length}
          </span>
        </button>

        <button
          type="button"
          onClick={() => setActiveTab("report")}
          className={`pb-3 border-b-2 transition-colors flex items-center space-x-1.5 ${
            activeTab === "report"
              ? "axiom-border-interactive axiom-text-accent"
              : "border-transparent axiom-text-muted hover:axiom-text-primary"
          }`}
        >
          <span>Compiled Report</span>
          {job.polished_article && (
            <span className="w-2 h-2 rounded-full bg-emerald-400" />
          )}
        </button>

        <button
          type="button"
          onClick={() => setActiveTab("artifacts")}
          className={`pb-3 border-b-2 transition-colors flex items-center space-x-1.5 ${
            activeTab === "artifacts"
              ? "axiom-border-interactive axiom-text-accent"
              : "border-transparent axiom-text-muted hover:axiom-text-primary"
          }`}
        >
          <span>Artifacts &amp; Downloads</span>
          {artifacts && artifacts.length > 0 && (
            <span className="text-xs font-mono px-1.5 py-0.2 rounded-full axiom-bg-secondary">
              {artifacts.length}
            </span>
          )}
        </button>
      </div>

      {/* Tab Panels */}
      {activeTab === "timeline" && (
        <div className="axiom-bg-elevated rounded-xl border axiom-border p-6">
          <ResearchTimeline
            events={events}
            connectionStatus={connectionStatus}
            isHistoryExpired={isHistoryExpired}
            error={streamError}
            jobStatus={job.status}
            onReloadStream={reloadStream}
            onReconnect={reconnectStream}
          />
        </div>
      )}

      {activeTab === "report" && (
        <ReportReader
          polishedArticle={job.polished_article}
          draftArticle={job.draft_article}
          topic={job.topic}
          engineType={job.engine_type}
          job={job}
          projectName={project?.name}
          workspaceId={workspaceId}
          completedAt={job.updated_at}
        />
      )}

      {activeTab === "artifacts" && (
        <div className="axiom-bg-elevated rounded-xl border axiom-border p-6 space-y-4">
          <div>
            <h3 className="text-base font-bold axiom-text-primary">
              Compiled Research Artifacts
            </h3>
            <p className="text-xs axiom-text-muted mt-0.5">
              Download compiled Markdown reports, bibliographies, and dataset snapshots compiled by the research worker.
            </p>
          </div>

          {isArtifactsLoading && (
            <div className="flex justify-center py-8">
              <Spinner size="md" />
            </div>
          )}

          {!isArtifactsLoading && artifacts && artifacts.length === 0 && (
            <div className="p-8 text-center text-xs axiom-text-muted border axiom-border-soft rounded-lg">
              {job.status === "cancelled" ? "No completed artifact files are available for this cancelled research. Existing saved history remains preserved." : "No durable artifact files registered yet. Artifacts are compiled upon successful research completion."}
            </div>
          )}

          {!isArtifactsLoading && artifacts && artifacts.length > 0 && (
            <div className="divide-y axiom-border-soft border axiom-border rounded-lg overflow-hidden">
              {artifacts.map((art: ResearchArtifact) => (
                <div
                  key={art.id}
                  className="p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3 axiom-bg-secondary hover:axiom-bg-hover transition-colors"
                >
                  <div>
                    <div className="flex items-center space-x-2">
                      <span className="font-semibold axiom-text-primary text-sm">
                        {art.file_name}
                      </span>
                      <span className="text-[10px] uppercase font-mono px-1.5 py-0.2 rounded axiom-bg-secondary axiom-text-muted">
                        {art.artifact_type}
                      </span>
                    </div>
                    <div className="text-[11px] axiom-text-muted-soft mt-1">
                      Type: {art.content_type || "text/markdown"} &bull; Created:{" "}
                      {art.created_at ? new Date(art.created_at).toLocaleDateString() : "N/A"}
                    </div>
                  </div>

                  <ArtifactDownloadButton
                    workspaceId={workspaceId}
                    jobId={jobId}
                    artifactId={art.id}
                    fileName={art.file_name}
                    fileSizeBytes={art.file_size_bytes}
                  />
                </div>
              ))}
            </div>
          )}
        </div>
      )}
      {cancelDialogOpen && <ResearchCancellationDialog
        job={job}
        pending={cancelPendingForJob}
        refreshing={cancelRefreshing}
        canConfirm={!isJobFetching && !isJobError && canManage}
        fallbackFocusRef={cancelTriggerRef}
        error={cancelFeedback?.scope === feedbackScope && cancelFeedback.text.includes("not confirmed") ? cancelFeedback.text : null}
        onClose={() => { if (!cancelPendingForJob && !cancelRefreshing) setCancelDialogOpen(false); }}
        onConfirm={() => {
          if (!canManage || !currentUserId || cancelInFlightRef.current || isJobFetching || !["queued", "dispatching", "running"].includes(job.status)) return;
          cancelInFlightRef.current = `${workspaceId}:${currentUserId}:${jobId}`;
          cancelMutation.mutate({ workspaceId, jobId, userId: currentUserId });
        }}
      />}
    </div>
  );
}
