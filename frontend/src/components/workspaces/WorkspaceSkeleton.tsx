"use client";

import React from "react";

export function WorkspaceSkeleton() {
  return (
    <div
      className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-6"
      aria-label="Loading research workspaces"
    >
      {[1, 2, 3, 4, 5, 6].map((idx) => (
        <div
          key={idx}
          className="rounded-2xl bg-[#10121A] border border-white/[0.06] p-6 space-y-5 animate-pulse"
        >
          {/* Top row */}
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2.5">
              <div className="w-8 h-8 rounded-lg bg-white/[0.05]" />
              <div className="w-16 h-4 rounded-full bg-white/[0.05]" />
            </div>
            <div className="w-6 h-6 rounded bg-white/[0.04]" />
          </div>

          {/* Middle */}
          <div className="space-y-2.5 pt-1">
            <div className="w-3/4 h-5 rounded bg-white/[0.08]" />
            <div className="space-y-1.5">
              <div className="w-full h-3 rounded bg-white/[0.04]" />
              <div className="w-5/6 h-3 rounded bg-white/[0.04]" />
            </div>
          </div>

          {/* Footer */}
          <div className="border-t border-white/[0.05] pt-4 flex items-center justify-between">
            <div className="flex gap-3">
              <div className="w-14 h-3 rounded bg-white/[0.04]" />
              <div className="w-14 h-3 rounded bg-white/[0.04]" />
            </div>
            <div className="w-24 h-3.5 rounded bg-white/[0.06]" />
          </div>
        </div>
      ))}
    </div>
  );
}
