"use client";

import React from "react";
import { Search, RotateCcw } from "lucide-react";

interface WorkspaceNoResultsStateProps {
  searchQuery: string;
  activeFilter: string;
  onClear: () => void;
}

export function WorkspaceNoResultsState({
  searchQuery,
  activeFilter,
  onClear,
}: WorkspaceNoResultsStateProps) {
  return (
    <div className="rounded-2xl bg-[#10121A] border border-white/[0.08] p-8 sm:p-12 text-center max-w-lg mx-auto shadow-2xl space-y-5">
      <div className="w-12 h-12 mx-auto rounded-xl bg-white/[0.04] border border-white/[0.08] flex items-center justify-center text-[#9295A3]">
        <Search className="w-5 h-5" aria-hidden="true" />
      </div>

      <div className="space-y-1.5">
        <h2 className="text-lg font-bold text-[#F5F5F7]">No workspaces found</h2>
        <p className="text-xs text-[#9295A3] leading-relaxed max-w-sm mx-auto">
          {searchQuery ? (
            <>
              No research workspaces matched &ldquo;
              <span className="text-[#F5F5F7] font-medium">{searchQuery}</span>&rdquo;
              {activeFilter !== "all" ? ` under the ${activeFilter} filter` : ""}.
            </>
          ) : (
            `No workspaces currently match the active "${activeFilter}" filter.`
          )}
        </p>
      </div>

      <div className="pt-1">
        <button
          type="button"
          onClick={onClear}
          className="px-4 py-2 rounded-xl bg-white/[0.04] border border-white/[0.08] text-xs font-medium text-[#F5F5F7] hover:bg-white/[0.08] inline-flex items-center gap-2 transition-colors focus:outline-none focus:ring-1 focus:ring-[#665BFF]/40"
        >
          <RotateCcw className="w-3.5 h-3.5 text-[#9295A3]" />
          <span>Clear Search &amp; Filters</span>
        </button>
      </div>
    </div>
  );
}
