"use client";

import React from "react";
import { Badge } from "@/components/ui/Badge";
import type { ResearchJobStatus } from "@/types/research";

interface ResearchStatusBadgeProps {
  status: ResearchJobStatus | string;
  className?: string;
  themeScope?: boolean;
}

export function ResearchStatusBadge({ status, className, themeScope = false }: ResearchStatusBadgeProps) {
  const badgeClass = (state: string) => {
    if (!themeScope) return className;
    const themeState = ["queued", "dispatching", "running", "cancel_requested", "cancelled", "completed", "failed"].includes(state)
      ? state
      : "queued";
    return `${className ? `${className} ` : ""}axiom-execution-${themeState}`;
  };
  const dotClass = (state: "neutral" | "active" | "success" | "warning" | "error", fallback: string) =>
    themeScope ? `axiom-status-dot axiom-status-dot-${state} mr-1.5` : `${fallback} mr-1.5`;

  switch (status) {
    case "queued":
      return (
        <Badge variant="default" className={badgeClass("queued")}>
          <span className={`w-1.5 h-1.5 rounded-full ${dotClass("neutral", "bg-slate-400")}`} />
          Queued
        </Badge>
      );
    case "dispatching":
      return (
        <Badge variant="default" className={badgeClass("dispatching")}>
          <span className={`w-1.5 h-1.5 rounded-full ${dotClass(themeScope ? "active" : "neutral", "bg-slate-400")}`} />
          Dispatching
        </Badge>
      );
    case "running":
      return (
        <Badge variant="success" className={badgeClass("running")}>
          <span className={`w-1.5 h-1.5 rounded-full ${dotClass(themeScope ? "active" : "success", "bg-emerald-400")}`} />
          Running
        </Badge>
      );
    case "cancel_requested":
      return (
        <span role="status" aria-live="polite" className="inline-flex flex-col items-start gap-1">
          <Badge variant="warning" className={badgeClass("cancel_requested")}>
            <span className={`w-1.5 h-1.5 rounded-full ${dotClass("warning", "bg-amber-500")}`} />
            Cancelling research…
          </Badge>
          <span className="text-xs axiom-text-muted">Status will update automatically when execution stops.</span>
        </span>
      );
    case "cancelled":
      return (
        <Badge variant="default" className={badgeClass("cancelled")}>
          <span className={`w-1.5 h-1.5 rounded-full ${dotClass("neutral", "bg-slate-500")}`} />
          Cancelled
        </Badge>
      );
    case "completed":
      return (
        <Badge variant="success" className={badgeClass("completed")}>
          <span className={`w-1.5 h-1.5 rounded-full ${dotClass("success", "bg-emerald-400")}`} />
          Completed
        </Badge>
      );
    case "failed":
      return (
        <Badge variant="danger" className={badgeClass("failed")}>
          <span className={`w-1.5 h-1.5 rounded-full ${dotClass("error", "bg-red-400")}`} />
          Failed
        </Badge>
      );
    default:
      return (
        <Badge variant="default" className={badgeClass("queued")}>
          {status}
        </Badge>
      );
  }
}
