"use client";

import React, { useState, useMemo } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Sparkles, RefreshCw, AlertCircle } from "lucide-react";
import { AuthGuard } from "@/components/auth/AuthGuard";
import { workspacesApi } from "@/lib/api/workspaces";
import { evictWorkspaceCache, workspaceKeys } from "@/lib/query-client";
import { notificationKeys } from "@/lib/notifications/query-keys";
import { useAuthStore } from "@/lib/auth-store";
import { useWorkspaceStore } from "@/lib/workspace-store";
import type { Workspace } from "@/types/workspace";

// Styles
import "@/styles/axiom-workspaces.css";

// Modular Workspace Hub Components
import {
  WorkspaceHubNav,
  type FilterCategory,
} from "@/components/workspaces/WorkspaceHubNav";
import { WorkspaceCard } from "@/components/workspaces/WorkspaceCard";
import { CreateWorkspaceModal } from "@/components/workspaces/CreateWorkspaceModal";
import { RenameWorkspaceModal } from "@/components/workspaces/RenameWorkspaceModal";
import { DeleteWorkspaceDialog } from "@/components/workspaces/DeleteWorkspaceDialog";
import {
  WorkspaceToast,
  type ToastMessage,
} from "@/components/workspaces/WorkspaceToast";
import { WorkspaceSkeleton } from "@/components/workspaces/WorkspaceSkeleton";
import { WorkspaceEmptyState } from "@/components/workspaces/WorkspaceEmptyState";
import { WorkspaceNoResultsState } from "@/components/workspaces/WorkspaceNoResultsState";

