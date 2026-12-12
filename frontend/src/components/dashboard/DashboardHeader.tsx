"use client";

import React from "react";
import Link from "next/link";
import { Search, Plus } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { NotificationBell } from "@/components/notifications/NotificationBell";

interface DashboardHeaderProps {
  workspaceId: string;
  searchQuery?: string;
  onSearchChange?: (q: string) => void;
  onNewResearchClick?: () => void;
}

export function DashboardHeader({
  workspaceId,
  searchQuery = "",
  onSearchChange,
  onNewResearchClick,
}: DashboardHeaderProps) {
  return (
    <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4 border-b axiom-border-soft pb-6 pt-1">
      <div>
        {/* Breadcrumb */}
        <div className="flex items-center space-x-2 text-xs axiom-text-muted font-mono mb-1.5">
          <span>Workspace</span>
          <span className="axiom-text-muted-40">/</span>
          <span className="axiom-text-primary">Overview</span>
        </div>
        <h1 className="text-xl sm:text-2xl font-bold tracking-tight axiom-text-primary">
          Workspace Overview
        </h1>
        <p className="text-xs axiom-text-muted mt-1">
          Your research operations, projects, and insights in one place.
        </p>
      </div>

      <div className="flex flex-wrap items-center gap-3">
        {/* Search Input */}
        <div className="relative flex-1 sm:w-64 md:w-72">
          <Search className="absolute left-3 top-2.5 h-3.5 w-3.5 axiom-text-muted" />
          <input
            type="text"
            placeholder="Search projects and research..."
            value={searchQuery}
            onChange={(e) => onSearchChange?.(e.target.value)}
            className="w-full rounded-lg axiom-bg-elevated border axiom-border pl-8 pr-9 py-1.5 text-xs axiom-text-primary placeholder:axiom-text-muted-soft focus:outline-none focus:ring-1 focus:axiom-ring-focus focus:axiom-border-interactive transition-colors"
          />
        </div>

        {/* Account-wide Notifications Bell */}
        <NotificationBell className="hidden md:inline-flex" />

        {/* New Research Action Button */}
        {onNewResearchClick ? (
          <Button
            size="sm"
            onClick={onNewResearchClick}
            className="axiom-bg-button axiom-button-foreground hover:axiom-bg-button-hover active:axiom-bg-button-pressed disabled:axiom-bg-disabled disabled:axiom-text-disabled text-xs font-semibold shadow-none border-0 inline-flex items-center space-x-1.5 transition-colors"
          >
            <Plus className="h-3.5 w-3.5" />
            <span>New Research</span>
          </Button>
        ) : (
          <Link href={`/w/${workspaceId}/research/new`}>
            <Button
              size="sm"
              className="axiom-bg-button axiom-button-foreground hover:axiom-bg-button-hover active:axiom-bg-button-pressed disabled:axiom-bg-disabled disabled:axiom-text-disabled text-xs font-semibold shadow-none border-0 inline-flex items-center space-x-1.5 transition-colors"
            >
              <Plus className="h-3.5 w-3.5" />
              <span>New Research</span>
            </Button>
          </Link>
        )}
      </div>
    </div>
  );
}
