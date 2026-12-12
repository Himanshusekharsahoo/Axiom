"use client";

import React from "react";
import type { ConnectionStatusType, ResearchJobStatus } from "@/types/research";

interface ConnectionStatusProps {
  status: ConnectionStatusType;
  jobStatus?: ResearchJobStatus;
  className?: string;
}

export function ConnectionStatus({
  status,
  jobStatus,
  className = "",
}: ConnectionStatusProps) {
  switch (status) {
    case "connected":
      return (
        <span
          className={`inline-flex items-center text-xs font-medium text-emerald-400 bg-emerald-950/40 border border-emerald-800/60 px-2.5 py-1 rounded-full ${className}`}
        >
          <span className="w-2 h-2 rounded-full bg-emerald-500 animate-pulse mr-1.5" />
          Connected
        </span>
      );
    case "connecting":
      return (
        <span
          className={`inline-flex items-center text-xs font-medium text-amber-400 bg-amber-950/40 border border-amber-800/60 px-2.5 py-1 rounded-full ${className}`}
        >
          <span className="w-2 h-2 rounded-full bg-amber-400 animate-pulse mr-1.5" />
          Connecting
        </span>
      );
    case "reconnecting":
      return (
        <span
          className={`inline-flex items-center text-xs font-medium text-amber-400 bg-amber-950/40 border border-amber-800/60 px-2.5 py-1 rounded-full ${className}`}
        >
          <span className="w-2 h-2 rounded-full bg-amber-500 animate-ping mr-1.5" />
          Reconnecting
        </span>
      );
    case "auth_required":
      return (
        <span
          className={`inline-flex items-center text-xs font-medium text-red-400 bg-red-950/40 border border-red-800/60 px-2.5 py-1 rounded-full ${className}`}
        >
          <span className="w-2 h-2 rounded-full bg-red-500 mr-1.5" />
          Authentication required
        </span>
      );
    case "forbidden":
      return (
        <span
          className={`inline-flex items-center text-xs font-medium text-red-400 bg-red-950/40 border border-red-800/60 px-2.5 py-1 rounded-full ${className}`}
        >
          <span className="w-2 h-2 rounded-full bg-red-500 mr-1.5" />
          Access denied
        </span>
      );
    case "unavailable":
      return (
        <span
          className={`inline-flex items-center text-xs font-medium text-amber-300 bg-amber-950/40 border border-amber-800/60 px-2.5 py-1 rounded-full ${className}`}
        >
          <span className="w-2 h-2 rounded-full bg-amber-400 mr-1.5" />
          Stream unavailable
        </span>
      );
    case "expired":
      return (
        <span
          className={`inline-flex items-center text-xs font-medium text-red-400 bg-red-950/40 border border-red-800/60 px-2.5 py-1 rounded-full ${className}`}
        >
          <span className="w-2 h-2 rounded-full bg-red-500 mr-1.5" />
          Stream Expired
        </span>
      );
    case "terminal": {
      const label =
        jobStatus === "failed"
          ? "Failed"
          : jobStatus === "cancelled"
          ? "Cancelled"
          : jobStatus === "completed"
          ? "Completed"
          : "Stream Concluded";
      const badgeTone =
        jobStatus === "failed"
          ? "text-red-300 bg-red-950/40 border-red-800/60"
          : jobStatus === "completed"
          ? "text-emerald-300 bg-emerald-950/40 border-emerald-800/60"
          : "text-slate-300 bg-slate-800/80 border-slate-700";
      const dotTone =
        jobStatus === "failed"
          ? "bg-red-400"
          : jobStatus === "completed"
          ? "bg-emerald-400"
          : "bg-slate-400";

      return (
        <span
          className={`inline-flex items-center text-xs font-medium border px-2.5 py-1 rounded-full ${badgeTone} ${className}`}
        >
          <span className={`w-2 h-2 rounded-full mr-1.5 ${dotTone}`} />
          {label}
        </span>
      );
    }
    case "disconnected":
    default:
      return (
        <span
          className={`inline-flex items-center text-xs font-medium text-slate-400 bg-slate-800/60 border border-slate-700/60 px-2.5 py-1 rounded-full ${className}`}
        >
          <span className="w-2 h-2 rounded-full bg-slate-500 mr-1.5" />
          Disconnected
        </span>
      );
  }
}