function WorkspacesHubContent() {
  const queryClient = useQueryClient();
  const setWorkspaces = useWorkspaceStore((s) => s.setWorkspaces);

  // Search & Filter State
  const [searchQuery, setSearchQuery] = useState("");
  const [activeFilter, setActiveFilter] = useState<FilterCategory>("all");

  // Modal & Dialog States
  const [isCreateModalOpen, setIsCreateModalOpen] = useState(false);
  const [renamingWorkspace, setRenamingWorkspace] = useState<Workspace | null>(null);
  const [deletingWorkspace, setDeletingWorkspace] = useState<Workspace | null>(null);

  // Floating Toast State
  const [toast, setToast] = useState<ToastMessage | null>(null);

  const showToast = (text: string, type: ToastMessage["type"] = "success") => {
    setToast({
      id: crypto.randomUUID(),
      type,
      text,
    });
  };

  // Fetch real workspaces from backend
  const {
    data: workspaces = [],
    isLoading,
    isError,
    error,
    refetch,
    isFetching,
  } = useQuery({
    queryKey: workspaceKeys.list(),
    queryFn: async () => {
      const list = await workspacesApi.listWorkspaces();
      setWorkspaces(list);
      return list;
    },
  });

  // Filter and search workspaces simultaneously
  const filteredWorkspaces = useMemo(() => {
    return workspaces.filter((ws) => {
      // 1. Visibility Filter
      if (activeFilter === "personal" && ws.organization_id !== null) {
        return false;
      }
      if (activeFilter === "shared" && ws.organization_id === null) {
        return false;
      }

      // 2. Search Query
      if (searchQuery.trim()) {
        const q = searchQuery.toLowerCase().trim();
        const nameMatch = ws.name.toLowerCase().includes(q);
        const descMatch = (ws.description || "").toLowerCase().includes(q);
        return nameMatch || descMatch;
      }

      return true;
    });
  }, [workspaces, activeFilter, searchQuery]);

  // Handlers for modal operations
  const handleCreateSuccess = (newWs: Workspace) => {
    queryClient.invalidateQueries({ queryKey: workspaceKeys.list() });
    showToast(`Workspace "${newWs.name}" created successfully.`, "success");
  };

  const handleRenameSuccess = (updatedWs: Workspace) => {
    queryClient.setQueryData(workspaceKeys.detail(updatedWs.id), updatedWs);
    queryClient.invalidateQueries({ queryKey: workspaceKeys.detail(updatedWs.id), exact: true });
    queryClient.invalidateQueries({ queryKey: workspaceKeys.list() });
    showToast(`Workspace renamed to "${updatedWs.name}".`, "success");
  };

  const handleDeleteSuccess = (deletedWsId: string) => {
    const activeUserId = useAuthStore.getState().user?.id;
    evictWorkspaceCache(queryClient, deletedWsId);
    useWorkspaceStore.getState().removeWorkspace(deletedWsId);
    queryClient.invalidateQueries({ queryKey: workspaceKeys.list() });
    if (activeUserId) {
      queryClient.removeQueries({ queryKey: notificationKeys.listings(activeUserId), exact: false });
      void queryClient.invalidateQueries({ queryKey: notificationKeys.all(activeUserId) });
    }
    showToast("Workspace deleted successfully.", "success");
  };

  const totalWorkspaceCount = workspaces.length;
  const filteredCount = filteredWorkspaces.length;

  return (
    <div className="min-h-screen bg-[#07080C] text-[#F5F5F7] relative overflow-x-hidden selection:bg-[#4938F5] selection:text-white">
      {/* Background Atmosphere Layers */}
      <div
        className="pointer-events-none fixed inset-0 z-0 bg-[radial-gradient(circle_at_50%_-10%,rgba(23,27,67,0.45)_0%,rgba(7,8,12,0)_65%)]"
        aria-hidden="true"
      />
      <div
        className="pointer-events-none fixed inset-0 z-0 bg-[radial-gradient(circle_at_85%_85%,rgba(102,91,255,0.08)_0%,rgba(7,8,12,0)_50%)]"
        aria-hidden="true"
      />

      {/* Fixed Geometric Sparkle (Section 3) */}
      <div
        className="axiom-sparkle-shimmer fixed bottom-7 right-7 pointer-events-none z-10 text-[#665BFF]"
        aria-hidden="true"
      >
        <svg viewBox="0 0 24 24" fill="none" className="w-5 h-5">
          <path
            d="M12 0L14.5 9.5L24 12L14.5 14.5L12 24L9.5 14.5L0 12L9.5 9.5L12 0Z"
            fill="currentColor"
          />
        </svg>
      </div>

      {/* Sticky Top Navigation (Section 4) */}
      <WorkspaceHubNav
        searchQuery={searchQuery}
        onSearchChange={setSearchQuery}
        activeFilter={activeFilter}
        onFilterChange={setActiveFilter}
        onToast={showToast}
      />

      {/* Main Content Area */}
      <main className="relative z-10 max-w-6xl mx-auto px-4 sm:px-6 lg:px-8 py-10">
        {/* Page Header (Section 5) */}
        <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-4 mb-10 pb-6 border-b border-white/[0.06]">
          <div className="space-y-1.5">
            <div className="flex items-center gap-3">
              <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-[#F5F5F7]">
                Research Workspaces
              </h1>

              {!isLoading && (
                <span className="font-mono text-xs px-2.5 py-0.5 rounded-full bg-[#10121A] border border-white/[0.08] text-[#9295A3] shadow-sm">
                  {filteredCount} {filteredCount === 1 ? "Workspace" : "Workspaces"}
                </span>
              )}
            </div>

            <p className="text-xs sm:text-sm text-[#9295A3]">
              Organize your investigations, documents, and reports by research topic.
            </p>
          </div>

          {/* Primary CTA */}
          <div className="flex items-center gap-3 shrink-0">
            {isFetching && !isLoading && (
              <RefreshCw
                className="w-4 h-4 text-[#9295A3] animate-spin"
                aria-label="Updating workspace data"
              />
            )}

            <button
              type="button"
              onClick={() => setIsCreateModalOpen(true)}
              className="axiom-primary-cta px-4 sm:px-5 py-2.5 rounded-xl text-xs sm:text-sm font-semibold text-white inline-flex items-center gap-2 focus:outline-none focus:ring-2 focus:ring-[#665BFF]/50"
              aria-label="Create new research workspace"
            >
              <Plus className="w-4 h-4" aria-hidden="true" />
              <span>New Workspace</span>
            </button>
          </div>
        </div>

        {/* Dynamic Workspace Grid & State Handlers (Section 6, 7, 10) */}
        {isLoading && <WorkspaceSkeleton />}

        {isError && (
          <div className="rounded-2xl bg-[#10121A] border border-red-500/20 p-8 text-center max-w-lg mx-auto shadow-2xl space-y-4">
            <div className="w-12 h-12 mx-auto rounded-xl bg-red-500/10 border border-red-500/20 flex items-center justify-center text-red-400">
              <AlertCircle className="w-6 h-6" />
            </div>
            <div className="space-y-1">
              <h2 className="text-base font-bold text-[#F5F5F7]">
                Unable to load research workspaces
              </h2>
              <p className="text-xs text-[#9295A3] leading-relaxed">
                {(error as Error)?.message ||
                  "A network or authentication error occurred while connecting to the workspace API."}
              </p>
            </div>
            <button
              type="button"
              onClick={() => refetch()}
              className="px-4 py-2 rounded-xl bg-white/[0.04] border border-white/[0.08] text-xs font-semibold text-[#F5F5F7] hover:bg-white/[0.08] transition-colors focus:outline-none focus:ring-1 focus:ring-[#665BFF]/40"
            >
              Retry Connection
            </button>
          </div>
        )}

        {/* Empty State: Zero workspaces exist for the user */}
        {!isLoading && !isError && totalWorkspaceCount === 0 && (
          <WorkspaceEmptyState onCreateClick={() => setIsCreateModalOpen(true)} />
        )}

        {/* No Results State: Workspaces exist, but none match search or active filter */}
        {!isLoading &&
          !isError &&
          totalWorkspaceCount > 0 &&
          filteredCount === 0 && (
            <WorkspaceNoResultsState
              searchQuery={searchQuery}
              activeFilter={activeFilter}
              onClear={() => {
                setSearchQuery("");
                setActiveFilter("all");
              }}
            />
          )}

        {/* Workspaces Grid */}
        {!isLoading && !isError && filteredCount > 0 && (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-6">
            {filteredWorkspaces.map((workspace) => (
              <WorkspaceCard
                key={workspace.id}
                workspace={workspace}
                onRename={(ws) => setRenamingWorkspace(ws)}
                onDelete={(ws) => setDeletingWorkspace(ws)}
              />
            ))}
          </div>
        )}
      </main>

      {/* Create Topic Workspace Modal */}
      <CreateWorkspaceModal
        isOpen={isCreateModalOpen}
        onClose={() => setIsCreateModalOpen(false)}
        onSuccess={handleCreateSuccess}
        onError={(msg) => showToast(msg, "error")}
      />

      {/* Focused Rename Workspace Modal */}
      <RenameWorkspaceModal
        workspace={renamingWorkspace}
        onClose={() => setRenamingWorkspace(null)}
        onSuccess={handleRenameSuccess}
        onError={(msg) => showToast(msg, "error")}
      />

      {/* Delete Confirmation Dialog */}
      <DeleteWorkspaceDialog
        workspace={deletingWorkspace}
        onClose={() => setDeletingWorkspace(null)}
        onSuccess={handleDeleteSuccess}
        onError={(msg) => showToast(msg, "error")}
      />

      {/* Bottom Floating Toast Notification */}
      <WorkspaceToast toast={toast} onDismiss={() => setToast(null)} />
    </div>
  );
}

export default function WorkspacesPage() {
  return (
    <AuthGuard>
      <WorkspacesHubContent />
    </AuthGuard>
  );
}
