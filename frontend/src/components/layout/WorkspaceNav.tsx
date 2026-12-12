"use client";

import React, { useEffect, useId } from "react";
import { useRouter, useParams } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { AlertCircle, Building2, ChevronDown, RefreshCw } from "lucide-react";
import { useWorkspaceStore } from "@/lib/workspace-store";
import { workspacesApi } from "@/lib/api/workspaces";
import { workspaceKeys } from "@/lib/query-client";
import { useAuthStore } from "@/lib/auth-store";

interface WorkspaceNavProps {
  collapsed?: boolean;
}

export function WorkspaceNav({ collapsed = false }: WorkspaceNavProps) {
  const router = useRouter();
  const params = useParams();
  const instanceId = useId();
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated);
  const { currentWorkspaceId, setCurrentWorkspaceId, setWorkspaces, workspaces } = useWorkspaceStore();

  const { data: fetchedWorkspaces, isLoading, isError, refetch } = useQuery({
    queryKey: workspaceKeys.list(),
    queryFn: workspacesApi.listWorkspaces,
    enabled: isAuthenticated,
  });

  useEffect(() => {
    if (fetchedWorkspaces) {
      setWorkspaces(fetchedWorkspaces);
    }
  }, [fetchedWorkspaces, setWorkspaces]);

  // Synchronize URL route param with workspace store if on /w/[workspaceId]
  useEffect(() => {
    if (params?.workspaceId && typeof params.workspaceId === "string") {
      if (params.workspaceId !== currentWorkspaceId) {
        setCurrentWorkspaceId(params.workspaceId);
      }
    }
  }, [params?.workspaceId, currentWorkspaceId, setCurrentWorkspaceId]);

  if (!isAuthenticated) {
    return null;
  }

  if (isLoading && workspaces.length === 0) {
    return (
      <div role="status" className={`flex h-11 items-center gap-2 rounded-lg axiom-bg-elevated axiom-text-muted ${collapsed ? "justify-center" : "px-3"}`}>
        <span className="inline-block h-1.5 w-1.5 shrink-0 animate-pulse rounded-full axiom-bg-accent motion-reduce:animate-none" aria-hidden="true" />
        {!collapsed && <span className="truncate text-xs">Loading workspaces…</span>}
        {collapsed && <span className="sr-only">Loading workspaces</span>}
      </div>
    );
  }

  if (isError && workspaces.length === 0) {
    return (
      <div role="alert" className={`flex min-h-11 items-center gap-2 rounded-lg border axiom-border-error axiom-bg-error axiom-text-error ${collapsed ? "justify-center" : "p-2"}`}>
        <AlertCircle className="h-4 w-4 shrink-0" aria-hidden="true" />
        {!collapsed && <span className="min-w-0 flex-1 text-xs">Workspaces could not be loaded.</span>}
        {collapsed && <span className="sr-only">Workspaces could not be loaded.</span>}
        <button
          type="button"
          onClick={() => void refetch()}
          className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-md hover:axiom-bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"
          aria-label="Retry loading workspaces"
          title="Retry loading workspaces"
        >
          <RefreshCw className="h-4 w-4" aria-hidden="true" />
        </button>
      </div>
    );
  }

  const currentWorkspaceName = workspaces.find((workspace) => workspace.id === currentWorkspaceId)?.name;
  const selectorLabel = currentWorkspaceName
    ? `Active workspace: ${currentWorkspaceName}. Select to switch workspaces.`
    : "Active workspace. Select to switch workspaces.";

  return (
    <div className="w-full space-y-1">
      <div className="relative w-full">
        <label htmlFor={`workspace-select-${instanceId}`} className="sr-only">
          Active Workspace
        </label>
        <div className={`relative flex h-11 min-w-0 items-center rounded-lg border axiom-border axiom-bg-elevated axiom-text-primary focus-within:ring-2 focus-within:ring-[var(--axiom-focus-ring)] ${collapsed ? "justify-center" : ""}`}>
          {collapsed && (
            <span className="pointer-events-none absolute inset-0 flex items-center justify-center axiom-text-secondary" aria-hidden="true">
              <Building2 className="h-4 w-4" />
              <ChevronDown className="absolute bottom-1 right-1 h-3 w-3" />
            </span>
          )}
          <select
            id={`workspace-select-${instanceId}`}
            value={currentWorkspaceId || ""}
            aria-label={selectorLabel}
            onChange={(e) => {
              const newId = e.target.value;
              if (newId) {
                setCurrentWorkspaceId(newId);
                router.push(`/w/${newId}`);
              }
            }}
            className={`h-full w-full min-w-0 appearance-none rounded-lg text-xs font-medium focus-visible:outline-none ${collapsed ? "absolute inset-0 z-10 cursor-pointer opacity-0" : "cursor-pointer truncate bg-transparent pl-3 pr-8 hover:axiom-bg-secondary focus-visible:ring-2 focus-visible:axiom-ring-focus"}`}
          >
            {workspaces.length === 0 && (
              <option value="" className="axiom-bg-elevated axiom-text-muted">
                No workspaces found
              </option>
            )}
            {workspaces.map((ws) => (
              <option key={ws.id} value={ws.id} className="axiom-bg-elevated axiom-text-primary">
                {ws.name}
              </option>
            ))}
          </select>
          {!collapsed && <div className="pointer-events-none absolute inset-y-0 right-0 flex items-center pr-2.5 axiom-text-muted">
            <svg
              className="h-3.5 w-3.5 axiom-text-muted"
              xmlns="http://www.w3.org/2000/svg"
              viewBox="0 0 20 20"
              fill="currentColor"
              aria-hidden="true"
            >
              <path
                fillRule="evenodd"
                d="M5.23 7.21a.75.75 0 011.06.02L10 11.168l3.71-3.938a.75.75 0 111.08 1.04l-4.25 4.5a.75.75 0 01-1.08 0l-4.25-4.5a.75.75 0 01.02-1.06z"
                clipRule="evenodd"
              />
            </svg>
          </div>}
        </div>
      </div>
      {isError && workspaces.length > 0 && (
        <div role="status" className="flex items-center justify-between gap-2 px-1 text-[11px] axiom-text-error">
          <span className="min-w-0 truncate">Showing saved workspaces; refresh failed.</span>
          <button type="button" onClick={() => void refetch()} className="shrink-0 underline underline-offset-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus">
            Retry
          </button>
        </div>
      )}
    </div>
  );
}
