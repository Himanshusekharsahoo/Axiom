"use client";

import React, { useMemo } from "react";
import { BarChart3, Info } from "lucide-react";
import type { ResearchJobResponse } from "@/types/research";
import type { Project } from "@/types/project";
import { isActiveResearchJobStatus } from "@/types/research";

interface ResearchAnalyticsSectionProps {
  jobs?: ResearchJobResponse[];
  projects?: Project[];
  isLoading?: boolean;
}

export function ResearchAnalyticsSection({
  jobs = [],
  projects = [],
  isLoading = false,
}: ResearchAnalyticsSectionProps) {
  // 1. Completion Rate Calculation
  const completionStats = useMemo(() => {
    if (jobs.length === 0) return { rate: 0, completed: 0, failed: 0, active: 0, total: 0 };
    const total = jobs.length;
    const completed = jobs.filter((j) => j.status === "completed").length;
    const failed = jobs.filter((j) => j.status === "failed" || j.status === "cancelled").length;
    const active = jobs.filter((j) => isActiveResearchJobStatus(j.status)).length;
    const rate = Math.round((completed / total) * 100);
    return { rate, completed, failed, active, total };
  }, [jobs]);

  // 2. Engine distribution for the jobs supplied by the dashboard (latest 100).
  const engineDistribution = useMemo(() => {
    const counts = new Map<string, { label: string; color: string; count: number }>();
    jobs.forEach((job) => {
      const rawEngine = typeof job.engine_type === "string" ? job.engine_type.trim() : "";
      const normalized = rawEngine.toLowerCase();
      let key = normalized;
      let label = rawEngine || "Unknown engine (missing identifier)";
      let color = "axiom-chart-unknown";

      if (normalized === "native") {
        key = "native";
        label = "AXIOM Native";
        color = "axiom-chart-native";
      } else if (normalized === "storm") {
        key = "storm";
        label = "STORM — Legacy";
        color = "axiom-chart-legacy";
      } else if (normalized === "costorm" || normalized === "co_storm") {
        key = "costorm";
        label = "Co-STORM — Legacy";
        color = "axiom-chart-legacy-muted";
      } else {
        key = `unknown:${normalized || "missing"}`;
        label = normalized ? `Unknown engine (${rawEngine.slice(0, 40)})` : "Unknown engine (missing identifier)";
      }

      const existing = counts.get(key);
      counts.set(key, { label, color, count: (existing?.count ?? 0) + 1 });
    });

    return Array.from(counts.entries())
      .map(([key, item]) => ({
        key,
        ...item,
        percentage: jobs.length > 0 ? (item.count / jobs.length) * 100 : 0,
      }))
      .sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
  }, [jobs]);

  // 3. Project Distribution (preserved for data parity)
  const projectDistribution = useMemo(() => {
    const counts = new Map<string, number>();
    jobs.forEach((j) => {
      counts.set(j.project_id, (counts.get(j.project_id) || 0) + 1);
    });

    const projectNames = new Map<string, string>();
    projects.forEach((p) => projectNames.set(p.id, p.name));

    return Array.from(counts.entries())
      .map(([projId, count]) => ({
        id: projId,
        name: projectNames.get(projId) || "Other Project",
        count,
        pct: jobs.length > 0 ? Math.round((count / jobs.length) * 100) : 0,
      }))
      .sort((a, b) => b.count - a.count)
      .slice(0, 5);
  }, [jobs, projects]);

  // 4. Research Activity by Date (Last 7 active days present in data)
  const activityTimeline = useMemo(() => {
    if (jobs.length === 0) return [];

    const dayCounts = new Map<string, number>();
    jobs.forEach((j) => {
      const day = new Date(j.created_at).toISOString().split("T")[0];
      dayCounts.set(day, (dayCounts.get(day) || 0) + 1);
    });

    const sortedDays = Array.from(dayCounts.entries())
      .sort((a, b) => a[0].localeCompare(b[0]))
      .slice(-7);

    const maxCount = Math.max(...sortedDays.map((d) => d[1]), 1);

    return sortedDays.map(([date, count]) => ({
      date: new Date(date).toLocaleDateString(undefined, { month: "short", day: "numeric" }),
      count,
      heightPct: Math.round((count / maxCount) * 100),
    }));
  }, [jobs]);

  return (
    <section id="analytics" className="space-y-4">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
        <div className="flex items-center space-x-2">
          <BarChart3 className="h-4 w-4 axiom-text-muted" />
          <h2 className="text-sm sm:text-base font-bold axiom-text-primary">
            Research Analytics
          </h2>
        </div>

        {/* Data Scope Transparency */}
        <div className="flex items-center space-x-1.5 text-[11px] axiom-text-muted font-mono">
          <Info className="h-3 w-3 axiom-text-muted-60 shrink-0" />
          <span>
            {jobs.length >= 100
              ? "Based on the latest 100 research jobs"
              : `Based on available workspace inquiries (${jobs.length} jobs)`}
          </span>
        </div>
      </div>

      {isLoading ? (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
          {[1, 2].map((i) => (
            <div
              key={i}
              className="h-36 rounded-xl border axiom-border axiom-bg-elevated p-4 animate-pulse space-y-3"
            >
              <div className="h-3 w-1/3 axiom-bg-secondary rounded" />
              <div className="h-8 w-1/2 axiom-bg-secondary rounded" />
              <div className="h-1.5 w-full axiom-bg-secondary rounded" />
            </div>
          ))}
          <div className="h-36 rounded-xl border axiom-border axiom-bg-elevated p-4 animate-pulse space-y-3 md:col-span-2">
            <div className="h-3 w-1/4 axiom-bg-secondary rounded" />
            <div className="h-20 w-full axiom-bg-secondary-50 rounded" />
          </div>
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
          {/* Widget 1: Completion Rate */}
          <div className="rounded-xl border axiom-border axiom-bg-elevated p-4 sm:p-5 shadow-sm space-y-3">
            <div className="flex items-center justify-between">
              <span className="text-xs font-medium axiom-text-muted">Completion Rate</span>
              <span className="text-[10px] font-mono px-1.5 py-0.5 rounded axiom-bg-secondary axiom-text-primary border axiom-border-soft">
                {completionStats.rate}%
              </span>
            </div>

            <div className="text-2xl font-bold axiom-text-primary font-mono tracking-tight">
              {completionStats.rate}%
            </div>

            {/* Progress Bar */}
            <div className="w-full axiom-bg-secondary rounded-full h-1.5 overflow-hidden flex">
              <div
                className="axiom-bg-accent h-full transition-all duration-500"
                style={{ width: `${completionStats.rate}%` }}
                title={`Completed: ${completionStats.completed}`}
              />
              <div
                className="axiom-bg-muted-40 h-full transition-all duration-500"
                style={{
                  width: `${
                    completionStats.total > 0
                      ? Math.round((completionStats.active / completionStats.total) * 100)
                      : 0
                  }%`,
                }}
                title={`Active: ${completionStats.active}`}
              />
            </div>

            <div className="flex items-center justify-between text-[10px] axiom-text-muted font-mono pt-1">
              <span>{completionStats.completed} completed</span>
              <span>{completionStats.active} active</span>
              <span>{completionStats.failed} failed</span>
            </div>
          </div>

          {/* Widget 2: Engine distribution across the loaded job sample */}
          <div className="rounded-xl border axiom-border axiom-bg-elevated p-4 sm:p-5 shadow-sm space-y-3">
            <div className="flex items-center justify-between">
              <span className="text-xs font-medium axiom-text-muted">Engine Distribution</span>
              <span className="text-[10px] font-mono axiom-text-muted-soft">Loaded jobs</span>
            </div>

            {engineDistribution.length === 0 ? (
              <div className="h-20 flex items-center justify-center text-xs axiom-text-muted-60 font-mono">
                No research jobs in this dataset
              </div>
            ) : (
              <>
                <div className="flex flex-wrap gap-x-4 gap-y-2 pt-1">
                  {engineDistribution.map((engine) => (
                    <div key={engine.key} className="min-w-[82px]">
                      <div className="text-base sm:text-lg font-bold axiom-text-primary font-mono">
                        {Math.round(engine.percentage)}%
                      </div>
                      <span className="text-[10px] font-mono axiom-text-muted">
                        {engine.label} ({engine.count})
                      </span>
                    </div>
                  ))}
                </div>

                <div
                  className="w-full axiom-bg-secondary rounded-full h-1.5 overflow-hidden flex"
                  aria-label="Engine distribution of loaded research jobs"
                >
                  {engineDistribution.map((engine) => (
                    <div
                      key={engine.key}
                      className={`${engine.color} h-full transition-all duration-500`}
                      style={{ width: `${engine.percentage}%` }}
                      title={`${engine.label}: ${engine.count} (${Math.round(engine.percentage)}%)`}
                    />
                  ))}
                </div>
              </>
            )}
            <p className="text-[10px] leading-relaxed axiom-text-muted-soft">
              AXIOM Native is supported for new research. Legacy engine counts represent historical jobs only.
            </p>
          </div>

          {/* Widget 3: Activity Timeline (Last 7 Active Dates) */}
          <div className="rounded-xl border axiom-border axiom-bg-elevated p-4 sm:p-5 shadow-sm space-y-3 md:col-span-2">
            <div className="flex items-center justify-between">
              <span className="text-xs font-medium axiom-text-muted">Research Activity over Time</span>
              <span className="text-[10px] font-mono axiom-text-muted-soft">Recent active dates</span>
            </div>

            {activityTimeline.length === 0 ? (
              <div className="h-20 flex items-center justify-center text-xs axiom-text-muted-60 font-mono">
                No recent activity recorded
              </div>
            ) : (
              <div className="h-20 flex items-end justify-between gap-2 pt-2 border-b axiom-border-soft">
                {activityTimeline.map((item) => (
                  <div key={item.date} className="flex-1 flex flex-col items-center gap-1.5 h-full justify-end">
                    <div
                      className="w-full max-w-[28px] axiom-bg-secondary border axiom-border hover:axiom-bg-accent hover:axiom-border-accent rounded-t transition-all group relative cursor-pointer"
                      style={{ height: `${Math.max(item.heightPct, 15)}%` }}
                    >
                      <span className="opacity-0 group-hover:opacity-100 absolute -top-6 left-1/2 -translate-x-1/2 text-[9px] font-mono axiom-bg-sidebar border axiom-border px-1.5 py-0.5 rounded axiom-text-primary pointer-events-none transition-opacity shadow-lg z-10 whitespace-nowrap">
                        {item.count} {item.count === 1 ? "inquiry" : "inquiries"}
                      </span>
                    </div>
                    <span className="text-[9px] font-mono axiom-text-muted truncate max-w-full">
                      {item.date}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
