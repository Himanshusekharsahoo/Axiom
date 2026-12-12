"use client";

import React, { useState, useEffect } from "react";
import { AlertTriangle, AlertCircle, X } from "lucide-react";
import { workspacesApi } from "@/lib/api/workspaces";
import { Spinner } from "@/components/ui/Spinner";
import type { Workspace } from "@/types/workspace";

interface DeleteWorkspaceDialogProps {
  workspace: Workspace | null;
  onClose: () => void;
  onSuccess: (deletedWsId: string) => void;
  onError: (errMessage: string) => void;
}

export function DeleteWorkspaceDialog({
  workspace,
  onClose,
  onSuccess,
  onError,
}: DeleteWorkspaceDialogProps) {
  const [isDeleting, setIsDeleting] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  useEffect(() => {
    if (workspace) {
      setErrorMessage(null);
      setIsDeleting(false);
    }
  }, [workspace]);

  useEffect(() => {
    if (!workspace) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !isDeleting) {
        onClose();
      }
    };
    document.addEventListener("keydown", handleKeyDown);
    return () => document.removeEventListener("keydown", handleKeyDown);
  }, [workspace, isDeleting, onClose]);

  if (!workspace) return null;

  const handleDelete = async () => {
    setIsDeleting(true);
    setErrorMessage(null);

    try {
      await workspacesApi.deleteWorkspace(workspace.id);
      onSuccess(workspace.id);
      onClose();
    } catch (err: unknown) {
      const msg =
        err instanceof Error
          ? err.message
          : "Workspace deletion failed or is not supported by the current server API.";
      setErrorMessage(msg);
      onError(msg);
    } finally {
      setIsDeleting(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/65 backdrop-blur-md"
      role="alertdialog"
      aria-modal="true"
      aria-labelledby="delete-dialog-title"
      aria-describedby="delete-dialog-desc"
    >
      <div className="relative w-full max-w-[420px] rounded-2xl bg-[#10121A]/95 backdrop-blur-xl border border-white/10 shadow-2xl overflow-hidden axiom-modal-animate outline-none">
        {/* Subtle Top Hairline Highlight */}
        <div className="h-[1px] w-full bg-gradient-to-r from-transparent via-rose-500/40 to-transparent" />

        <div className="p-6 space-y-4">
          {/* Header */}
          <div className="flex items-start justify-between">
            <div className="flex items-start gap-3">
              <div className="w-9 h-9 rounded-xl bg-rose-500/10 border border-rose-500/20 flex items-center justify-center text-rose-400 shrink-0 mt-0.5">
                <AlertTriangle className="w-4 h-4" />
              </div>
              <div>
                <h2
                  id="delete-dialog-title"
                  className="text-[17px] font-semibold text-[#F5F5F7] tracking-tight"
                >
                  Delete Workspace
                </h2>
                <div className="mt-1">
                  <span className="font-mono text-[11px] text-[#9295A3] bg-[#14161F] border border-white/[0.07] px-2 py-0.5 rounded-md inline-block">
                    ID: {workspace.id.length > 16 ? `${workspace.id.substring(0, 8)}...` : workspace.id}
                  </span>
                </div>
              </div>
            </div>

            <button
              type="button"
              onClick={onClose}
              disabled={isDeleting}
              className="text-[#9295A3] hover:text-[#F5F5F7] p-1.5 rounded-lg hover:bg-white/[0.06] transition-colors focus:outline-none focus:ring-1 focus:ring-[#665BFF]/40 disabled:opacity-50"
              aria-label="Cancel deletion"
            >
              <X className="w-4 h-4" />
            </button>
          </div>

          {/* Description / Confirmation Body */}
          <div
            id="delete-dialog-desc"
            className="text-[13px] text-[#9295A3] leading-relaxed space-y-2.5"
          >
            <p>
              Are you sure you want to delete{" "}
              <strong className="text-[#F5F5F7] font-semibold">
                &ldquo;{workspace.name}&rdquo;
              </strong>
              ?
            </p>
            <p className="text-[12px] text-[#9295A3]/90 leading-relaxed">
              This workspace will be removed from your active workspace list and team memberships will be deactivated. Historical research inquiries, documents, and generated reports will be preserved in the organization archive according to retention policies.
            </p>
          </div>

          {/* Error Banner */}
          {errorMessage && (
            <div
              role="alert"
              className="p-3.5 rounded-xl bg-rose-500/[0.08] border border-rose-500/25 border-l-2 border-l-rose-400 flex items-start gap-2.5 text-rose-300 text-[13px] leading-snug"
            >
              <AlertCircle className="w-4 h-4 text-rose-400 shrink-0 mt-0.5" />
              <span className="flex-1">{errorMessage}</span>
            </div>
          )}

          {/* Modal Actions */}
          <div className="flex items-center justify-end gap-2.5 pt-4 border-t border-white/[0.07]">
            <button
              type="button"
              onClick={onClose}
              disabled={isDeleting}
              className="px-4 py-2 rounded-[10px] border border-white/[0.09] bg-[#14161F]/70 text-[13px] font-medium text-[#9295A3] hover:text-[#F5F5F7] hover:bg-white/[0.06] transition-colors focus:outline-none focus:ring-1 focus:ring-[#665BFF]/30 disabled:opacity-50"
            >
              Cancel
            </button>
            <button
              type="button"
              onClick={handleDelete}
              disabled={isDeleting}
              className="px-4 py-2 rounded-[10px] bg-[#DC2626] hover:bg-[#B91C1C] text-white text-[13px] font-medium shadow-sm inline-flex items-center gap-1.5 transition-colors focus:outline-none focus:ring-2 focus:ring-rose-500/50 disabled:opacity-50"
            >
              {isDeleting ? (
                <>
                  <Spinner size="sm" className="w-3.5 h-3.5 text-white" />
                  <span>Deleting...</span>
                </>
              ) : (
                <span>Delete Workspace</span>
              )}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
