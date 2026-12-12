"use client";

import React from "react";
import Link from "next/link";
import { Activity, ArrowRight, ExternalLink } from "lucide-react";
import { ResearchStatusBadge } from "@/components/research/ResearchStatusBadge";
import type { ResearchJobResponse } from "@/types/research";
import { formatTopicLabel } from "@/lib/research/topic-label";
import type { Project } from "@/types/project";

interface RecentActivitySectionProps {
  workspaceId: string;
  jobs?: ResearchJobResponse[];
  projects?: Project[];
  isLoading?: boolean;
}

export function RecentActivitySection({
  workspaceId,
  jobs = [],
  projects = [],
  isLoading = false,
}: RecentActivitySectionProps) {
  const projectMap = React.useMemo(() => {
    const map = new Map<string, string>();
    projects.forEach((p) => map.set(p.id, p.name));
    return map;
  }, [projects]);

  // Display top 6 most recent inquiries
  const recentJobs = jobs.slice(0, 6);

  return (
    <section id="activity" className="space-y-3">
      <div className="flex items-center justify-between">
        <div className="flex items-center space-x-2">
          <Activity className="h-4 w-4 axiom-text-muted" />
          <h2 className="text-sm sm:text-base font-bold axiom-text-primary">
            Recent Research Activity
          </h2>
        </div>

        <Link
          href={`/w/${workspaceId}/research`}
          className="text-xs axiom-text-muted hover:axiom-text-primary transition-colors flex items-center space-x-1 font-mono"
        >
          <span>View all history</span>
          <ArrowRight className="h-3 w-3" />
        </Link>
      </div>

      <div className="rounded-xl border axiom-border axiom-bg-elevated shadow-sm overflow-hidden">
        {isLoading && (
          <div className="divide-y axiom-divide">
            {[1, 2, 3].map((i) => (
              <div key={i} className="p-4 animate-pulse space-y-2">
                <div className="h-4 w-1/3 axiom-bg-secondary rounded" />
                <div className="h-3 w-1/4 axiom-bg-secondary-60 rounded" />
              </div>
            ))}
          </div>
        )}

        {!isLoading && recentJobs.length === 0 && (
          <div className="p-8 text-center text-xs axiom-text-muted">
            <p>No research inquiries recorded yet in this workspace.</p>
            <Link
              href={`/w/${workspaceId}/research/new`}
              className="mt-2 inline-block axiom-text-primary hover:axiom-text-accent underline font-medium transition-colors"
            >
              Start your first inquiry &rarr;
            </Link>
          </div>
        )}

        {!isLoading && recentJobs.length > 0 && (
          <div className="divide-y axiom-divide">
            {recentJobs.map((job) => {
              const projectName = projectMap.get(job.project_id) || "Default Project";
              const detailUrl = `/w/${workspaceId}/research/${job.id}`;

              return (
                <div
                  key={job.id}
                  className="p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3 hover:axiom-bg-secondary-50 transition-colors"
                >
                  <div className="min-w-0 flex-1 space-y-1.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-[10px] uppercase font-mono px-1.5 py-0.5 rounded axiom-bg-secondary axiom-text-muted border axiom-border-soft">
                        {job.engine_type.toUpperCase()}
                      </span>
                      <span className="text-xs axiom-text-muted truncate max-w-[180px]">
                        {projectName}
                      </span>
                      <ResearchStatusBadge status={job.status} themeScope />
                    </div>

                    <Link
                      href={detailUrl}
                      className="text-sm font-semibold axiom-text-primary hover:axiom-text-accent transition-colors block truncate"
                    >
                      {formatTopicLabel(job.topic)}
                    </Link>

                    <div className="flex items-center space-x-3 text-[11px] axiom-text-muted font-mono">
                      <span>{new Date(job.created_at).toLocaleString()}</span>
                      {job.execution_time_seconds !== null && (
                        <span>&bull; {job.execution_time_seconds}s</span>
                      )}
                    </div>
                  </div>

                  <div className="flex items-center space-x-2 self-start sm:self-center">
                    <Link
                      href={detailUrl}
                      className="rounded-lg border axiom-border axiom-bg-secondary px-2.5 py-1 text-xs axiom-text-muted hover:axiom-text-primary hover:axiom-bg-active transition-colors inline-flex items-center space-x-1.5 font-mono"
                    >
                      <span>{job.polished_article ? "Read Report" : "Timeline"}</span>
                      <ExternalLink className="h-3 w-3" />
                    </Link>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </section>
  );
}
