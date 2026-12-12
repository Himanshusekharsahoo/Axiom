"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { AuthGuard } from "@/components/auth/AuthGuard";
import { workspacesApi } from "@/lib/api/workspaces";
import { workspaceKeys } from "@/lib/query-client";
import { useWorkspaceStore } from "@/lib/workspace-store";
import { Sidebar } from "@/components/dashboard/Sidebar";
import { Spinner } from "@/components/ui/Spinner";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { useAxiomTheme } from "@/components/providers/AxiomThemeProvider";

interface WorkspaceLayoutProps {
  children: React.ReactNode;
}

function WorkspaceShell({ children }: WorkspaceLayoutProps) {
  const params = useParams();
  const workspaceId = params.workspaceId as string;
  const { resolvedTheme } = useAxiomTheme();
  const setCurrentWorkspaceId = useWorkspaceStore((s) => s.setCurrentWorkspaceId);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [mobileNavigationOpen, setMobileNavigationOpen] = useState(false);

  useEffect(() => {
    if (workspaceId) {
      setCurrentWorkspaceId(workspaceId);
    }
  }, [workspaceId, setCurrentWorkspaceId]);

  const {
    data: workspace,
    isLoading,
    isError,
    error,
  } = useQuery({
    queryKey: workspaceKeys.detail(workspaceId),
    queryFn: () => workspacesApi.getWorkspace(workspaceId),
    enabled: !!workspaceId,
  });

  if (isLoading) {
    return (
      <div
        className="axiom-design-scope min-h-screen flex flex-col items-center justify-center space-y-3"
        data-axiom-theme={resolvedTheme}
      >
        <Spinner size="lg" className="axiom-text-accent" />
        <p className="text-xs font-mono axiom-text-muted">Loading workspace operations...</p>
      </div>
    );
  }

  if (isError) {
    return (
      <div
        className="axiom-design-scope min-h-screen flex items-center justify-center p-4"
        data-axiom-theme={resolvedTheme}
      >
        <div className="max-w-md w-full axiom-bg-elevated border axiom-border rounded-xl p-6 shadow-xl space-y-4">
          <Alert variant="danger" title="Unable to access workspace" className="axiom-alert-error">
            {(error as Error)?.message || "You may not have permission to access this workspace."}
          </Alert>
          <div className="flex justify-center pt-2">
            <Link href="/workspaces">
              <Button
                variant="outline"
                size="sm"
                className="text-xs axiom-bg-secondary axiom-border axiom-text-primary hover:axiom-bg-active"
              >
                &larr; Back to Workspaces
              </Button>
            </Link>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div
      className="axiom-design-scope min-h-screen flex"
      data-axiom-theme={resolvedTheme}
      style={{
        "--workspace-sidebar-width": sidebarCollapsed ? "var(--axiom-sidebar-collapsed, 64px)" : "var(--axiom-sidebar-expanded, 240px)",
      } as React.CSSProperties}
    >
      <Sidebar
        workspaceId={workspaceId}
        collapsed={sidebarCollapsed}
        onCollapsedChange={setSidebarCollapsed}
        mobileOpen={mobileNavigationOpen}
        onMobileOpenChange={setMobileNavigationOpen}
        resolvedTheme={resolvedTheme}
      />

      {/* Main Content Area */}
      <div
        className="flex min-w-0 flex-1 flex-col transition-[padding] duration-200 ease-out motion-reduce:transition-none md:pl-[var(--workspace-sidebar-width)]"
        aria-hidden={mobileNavigationOpen || undefined}
        inert={mobileNavigationOpen}
      >
        <main className="flex-1 p-4 sm:p-6 lg:p-8 pt-16 md:pt-6 max-w-[1600px] w-full mx-auto space-y-6">
          {children}
        </main>
      </div>
    </div>
  );
}

export default function WorkspaceLayout({ children }: WorkspaceLayoutProps) {
  return (
    <AuthGuard>
      <WorkspaceShell>{children}</WorkspaceShell>
    </AuthGuard>
  );
}
