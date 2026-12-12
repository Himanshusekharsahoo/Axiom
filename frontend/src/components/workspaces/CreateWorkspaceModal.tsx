"use client";

import React, { useState, useEffect, useRef } from "react";
import { X, Lock, Users, Sparkles, FolderPlus, AlertCircle } from "lucide-react";
import { workspacesApi } from "@/lib/api/workspaces";
import { Spinner } from "@/components/ui/Spinner";
import type { Workspace } from "@/types/workspace";

interface CreateWorkspaceModalProps {
  isOpen: boolean;
  onClose: () => void;
  onSuccess: (newWs: Workspace) => void;
  onError: (errMessage: string) => void;
}

export function CreateWorkspaceModal({
  isOpen,
  onClose,
  onSuccess,
  onError,
}: CreateWorkspaceModalProps) {
  const [name, setName] = useState("");
  const [objective, setObjective] = useState("");
  const [visibility, setVisibility] = useState<"private" | "shared">("private");
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const nameInputRef = useRef<HTMLInputElement>(null);

  // Auto-focus input on open and handle Escape key
  useEffect(() => {
    if (isOpen) {
      setName("");
      setObjective("");
      setVisibility("private");
      setErrorMessage(null);
      setIsSubmitting(false);
      setTimeout(() => {
        nameInputRef.current?.focus();
      }, 50);
    }
  }, [isOpen]);

  useEffect(() => {
    if (!isOpen) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !isSubmitting) {
        onClose();
      }
    };
    document.addEventListener("keydown", handleKeyDown);
    return () => document.removeEventListener("keydown", handleKeyDown);
  }, [isOpen, isSubmitting, onClose]);

  if (!isOpen) return null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrorMessage(null);

    const trimmedName = name.trim();
    if (!trimmedName) {
      setErrorMessage("Please enter a research workspace or topic name.");
      nameInputRef.current?.focus();
      return;
    }

    if (trimmedName.length > 255) {
      setErrorMessage("Workspace name must not exceed 255 characters.");
      return;
    }

    if (objective.trim().length > 500) {
      setErrorMessage("Research objective must not exceed 500 characters.");
      return;
    }

    setIsSubmitting(true);

    try {
      // In AXIOM backend, shared workspaces associate with organization_id if applicable.
      // Private workspaces use organization_id = null.
      const payload = {
        name: trimmedName,
        description: objective.trim() || undefined,
        organization_id: null, // Private personal container or team container
      };

      const newWorkspace = await workspacesApi.createWorkspace(payload);
      onSuccess(newWorkspace);
      onClose();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to create research workspace.";
      setErrorMessage(msg);
      onError(msg);
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/65 backdrop-blur-md"
      role="dialog"
      aria-modal="true"
      aria-labelledby="create-workspace-title"
    >
      <div className="relative w-full max-w-[480px] rounded-2xl bg-[#10121A]/95 backdrop-blur-xl border border-white/10 shadow-2xl overflow-hidden axiom-modal-animate outline-none">
        {/* Top Accent: Halftone Pattern & Midnight Indigo Gradient */}
        <div
          className="absolute top-0 left-0 right-0 h-[145px] pointer-events-none select-none overflow-hidden"
          aria-hidden="true"
          style={{
            maskImage: "linear-gradient(to bottom, black 35%, transparent 100%)",
            WebkitMaskImage: "linear-gradient(to bottom, black 35%, transparent 100%)",
          }}
        >
          {/* Halftone Dotted Grid */}
          <div
            className="absolute inset-0 opacity-80"
            style={{
              backgroundImage: "radial-gradient(rgba(195, 203, 255, 0.18) 1px, transparent 1px)",
              backgroundSize: "11px 11px",
            }}
          />
          {/* Midnight Indigo Gradient Wash */}
          <div className="absolute inset-0 bg-gradient-to-b from-[rgba(23,27,67,0.68)] via-[rgba(23,27,67,0.3)] to-transparent" />
        </div>

        {/* Top Inner Hairline Highlight */}
        <div className="relative h-[1px] w-full bg-gradient-to-r from-transparent via-[#665BFF]/50 to-transparent" />

        <div className="relative z-10 p-6 space-y-5">
          {/* Header */}
          <div className="flex items-start justify-between">
            <div className="flex items-start gap-3">
              <div className="w-9 h-9 rounded-xl bg-white/[0.06] border border-white/[0.14] flex items-center justify-center text-[#8A82FF] shrink-0 mt-0.5">
                <FolderPlus className="w-4 h-4" />
              </div>
              <div className="space-y-0.5">
                <h2
                  id="create-workspace-title"
                  className="text-[17px] font-semibold text-[#F5F5F7] tracking-tight"
                >
                  Create Topic Workspace
                </h2>
                <p className="text-[13px] text-[#9295A3] leading-relaxed">
                  Establish a dedicated environment for research inquiries and reports.
                </p>
              </div>
            </div>
            <button
              type="button"
              onClick={onClose}
              disabled={isSubmitting}
              className="text-[#9295A3] hover:text-[#F5F5F7] p-1.5 rounded-lg hover:bg-white/[0.06] transition-colors focus:outline-none focus:ring-1 focus:ring-[#665BFF]/40 disabled:opacity-50"
              aria-label="Close dialog"
            >
              <X className="w-4 h-4" />
            </button>
          </div>

          {/* Form */}
          <form onSubmit={handleSubmit} className="space-y-4" noValidate>
            {errorMessage && (
              <div
                role="alert"
                className="p-3.5 rounded-xl bg-rose-500/[0.08] border border-rose-500/25 border-l-2 border-l-rose-400 flex items-start gap-2.5 text-rose-300 text-[13px] leading-snug"
              >
                <AlertCircle className="w-4 h-4 text-rose-400 shrink-0 mt-0.5" />
                <span className="flex-1">{errorMessage}</span>
              </div>
            )}

            {/* Field 1: Name */}
            <div className="space-y-1.5">
              <label
                htmlFor="workspace-name-input"
                className="block text-xs font-medium text-[#F5F5F7]"
              >
                Workspace / Research Topic Name <span className="text-[#665BFF]">*</span>
              </label>
              <input
                ref={nameInputRef}
                id="workspace-name-input"
                type="text"
                required
                maxLength={255}
                disabled={isSubmitting}
                placeholder="e.g. Neuro-Symbolic Reasoning Benchmarks"
                value={name}
                onChange={(e) => {
                  setName(e.target.value);
                  if (errorMessage) setErrorMessage(null);
                }}
                className="w-full bg-[#14161F] border border-white/10 rounded-[10px] px-3.5 py-2.5 text-[13.5px] text-[#F5F5F7] placeholder:text-[#5E6273] focus:outline-none focus:border-[#665BFF]/65 focus:ring-2 focus:ring-[#5145FF]/20 transition-all disabled:opacity-50"
              />
            </div>

            {/* Field 2: Research Objective */}
            <div className="space-y-1.5">
              <div className="flex justify-between items-center">
                <label
                  htmlFor="workspace-objective-input"
                  className="block text-xs font-medium text-[#F5F5F7]"
                >
                  Research Objective <span className="text-[#9295A3] font-normal">(Optional)</span>
                </label>
                <span className="font-mono text-[11px] text-[#9295A3]">
                  {objective.length} / 500
                </span>
              </div>
              <textarea
                id="workspace-objective-input"
                rows={3}
                maxLength={500}
                disabled={isSubmitting}
                placeholder="e.g. Investigating formal verification pipelines, test coverage, and mathematical proof validation..."
                value={objective}
                onChange={(e) => {
                  setObjective(e.target.value);
                  if (errorMessage) setErrorMessage(null);
                }}
                className="w-full bg-[#14161F] border border-white/10 rounded-[10px] px-3.5 py-2.5 text-[13.5px] text-[#F5F5F7] placeholder:text-[#5E6273] focus:outline-none focus:border-[#665BFF]/65 focus:ring-2 focus:ring-[#5145FF]/20 transition-all resize-none disabled:opacity-50"
              />
            </div>

            {/* Field 3: Visibility & Access Cards */}
            <div className="space-y-1.5">
              <span className="block text-xs font-medium text-[#F5F5F7]">
                Visibility & Access
              </span>
              <div className="grid grid-cols-2 gap-3" role="radiogroup">
                {/* Private Card */}
                <button
                  type="button"
                  role="radio"
                  aria-checked={visibility === "private"}
                  disabled={isSubmitting}
                  onClick={() => setVisibility("private")}
                  className={`p-3.5 rounded-xl border text-left transition-all flex flex-col justify-between ${
                    visibility === "private"
                      ? "border-[#665BFF]/55 bg-[#5145FF]/[0.12] ring-1 ring-[#665BFF]/30 shadow-inner"
                      : "border-white/[0.08] bg-[#14161F]/80 hover:border-white/[0.16]"
                  } disabled:opacity-50`}
                >
                  <div className="flex items-center justify-between mb-1">
                    <span className="flex items-center gap-1.5 font-medium text-xs text-[#F5F5F7]">
                      <Lock className="w-3.5 h-3.5 text-slate-400" />
                      Private
                    </span>
                    <span
                      className={`w-3.5 h-3.5 rounded-full border flex items-center justify-center transition-colors ${
                        visibility === "private"
                          ? "border-[#665BFF] bg-[#665BFF]"
                          : "border-white/20 bg-transparent"
                      }`}
                    >
                      {visibility === "private" && (
                        <span className="w-1.5 h-1.5 rounded-full bg-white" />
                      )}
                    </span>
                  </div>
                  <p className="text-[11px] text-[#9295A3] leading-snug">
                    Personal workspace. Only you can view and launch research.
                  </p>
                </button>

                {/* Shared Card */}
                <button
                  type="button"
                  role="radio"
                  aria-checked={visibility === "shared"}
                  disabled={isSubmitting}
                  onClick={() => setVisibility("shared")}
                  className={`p-3.5 rounded-xl border text-left transition-all flex flex-col justify-between ${
                    visibility === "shared"
                      ? "border-[#665BFF]/55 bg-[#5145FF]/[0.12] ring-1 ring-[#665BFF]/30 shadow-inner"
                      : "border-white/[0.08] bg-[#14161F]/80 hover:border-white/[0.16]"
                  } disabled:opacity-50`}
                >
                  <div className="flex items-center justify-between mb-1">
                    <span className="flex items-center gap-1.5 font-medium text-xs text-[#F5F5F7]">
                      <Users className="w-3.5 h-3.5 text-[#8A82FF]" />
                      Shared
                    </span>
                    <span
                      className={`w-3.5 h-3.5 rounded-full border flex items-center justify-center transition-colors ${
                        visibility === "shared"
                          ? "border-[#665BFF] bg-[#665BFF]"
                          : "border-white/20 bg-transparent"
                      }`}
                    >
                      {visibility === "shared" && (
                        <span className="w-1.5 h-1.5 rounded-full bg-white" />
                      )}
                    </span>
                  </div>
                  <p className="text-[11px] text-[#9295A3] leading-snug">
                    Team collaboration. Accessible to authorized organization members.
                  </p>
                </button>
              </div>
            </div>

            {/* Modal Actions */}
            <div className="flex items-center justify-end gap-2.5 pt-4 border-t border-white/[0.07]">
              <button
                type="button"
                onClick={onClose}
                disabled={isSubmitting}
                className="px-4 py-2 rounded-[10px] border border-white/[0.09] bg-[#14161F]/70 text-[13px] font-medium text-[#9295A3] hover:text-[#F5F5F7] hover:bg-white/[0.06] transition-colors focus:outline-none focus:ring-1 focus:ring-[#665BFF]/30 disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={isSubmitting}
                className="axiom-primary-cta px-4 py-2 rounded-[10px] text-[13px] font-medium text-white inline-flex items-center gap-2 shadow-[0_8px_22px_-4px_rgba(81,69,255,0.45)] focus:outline-none focus:ring-2 focus:ring-[#665BFF]/50 disabled:opacity-50"
              >
                {isSubmitting ? (
                  <>
                    <Spinner size="sm" className="w-3.5 h-3.5 text-white" />
                    <span>Creating Workspace...</span>
                  </>
                ) : (
                  <>
                    <Sparkles className="w-3.5 h-3.5" aria-hidden="true" />
                    <span>Create Workspace</span>
                  </>
                )}
              </button>
            </div>
          </form>
        </div>
      </div>
    </div>
  );
}
