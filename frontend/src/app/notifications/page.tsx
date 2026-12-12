"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, CheckCheck, RefreshCw } from "lucide-react";
import { AuthGuard } from "@/components/auth/AuthGuard";
import { useAxiomTheme } from "@/components/providers/AxiomThemeProvider";
import { useAuthStore } from "@/lib/auth-store";
import { useWorkspaceStore } from "@/lib/workspace-store";
import { workspacesApi } from "@/lib/api/workspaces";
import { workspaceKeys } from "@/lib/query-client";
import {
  useDedicatedNotifications,
  useNotificationMutations,
  useNotificationState,
} from "@/lib/notifications/use-notifications";
import { NotificationFilters } from "@/components/notifications/NotificationFilters";
import { NotificationList } from "@/components/notifications/NotificationList";
import { Breadcrumbs } from "@/components/navigation/Breadcrumbs";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import type {
  NotificationCategoryFilter,
  NotificationEventType,
  NotificationItem as NotificationRecord,
  NotificationReadStatusFilter,
} from "@/types/notifications";

function NotificationsPageContent() {
  const { resolvedTheme } = useAxiomTheme();
  const isAuthenticated = useAuthStore((state) => state.isAuthenticated);
  const currentWorkspaceId = useWorkspaceStore((state) => state.currentWorkspaceId);

  const [readStatus, setReadStatus] = useState<NotificationReadStatusFilter>("all");
  const [category, setCategory] = useState<NotificationCategoryFilter>("all");
  const [eventType, setEventType] = useState<NotificationEventType | "">("");
  const [workspaceId, setWorkspaceId] = useState("");
  const [manualRefreshing, setManualRefreshing] = useState(false);

  const workspacesQuery = useQuery({
    queryKey: workspaceKeys.list(),
    queryFn: workspacesApi.listWorkspaces,
    enabled: isAuthenticated,
  });
  const accessibleWorkspaces = workspacesQuery.data ?? [];

  useEffect(() => {
    if (!workspacesQuery.isSuccess || !workspaceId) return;
    if (!accessibleWorkspaces.some((ws) => ws.id === workspaceId)) {
      setWorkspaceId("");
    }
  }, [workspacesQuery.isSuccess, accessibleWorkspaces, workspaceId]);

  const {
    unreadCount,
    isError: stateError,
    isAuthError: stateAuthError,
  } = useNotificationState();

  const notifications = useDedicatedNotifications({
    read_status: readStatus,
    category,
    event_type: eventType || undefined,
    workspace_id: workspaceId || undefined,
  });

  const {
    markRead,
    markAllRead,
    isMarkingOne,
    isMarkingAll,
    mutationFeedback,
    clearFeedback,
  } = useNotificationMutations();

  const hasNarrowingFilters =
    category !== "all" || eventType !== "" || workspaceId !== "";
  const hasActiveFilters = readStatus !== "all" || hasNarrowingFilters;
  const authUnavailable = stateAuthError || notifications.isAuthError;

  const canMarkAll =
    unreadCount !== null && unreadCount > 0 && !isMarkingAll && !authUnavailable;

  const activeWorkspace = currentWorkspaceId
    ? accessibleWorkspaces.find((ws) => ws.id === currentWorkspaceId) ?? null
    : null;

  const resetFilters = () => {
    setReadStatus("all");
    setCategory("all");
    setEventType("");
    setWorkspaceId("");
  };

  const handleManualRefresh = async () => {
    if (manualRefreshing) return;
    setManualRefreshing(true);
    clearFeedback();
    try {
      await notifications.refresh();
    } finally {
      setManualRefreshing(false);
    }
  };

  const handleOpenUnreadItem = (item: NotificationRecord) => {
    if (!item.is_read) {
      void markRead(item.id);
    }
  };

  const breadcrumbItems = [
    { label: "Workspaces", href: "/workspaces" },
    ...(activeWorkspace
      ? [{ label: activeWorkspace.name, href: `/w/${activeWorkspace.id}` }]
      : []),
    { label: "Notifications" },
  ];

  return (
    <div
      className="axiom-design-scope min-h-screen flex flex-col"
      data-axiom-theme={resolvedTheme}
    >
      {/* Top Account Utility Header */}
      <header className="sticky top-0 z-30 border-b axiom-border-soft axiom-bg-header">
        <div className="mx-auto flex h-16 max-w-5xl items-center justify-between gap-4 px-4 sm:px-6 lg:px-8">
          <div className="flex min-w-0 items-center gap-3">
            <Link
              href="/workspaces"
              aria-label="Back to AXIOM Workspaces"
              className="flex items-center gap-2 rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"
            >
              <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md border axiom-border axiom-bg-elevated axiom-text-primary">
                <svg
                  width="16"
                  height="16"
                  viewBox="0 0 24 24"
                  fill="none"
                  xmlns="http://www.w3.org/2000/svg"
                  className="stroke-current"
                  strokeWidth="2.2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  aria-hidden="true"
                >
                  <path d="M12 3L3 20h4.5l2-4h5l2 4H21L12 3z" />
                  <path d="M10 14h4" />
                </svg>
              </span>
              <span className="font-mono text-xs font-bold tracking-widest axiom-text-primary">
                AXIOM
              </span>
            </Link>
            <Breadcrumbs items={breadcrumbItems} />
          </div>

          <Link
            href={activeWorkspace ? `/w/${activeWorkspace.id}` : "/workspaces"}
            className="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-md border axiom-border axiom-bg-elevated px-3 text-xs font-medium axiom-text-secondary hover:axiom-bg-hover hover:axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"
          >
            <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{activeWorkspace ? "Back to workspace" : "Workspaces"}</span>
          </Link>
        </div>
      </header>

      <main className="mx-auto w-full max-w-5xl flex-1 px-4 py-6 sm:px-6 sm:py-8 lg:px-8 space-y-6">
        {/* Page Header */}
        <section className="flex flex-col gap-4 border-b axiom-border-soft pb-6 sm:flex-row sm:items-start sm:justify-between">
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2.5">
              <h1 className="text-xl sm:text-2xl font-bold tracking-tight axiom-text-primary">
                Notifications
              </h1>
              {unreadCount !== null && (
                <span
                  data-testid="page-unread-summary"
                  className="inline-flex items-center rounded-full border axiom-border axiom-bg-elevated px-2.5 py-0.5 text-xs font-medium tabular-nums axiom-text-secondary"
                >
                  {unreadCount} unread
                </span>
              )}
            </div>
            <p className="text-sm axiom-text-muted">
              Stay up to date with your research and document activity.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="neutralSecondary"
              size="sm"
              onClick={() => void handleManualRefresh()}
              disabled={manualRefreshing || notifications.isFetching}
            >
              <RefreshCw
                className={`mr-1.5 h-3.5 w-3.5 ${
                  manualRefreshing || notifications.isFetching
                    ? "animate-spin motion-reduce:animate-none"
                    : ""
                }`}
                aria-hidden="true"
              />
              <span>Refresh</span>
            </Button>

            <Button
              variant="neutralSecondary"
              size="sm"
              onClick={() => void markAllRead()}
              disabled={!canMarkAll}
              title="Mark all notifications across your accessible workspaces as read."
              aria-describedby="mark-all-notifications-scope"
            >
              <CheckCheck className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
              <span>Mark all as read</span>
            </Button>
            <span id="mark-all-notifications-scope" className="sr-only">
              Mark all notifications across your accessible workspaces as read.
            </span>
          </div>
        </section>

        {mutationFeedback && (
          <Alert
            variant={mutationFeedback.kind === "info" ? "info" : "warning"}
            title={
              mutationFeedback.kind === "uncertain"
                ? "Read status could not be confirmed"
                : undefined
            }
          >
            {mutationFeedback.message}
          </Alert>
        )}

        {/* Read-Status Tabs & Filters */}
        <NotificationFilters
          readStatus={readStatus}
          category={category}
          eventType={eventType}
          workspaceId={workspaceId}
          workspaces={accessibleWorkspaces}
          accountUnreadCount={unreadCount}
          hasNarrowingFilters={hasNarrowingFilters}
          onReadStatusChange={setReadStatus}
          onCategoryChange={setCategory}
          onEventTypeChange={setEventType}
          onWorkspaceIdChange={setWorkspaceId}
          onResetFilters={resetFilters}
        />

        {/* Chronological List & Cursor Pagination */}
        <NotificationList
          items={notifications.items}
          readStatus={readStatus}
          hasActiveFilters={hasActiveFilters}
          isLoading={notifications.isLoading}
          isError={notifications.isError}
          isUnavailable={notifications.isUnavailable}
          isFetchingNextPage={notifications.isFetchingNextPage}
          isFetchNextPageError={notifications.isFetchNextPageError}
          hasNextPage={notifications.hasNextPage}
          isStale={stateError && !authUnavailable && notifications.items.length > 0}
          headUpdateNotice={notifications.headUpdateNotice}
          isMarkingOne={isMarkingOne}
          onMarkRead={(id) => void markRead(id)}
          onOpenUnreadItem={handleOpenUnreadItem}
          onLoadMore={() => void notifications.fetchNextPage()}
          onRefresh={() => void handleManualRefresh()}
          onResetFilters={resetFilters}
        />
      </main>
    </div>
  );
}

export default function NotificationsPage() {
  return (
    <AuthGuard>
      <NotificationsPageContent />
    </AuthGuard>
  );
}
