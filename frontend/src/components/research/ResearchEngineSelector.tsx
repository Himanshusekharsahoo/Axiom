"use client";

import React from "react";
import type { ResearchEngineType } from "@/types/research";

interface ResearchEngineSelectorProps {
  value: ResearchEngineType;
  onChange: (engine: ResearchEngineType) => void;
  disabled?: boolean;
}

export function ResearchEngineSelector({
  value,
  onChange,
  disabled = false,
}: ResearchEngineSelectorProps) {
  return (
    <div className="space-y-2">
      <label className="block text-xs font-semibold text-slate-300">
        Research Engine Model
      </label>
      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
        {/* Native option */}
        <button
          type="button"
          disabled={disabled}
          onClick={() => onChange("native")}
          className={`flex flex-col text-left p-3.5 rounded-lg border transition-all ${
            value === "native"
              ? "border-emerald-500 bg-emerald-950/40 ring-1 ring-emerald-500"
              : "border-slate-800 bg-slate-900/60 hover:border-slate-700"
          } ${disabled ? "opacity-50 cursor-not-allowed" : "cursor-pointer"}`}
        >
          <div className="flex items-center justify-between w-full mb-1">
            <span className="text-sm font-bold text-slate-100 flex items-center gap-1.5">
              <span className="w-2 h-2 rounded-full bg-emerald-400" />
              AXIOM Native
            </span>
            <span className="text-[10px] uppercase font-mono px-1.5 py-0.5 rounded bg-emerald-900/60 text-emerald-300 border border-emerald-700/50">
              Recommended
            </span>
          </div>
          <p className="text-xs text-slate-400 mt-1">
            Independently owned multi-stage pipeline: perspective discovery, question generation, hybrid retrieval, synthesis, and reporting.
          </p>
        </button>

        {/* STORM option */}
        <button
          type="button"
          disabled={disabled}
          onClick={() => onChange("storm")}
          className={`flex flex-col text-left p-3.5 rounded-lg border transition-all ${
            value === "storm"
              ? "border-amber-500 bg-amber-950/40 ring-1 ring-amber-500"
              : "border-slate-800 bg-slate-900/60 hover:border-slate-700"
          } ${disabled ? "opacity-50 cursor-not-allowed" : "cursor-pointer"}`}
        >
          <div className="flex items-center justify-between w-full mb-1">
            <span className="text-sm font-bold text-slate-100 flex items-center gap-1.5">
              <span className="w-2 h-2 rounded-full bg-amber-400" />
              AXIOM Native (legacy STORM)
            </span>
            <span className="text-[10px] uppercase font-mono px-1.5 py-0.5 rounded bg-slate-800 text-slate-400 border border-slate-700/50">
              Retired &bull; Stanford STORM
            </span>
          </div>
          <p className="text-xs text-slate-400 mt-1">
            Legacy Stanford STORM pipeline (retired in Phase E8-I). New research execution is supported exclusively on AXIOM Native.
          </p>
        </button>

        {/* Co-STORM option */}
        <button
          type="button"
          disabled={disabled}
          onClick={() => onChange("costorm")}
          className={`flex flex-col text-left p-3.5 rounded-lg border transition-all ${
            value === "costorm"
              ? "border-amber-500 bg-amber-950/40 ring-1 ring-amber-500"
              : "border-slate-800 bg-slate-900/60 hover:border-slate-700"
          } ${disabled ? "opacity-50 cursor-not-allowed" : "cursor-pointer"}`}
        >
          <div className="flex items-center justify-between w-full mb-1">
            <span className="text-sm font-bold text-slate-100 flex items-center gap-1.5">
              <span className="w-2 h-2 rounded-full bg-slate-500" />
              AXIOM Native (legacy Co-STORM)
            </span>
            <span className="text-[10px] uppercase font-mono px-1.5 py-0.5 rounded bg-slate-800 text-slate-400 border border-slate-700/50">
              Retired &bull; Stanford Co-STORM
            </span>
          </div>
          <p className="text-xs text-slate-400 mt-1">
            Legacy Stanford Co-STORM pipeline (retired in Phase E8-I). New research execution is supported exclusively on AXIOM Native.
          </p>
        </button>
      </div>

      {value !== "native" && (
        <div className="flex items-center gap-2 p-2.5 rounded-lg border border-amber-800/60 bg-amber-950/30 text-amber-300 text-xs mt-2">
          <span className="font-semibold uppercase tracking-wider text-[10px] bg-amber-900/80 px-1.5 py-0.5 rounded border border-amber-700/50">
            Retired
          </span>
          <span>
            Legacy research engines (Stanford STORM and Co-STORM) have been retired. Submissions targeting legacy engines are rejected; please select AXIOM Native.
          </span>
        </div>
      )}
    </div>
  );
}
