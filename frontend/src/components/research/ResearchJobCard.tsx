"use client";

import React from "react";
import { ResearchStatusBadge } from "./ResearchStatusBadge";
import { Card, CardHeader, CardTitle, CardContent } from "@/components/ui/Card";
import type { ResearchListingItem } from "@/types/research";
import { ResearchListingActions } from "./ResearchListingActions";

interface ResearchJobCardProps {
  job: ResearchListingItem;
  workspaceId: string;
  canManage: boolean;
  onCancel: (job: ResearchListingItem) => void;
}

export function ResearchJobCard({ job, workspaceId, canManage, onCancel }: ResearchJobCardProps) {
  const engineName = job.engine_family === "native"
    ? "AXIOM Native"
    : job.engine_family === "storm"
      ? "AXIOM Native (legacy STORM)"
      : job.engine_family === "costorm"
        ? "AXIOM Native (legacy Co-STORM)"
        : `Historical engine (${job.engine_type})`;

  return (
    <Card className="flex h-full flex-col border axiom-border axiom-bg-elevated transition-colors hover:axiom-bg-hover">
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="rounded-md border axiom-border-soft axiom-bg-secondary px-2 py-1 text-xs axiom-text-muted">{engineName}</span>
          <ResearchStatusBadge status={job.status} themeScope />
        </div>

        <CardTitle className="mt-3 line-clamp-2 text-base leading-relaxed axiom-text-primary">{job.topic_label}</CardTitle>
      </CardHeader>

      <CardContent className="flex flex-1 flex-col justify-between gap-4">
        {job.status === "failed" && <p className="rounded-md border axiom-border-soft axiom-bg-secondary p-2.5 text-sm axiom-text-muted">Research execution failed. Open details to review the inquiry or start research again.</p>}
        <dl className="grid grid-cols-2 gap-3 border-t axiom-border-soft pt-3 text-xs">
          <div><dt className="axiom-text-muted">Project</dt><dd className="mt-1 truncate axiom-text-primary">{job.project_available ? job.project_name : "Project unavailable"}</dd></div>
          <div><dt className="axiom-text-muted">Submitted</dt><dd className="mt-1 axiom-text-primary">{new Date(job.created_at).toLocaleString()}</dd></div>
          {job.completed_at && <div><dt className="axiom-text-muted">Completed</dt><dd className="mt-1 axiom-text-primary">{new Date(job.completed_at).toLocaleString()}</dd></div>}
          {job.execution_time_seconds !== null && <div><dt className="axiom-text-muted">Duration</dt><dd className="mt-1 axiom-text-primary">{job.execution_time_seconds}s</dd></div>}
        </dl>
        <div className="flex justify-end">
          <ResearchListingActions workspaceId={workspaceId} job={job} canManage={canManage} onCancel={onCancel} />
        </div>
      </CardContent>
    </Card>
  );
}
