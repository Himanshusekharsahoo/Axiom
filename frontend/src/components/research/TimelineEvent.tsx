"use client";

import React, { useState } from "react";
import type { ParsedTimelineEvent } from "@/types/research";
import { EVENT_TYPES } from "@/types/research";

interface TimelineEventProps {
  event: ParsedTimelineEvent;
  isLast?: boolean;
}

export function TimelineEvent({ event, isLast = false }: TimelineEventProps) {
  const [showRawPayload, setShowRawPayload] = useState(false);

  // Determine icon and color scheme based on event type
  let markerColor = "bg-blue-500 ring-blue-900/60";
  let badgeLabel = "Event";

  if (event.eventType === EVENT_TYPES.SOURCE_DISCOVERED) {
    markerColor = "bg-emerald-500 ring-emerald-900/60";
    badgeLabel = "Source";
  } else if (
    event.eventType === EVENT_TYPES.STAGE_STARTED ||
    event.eventType === EVENT_TYPES.STAGE_PROGRESS ||
    event.eventType === EVENT_TYPES.STAGE_COMPLETED
  ) {
    markerColor = "bg-indigo-500 ring-indigo-900/60";
    badgeLabel = "Stage";
  } else if (event.eventType === EVENT_TYPES.ARTICLE_GENERATED) {
    markerColor = "bg-amber-500 ring-amber-900/60";
    badgeLabel = "Article";
  } else if (event.eventType === EVENT_TYPES.JOB_COMPLETED) {
    markerColor = "bg-emerald-400 ring-emerald-950";
    badgeLabel = "Success";
  } else if (event.eventType === EVENT_TYPES.JOB_FAILED) {
    markerColor = "bg-red-500 ring-red-950";
    badgeLabel = "Error";
  } else if (event.eventType === EVENT_TYPES.JOB_CANCELLED) {
    markerColor = "bg-slate-500 ring-slate-900";
    badgeLabel = "Cancelled";
  }

  const timeFormatted = new Date(event.timestamp).toLocaleTimeString();

  return (
    <div className="relative flex items-start space-x-3 text-xs">
      {/* Vertical connecting line */}
      {!isLast && (
        <span
          className="absolute left-2.5 top-6 -bottom-6 w-0.5 bg-slate-800"
          aria-hidden="true"
        />
      )}

      {/* Circle marker */}
      <div
        className={`relative z-10 flex h-5 w-5 flex-shrink-0 items-center justify-center rounded-full ring-4 ${markerColor}`}
      >
        <span className="h-1.5 w-1.5 rounded-full bg-white" />
      </div>

      {/* Content box */}
      <div className="flex-1 pb-6">
        <div className="flex flex-wrap items-center justify-between gap-1 mb-1">
          <div className="flex items-center space-x-2">
            <span className="text-[10px] font-mono px-1.5 py-0.2 rounded bg-slate-800 text-slate-400 border border-slate-700">
              #{event.sequence}
            </span>
            <span className="text-[10px] font-semibold uppercase text-slate-500">
              {badgeLabel}
            </span>
            <span className="font-semibold text-slate-200">
              {event.title}
            </span>
          </div>
          <span className="text-[11px] text-slate-500 font-mono">
            {timeFormatted}
          </span>
        </div>

        {event.details && (
          <p className="text-slate-400 text-xs mt-0.5 leading-relaxed">
            {event.details}
          </p>
        )}

        {/* Source URL link if source discovered */}
        {event.sourceUrl && (
          <div className="mt-1.5">
            <a
              href={event.sourceUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="text-xs text-blue-400 hover:text-blue-300 hover:underline flex items-center space-x-1"
            >
              <span className="truncate max-w-sm sm:max-w-md">
                🔗 {event.sourceTitle || event.sourceUrl}
              </span>
            </a>
          </div>
        )}

        {/* Payload inspector toggle */}
        <div className="mt-1.5">
          <button
            type="button"
            onClick={() => setShowRawPayload((prev) => !prev)}
            className="text-[10px] text-slate-500 hover:text-slate-300 transition-colors"
          >
            {showRawPayload ? "Hide details ▲" : "View payload ▼"}
          </button>

          {showRawPayload && (
            <pre className="mt-1 p-2 rounded bg-slate-950 border border-slate-800 text-[10px] text-slate-400 font-mono overflow-x-auto max-h-36">
              {JSON.stringify(event.rawPayload, null, 2)}
            </pre>
          )}
        </div>
      </div>
    </div>
  );
}
