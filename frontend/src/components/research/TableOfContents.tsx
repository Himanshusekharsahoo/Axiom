"use client";

import React from "react";
import { ListCollapse, ChevronRight, Bookmark } from "lucide-react";
import type { ParsedHeading } from "@/lib/research/citation-parser";

interface TableOfContentsProps {
  headings: ParsedHeading[];
  activeHeadingId?: string;
  onSelectHeading: (id: string) => void;
  isCollapsed?: boolean;
  onToggleCollapse?: () => void;
  className?: string;
}

export function TableOfContents({
  headings,
  activeHeadingId,
  onSelectHeading,
  isCollapsed = false,
  onToggleCollapse,
  className = "",
}: TableOfContentsProps) {
  if (isCollapsed) {
    return (
      <div className={`p-2 bg-slate-900/90 border border-slate-800 rounded-lg ${className}`}>
        <button
          type="button"
          onClick={onToggleCollapse}
          className="p-1.5 rounded hover:bg-slate-800 text-slate-400 hover:text-slate-200 transition-colors"
          title="Expand Table of Contents"
          aria-label="Expand Table of Contents"
        >
          <ListCollapse className="w-4 h-4" />
        </button>
      </div>
    );
  }

  return (
    <div
      className={`bg-slate-900/80 backdrop-blur border border-slate-800 rounded-xl p-4 flex flex-col max-h-[calc(100vh-160px)] sticky top-6 shadow-sm ${className}`}
    >
      <div className="flex items-center justify-between pb-3 border-b border-slate-800 mb-3">
        <div className="flex items-center space-x-2 text-xs font-semibold uppercase tracking-wider text-slate-300">
          <Bookmark className="w-3.5 h-3.5 text-indigo-400" />
          <span>Table of Contents</span>
        </div>
        {onToggleCollapse && (
          <button
            type="button"
            onClick={onToggleCollapse}
            className="text-slate-500 hover:text-slate-300 p-1 rounded hover:bg-slate-800 transition-colors text-xs"
            title="Collapse Table of Contents"
            aria-label="Collapse Table of Contents"
          >
            <ChevronRight className="w-3.5 h-3.5" />
          </button>
        )}
      </div>

      {headings.length === 0 ? (
        <p className="text-xs text-slate-500 py-3 italic">
          No structured section headings detected in report.
        </p>
      ) : (
        <nav className="space-y-1 overflow-y-auto pr-1 text-xs" aria-label="Table of contents">
          {headings.map((heading) => {
            const isActive = activeHeadingId === heading.id;
            return (
              <button
                key={heading.id}
                type="button"
                onClick={() => onSelectHeading(heading.id)}
                className={`w-full text-left truncate transition-colors py-1.5 px-2 rounded-md ${
                  isActive
                    ? "bg-indigo-950/60 text-indigo-300 font-semibold border-l-2 border-indigo-500"
                    : "text-slate-400 hover:text-slate-200 hover:bg-slate-800/60"
                } ${
                  heading.level === 1
                    ? "font-medium text-slate-200"
                    : heading.level === 2
                    ? "pl-3 text-slate-300"
                    : "pl-5 text-slate-400 text-[11px]"
                }`}
                title={heading.text}
              >
                {heading.text}
              </button>
            );
          })}
        </nav>
      )}
    </div>
  );
}
