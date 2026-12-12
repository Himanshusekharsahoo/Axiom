"use client";

import React from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, Clock, Calendar, ExternalLink } from "lucide-react";
import { researchApi } from "@/lib/api/research";
import { projectsApi } from "@/lib/api/projects";
import { workspaceKeys } from "@/lib/query-client";
import { ReportReader } from "@/components/research/ReportReader";
import { Button } from "@/components/ui/Button";
import { Spinner } from "@/components/ui/Spinner";
import { Alert } from "@/components/ui/Alert";
import { formatTopicLabel } from "@/lib/research/topic-label";
import { isActiveResearchJobStatus } from "@/types/research";
import { Breadcrumbs } from "@/components/navigation/Breadcrumbs";
import { ApiError } from "@/types/api";

export default function FullScreenReportPage() {
  const params = useParams();
  const workspaceId = params.workspaceId as string;
  const jobId = params.jobId as string;

  // 1. Fetch research job
  const {
    data: job,
    isLoading: isJobLoading,
    isError: isJobError,
    error: jobError,
    refetch: refetchJob,
  } = useQuery({
    queryKey: workspaceKeys.researchJob(workspaceId, jobId),
    queryFn: () => researchApi.getJob(workspaceId, jobId),
    enabled: !!workspaceId && !!jobId,
    refetchInterval: (query) =>
      isActiveResearchJobStatus(query.state.data?.status) ? 8_000 : false,
  });

  // 2. Fetch associated project metadata
  const { data: project } = useQuery({
    queryKey: workspaceKeys.projectDetail(workspaceId, job?.project_id || ""),
    queryFn: () => projectsApi.getProject(workspaceId, job!.project_id),
    enabled: !!workspaceId && !!job?.project_id,
  });

  const jobAccessWasRejected = jobError instanceof ApiError &&
    (jobError.status === 401 || jobError.status === 403 || jobError.status === 404);

  if (isJobLoading) {
    return (
      <div className="min-h-[70vh] flex flex-col items-center justify-center space-y-3">
        <Spinner size="lg" className="text-indigo-500" />
        <p className="text-xs text-slate-400">Loading research intelligence report...</p>
      </div>
    );
  }

  if (!job || (isJobError && jobAccessWasRejected)) {
    return (
      <div className="max-w-2xl mx-auto py-12">
        <Alert variant="danger" title="Report Not Found">
          <div className="space-y-3">
            <p>{jobError instanceof ApiError && (jobError.status === 401 || jobError.status === 403)
              ? "You do not have access to this research report."
              : jobError instanceof ApiError && jobError.status === 404
                ? "This research report is no longer available in this workspace."
                : "The research report could not be loaded. Check your connection and retry."}</p>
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

  return (
    <div className="max-w-7xl mx-auto space-y-5 pb-16">
      {isJobError && job && !jobAccessWasRejected && (
        <Alert variant="warning" title="Showing the last loaded report data">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span>{jobError instanceof ApiError && (jobError.status === 401 || jobError.status === 403)
              ? "The latest report data could not be refreshed because access is unavailable."
              : "The latest report data could not be refreshed. The content below is the last successfully loaded version."}</span>
            <Button type="button" variant="outline" size="sm" onClick={() => refetchJob()}>Retry</Button>
          </div>
        </Alert>
      )}
      {/* Breadcrumb Navigation & Back Links */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 border-b border-slate-800 pb-3">
        <Breadcrumbs items={[
          { label: "Workspace", href: `/w/${workspaceId}` },
          { label: "All Research", href: `/w/${workspaceId}/research` },
          { label: formatTopicLabel(job.topic), href: `/w/${workspaceId}/research/${jobId}` },
          { label: "Report" },
        ]} />

        <div className="flex items-center space-x-2">
          <Link href={`/w/${workspaceId}/research/${jobId}`}>
            <Button
              variant="ghost"
              size="sm"
              className="text-xs text-slate-400 hover:text-slate-200 flex items-center space-x-1"
            >
              <ArrowLeft className="w-3.5 h-3.5" />
              <span>Back to Job Timeline</span>
            </Button>
          </Link>
        </div>
      </div>

      {/* Main 3-Column Report Reader */}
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
    </div>
  );
}
