"use client";

import React from "react";
import { Plus, Sparkles, FolderKanban } from "lucide-react";

interface WorkspaceEmptyStateProps {
  onCreateClick: () => void;
}

export function WorkspaceEmptyState({ onCreateClick }: WorkspaceEmptyStateProps) {
  return (
    <div className="rounded-2xl bg-[#10121A] border border-white/[0.08] p-8 sm:p-12 text-center max-w-xl mx-auto shadow-2xl space-y-6">
      <div className="w-14 h-14 mx-auto rounded-2xl bg-[#171B43]/80 border border-[#665BFF]/30 flex items-center justify-center text-[#665BFF] shadow-lg shadow-[#4938F5]/20">
        <FolderKanban className="w-7 h-7" aria-hidden="true" />
      </div>

      <div className="space-y-2">
        <h2 className="text-xl font-bold text-[#F5F5F7] tracking-tight">
          No Research Workspaces Yet
        </h2>
        <p className="text-xs sm:text-sm text-[#9295A3] leading-relaxed max-w-md mx-auto">
          Workspaces organize your autonomous research investigations, ingested source
          documents, and synthesis reports into focused intelligence environments.
        </p>
      </div>

      <div className="pt-2">
        <button
          type="button"
          onClick={onCreateClick}
          className="axiom-primary-cta px-5 py-2.5 rounded-xl text-xs sm:text-sm font-semibold text-white inline-flex items-center gap-2 shadow-lg shadow-[#4938F5]/30 focus:outline-none focus:ring-2 focus:ring-[#665BFF]/50"
        >
          <Plus className="w-4 h-4" aria-hidden="true" />
          <span>Create Your First Workspace</span>
        </button>
      </div>
    </div>
  );
}
