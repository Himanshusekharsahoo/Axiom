"use client";

import React from "react";
import { FolderKanban, FlaskConical, CheckCircle2, PlayCircle } from "lucide-react";
import type { Project } from "@/types/project";
import type { ResearchJobResponse } from "@/types/research";
import { isActiveResearchJobStatus } from "@/types/research";

interface WorkspaceKpiGridProps {
  projects?: Project[];
  jobs?: ResearchJobResponse[];
  isLoading?: boolean;
  activeResearchCount?: number;
}

export function WorkspaceKpiGrid({
  projects = [],
  jobs = [],
  isLoading = false,
  activeResearchCount,
}: WorkspaceKpiGridProps) {
  const totalProjects = projects.length;
  const totalJobs = jobs.length;
  const completedJobs = jobs.filter((j) => j.status === "completed").length;
  const activeJobs = activeResearchCount ?? jobs.filter((j) => isActiveResearchJobStatus(j.status)).length;

  const cards = [
    {
      title: "Total Projects",
      value: totalProjects,
      description: "Active research workspaces",
      icon: FolderKanban,
      iconStyle: "axiom-text-muted axiom-bg-secondary axiom-border-soft",
    },
    {
      title: "Research Jobs",
      value: totalJobs,
      description: "Autonomous inquiries launched",
      icon: FlaskConical,
      iconStyle: "axiom-text-muted axiom-bg-secondary axiom-border-soft",
    },
    {
      title: "Completed Research",
      value: completedJobs,
      description: "Synthesized report articles",
      icon: CheckCircle2,
      iconStyle: "axiom-text-muted axiom-bg-secondary axiom-border-soft",
    },
    {
      title: "Active Research",
      value: activeJobs,
      description: "Workers currently executing",
      icon: PlayCircle,
      iconStyle: "axiom-text-accent axiom-bg-accent-soft axiom-border-accent",
    },
  ];

  return (
    <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
      {cards.map((card) => {
        const Icon = card.icon;
        return (
          <div
            key={card.title}
            className="rounded-xl border axiom-border axiom-bg-elevated p-4 sm:p-5 transition-colors hover:axiom-border-interactive hover:axiom-bg-secondary-50"
          >
            <div className="flex items-center justify-between">
              <span className="text-xs font-medium axiom-text-muted">
                {card.title}
              </span>
              <div
                className={`flex h-7 w-7 items-center justify-center rounded-lg border ${card.iconStyle}`}
              >
                <Icon className="h-3.5 w-3.5" />
              </div>
            </div>

            <div className="mt-3">
              {isLoading ? (
                <div className="h-8 w-16 animate-pulse rounded axiom-bg-secondary border axiom-border-soft" />
              ) : (
                <div className="text-2xl font-bold axiom-text-primary font-mono tracking-tight">
                  {card.value}
                </div>
              )}
              <p className="mt-1 text-[11px] axiom-text-muted truncate">
                {card.description}
              </p>
            </div>
          </div>
        );
      })}
    </div>
  );
}
