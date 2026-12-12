"use client";

import React, { useState, useEffect, useRef } from "react";
import { X, Edit2 } from "lucide-react";
import { workspacesApi } from "@/lib/api/workspaces";
import { Spinner } from "@/components/ui/Spinner";
import type { Workspace } from "@/types/workspace";

interface RenameWorkspaceModalProps {
  workspace: Workspace | null;
  onClose: () => void;
  onSuccess: (updatedWs: Workspace) => void;
  onError: (errMessage: string) => void;
}

export function RenameWorkspaceModal({
  workspace,
  onClose,
  onSuccess,
  onError,
}: RenameWorkspaceModalProps) {
  const [name, setName] = useState("");
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (workspace) {
      setName(workspace.name);
      setErrorMessage(null);
      setIsSubmitting(false);
      setTimeout(() => {
        inputRef.current?.focus();
        inputRef.current?.select();
      }, 50);
    }
  }, [workspace]);

  useEffect(() => {
    if (!workspace) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !isSubmitting) {
        onClose();
      }
    };
    document.addEventListener("keydown", handleKeyDown);
    return () => document.removeEventListener("keydown", handleKeyDown);
  }, [workspace, isSubmitting, onClose]);

  if (!workspace) return null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrorMessage(null);

    const trimmed = name.trim();
    if (!trimmed) {
      setErrorMessage("Workspace name cannot be empty.");
      inputRef.current?.focus();
      return;
    }

    if (trimmed === workspace.name) {
      onClose();
      return;
    }

    setIsSubmitting(true);
    try {
      const updated = await workspacesApi.updateWorkspace(workspace.id, {
        name: trimmed,
        description: workspace.description || undefined,
      });
      onSuccess(updated);
      onClose();
    } catch (err: unknown) {
      const msg =
        err instanceof Error
          ? err.message
          : "Workspace renaming failed or is not supported by the current server API.";
      setErrorMessage(msg);
      onError(msg);
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/75 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-labelledby="rename-workspace-title"
    >
      <div className="relative w-full max-w-md rounded-2xl bg-[#10121A] border border-white/[0.08] shadow-2xl overflow-hidden axiom-modal-animate">
        <div className="h-[1px] w-full bg-gradient-to-r from-transparent via-[#4938F5]/80 to-transparent" />

        <div className="p-6 space-y-4">
          <div className="flex items-start justify-between">
            <div className="space-y-1">
              <div className="flex items-center gap-1.5">
                <Edit2 className="w-4 h-4 text-[#665BFF]" />
                <h2
                  id="rename-workspace-title"
                  className="text-base font-bold text-[#F5F5F7] tracking-tight"
                >
                  Rename Workspace
                </h2>
              </div>
              <p className="text-xs text-[#9295A3]">
                Update the display title for &ldquo;{workspace.name}&rdquo;.
              </p>
            </div>
            <button
              type="button"
              onClick={onClose}
              disabled={isSubmitting}
              className="text-[#9295A3] hover:text-[#F5F5F7] p-1 rounded-lg hover:bg-white/[0.06] transition-colors disabled:opacity-50"
              aria-label="Close dialog"
            >
              <X className="w-4 h-4" />
            </button>
          </div>

          <form onSubmit={handleSubmit} className="space-y-4" noValidate>
            {errorMessage && (
              <div
                role="alert"
                className="p-3 rounded-xl bg-red-500/10 border border-red-500/20 text-red-400 text-xs leading-relaxed"
              >
                {errorMessage}
              </div>
            )}

            <div className="space-y-1.5">
              <label
                htmlFor="rename-workspace-input"
                className="block text-xs font-medium text-[#F5F5F7]"
              >
                New Name
              </label>
              <input
                ref={inputRef}
                id="rename-workspace-input"
                type="text"
                required
                maxLength={255}
                disabled={isSubmitting}
                value={name}
                onChange={(e) => {
                  setName(e.target.value);
                  if (errorMessage) setErrorMessage(null);
                }}
                className="w-full bg-[#14161F] border border-white/[0.08] rounded-xl px-3.5 py-2.5 text-xs text-[#F5F5F7] placeholder:text-[#9295A3]/60 focus:outline-none focus:border-[#665BFF]/80 focus:ring-1 focus:ring-[#665BFF]/40 transition-all disabled:opacity-50"
              />
            </div>

            <div className="flex items-center justify-end gap-2.5 pt-2 border-t border-white/[0.06]">
              <button
                type="button"
                onClick={onClose}
                disabled={isSubmitting}
                className="px-4 py-2 rounded-xl border border-white/[0.08] bg-white/[0.02] text-xs font-medium text-[#9295A3] hover:text-[#F5F5F7] hover:bg-white/[0.06] transition-colors disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={isSubmitting}
                className="axiom-primary-cta px-4 py-2 rounded-xl text-xs font-semibold text-white inline-flex items-center gap-2 disabled:opacity-50"
              >
                {isSubmitting ? (
                  <>
                    <Spinner size="sm" className="w-3.5 h-3.5 text-white" />
                    <span>Saving...</span>
                  </>
                ) : (
                  <span>Save Changes</span>
                )}
              </button>
            </div>
          </form>
        </div>
      </div>
    </div>
  );
}
