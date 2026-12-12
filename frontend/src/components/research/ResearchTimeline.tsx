"use client";

import React from "react";
import { TimelineEvent } from "./TimelineEvent";
import { ConnectionStatus } from "./ConnectionStatus";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { Spinner } from "@/components/ui/Spinner";
import { isActiveResearchJobStatus } from "@/types/research";
import type {
  ParsedTimelineEvent,
  ConnectionStatusType,
  ResearchJobStatus,
} from "@/types/research";

interface ResearchTimelineProps {
  events: ParsedTimelineEvent[];
  connectionStatus: ConnectionStatusType;
  isHistoryExpired: boolean;
  error?: string | null;
  jobStatus?: ResearchJobStatus;
  onReloadStream?: () => void;
  onReconnect?: () => void;
  className?: string;
}

export function ResearchTimeline({
  events,
  connectionStatus,
  isHistoryExpired,
  error,
  jobStatus,
  onReloadStream,
  onReconnect,
  className = "",
}: ResearchTimelineProps) {
  const showAuthBanner = connectionStatus === "auth_required";
  const showForbiddenBanner = connectionStatus === "forbidden";
  const showUnavailableBanner = connectionStatus === "unavailable";
  const showConnectionLost =
    isActiveResearchJobStatus(jobStatus) &&
    connectionStatus === "disconnected";

  return (
    <div className={`space-y-4 ${className}`}>
      {/* Timeline Controls Header */}
      <div className="flex items-center justify-between border-b border-slate-800 pb-3">
        <div className="flex items-center space-x-2">
          <h3 className="text-sm font-bold text-slate-200">
            Execution Timeline
          </h3>
          <span className="text-xs text-slate-400 font-mono">
            ({events.length} event{events.length === 1 ? "" : "s"})
          </span>
        </div>

        <div className="flex items-center space-x-2">
          <ConnectionStatus status={connectionStatus} jobStatus={jobStatus} />
        </div>
      </div>

      {/* Authentication Error Banner */}
      {showAuthBanner && (
        <Alert variant="danger" title="Authentication Required">
          <p className="text-xs text-red-200">Your session has expired or authentication is required to view this event stream. Please sign in again.</p>
        </Alert>
      )}

      {/* Authorization Error Banner */}
      {showForbiddenBanner && (
        <Alert variant="danger" title="Access Denied">
          <p className="text-xs text-red-200">You do not have permission to access this research event stream.</p>
        </Alert>
      )}

      {/* Unavailable / Exhausted Retry Banner */}
      {showConnectionLost && (
        <Alert variant="warning" title="Live connection lost">
          <p className="mb-2 text-xs text-amber-200">
            Research may still be running. Reconnect to receive the latest progress updates.
            {isHistoryExpired && " Earlier stream events may have expired; current job state will continue to be reconciled."}
          </p>
          {onReconnect && (
            <Button size="sm" variant="neutralSecondary" onClick={onReconnect} className="text-xs">
              Reconnect
            </Button>
          )}
        </Alert>
      )}

      {/* Unavailable / Exhausted Retry Banner */}
      {showUnavailableBanner && !showConnectionLost && (
        <Alert variant="warning" title="Event Stream Unavailable">
          <p className="text-xs text-amber-200 mb-2">
            The live event stream is currently unavailable. Research status will continue to be checked.
          </p>
          {onReloadStream && !showConnectionLost && (
            <Button
              size="sm"
              variant="neutralPrimary"
              onClick={onReloadStream}
              className="text-xs"
            >
              Retry Connection
            </Button>
          )}
        </Alert>
      )}

      {/* Reconnecting Warning Banner when transient error happened */}
      {connectionStatus === "reconnecting" && (
        <Alert variant="warning" title="Reconnecting to Event Stream">
          <p className="text-xs text-amber-200">Attempting to restore the live connection. Research may still be running.</p>
        </Alert>
      )}

      {/* History Expired Banner */}
      {isHistoryExpired && !showConnectionLost && (
        <Alert variant="warning" title="Event Stream History Expired (HTTP 410)">
          <p className="text-xs text-amber-200 mb-2">
            The requested Redis Streams event cursor has exceeded the retention threshold. Earlier progress events may no longer be available in live memory, but the current job status and compiled reports remain intact.
          </p>
          {onReloadStream && !showConnectionLost && (
            <Button
              size="sm"
              variant="neutralPrimary"
              onClick={onReloadStream}
              className="text-xs"
            >
              Reset Stream Cursor &amp; Reconnect
            </Button>
          )}
        </Alert>
      )}

      {/* Events List */}
      {events.length === 0 ? (
        <div className="py-12 flex flex-col items-center justify-center text-center space-y-3 bg-slate-900/40 rounded-lg border border-slate-800/60 p-6">
          {connectionStatus === "connecting" || connectionStatus === "reconnecting" ? (
            <>
              <Spinner size="md" className="text-blue-500" />
              <p className="text-xs text-slate-400 font-medium">
                {connectionStatus === "reconnecting"
                  ? "Reconnecting to live event stream..."
                  : "Establishing live connection to event stream..."}
              </p>
            </>
          ) : connectionStatus === "auth_required" ||
            connectionStatus === "forbidden" ||
            connectionStatus === "unavailable" ||
            connectionStatus === "expired" ? (
            <>
              <p className="text-xs text-slate-300 font-medium max-w-md">
                {error || "Unable to display live timeline events for this research job."}
              </p>
            </>
          ) : connectionStatus === "terminal" ? (
            <>
              <p className="text-xs text-slate-300 font-medium max-w-md">
                {jobStatus === "failed"
                  ? "Research job failed. No live stream events are currently available."
                  : jobStatus === "cancelled"
                  ? "Research job was cancelled. No live stream events are currently available."
                  : "Research job completed. Historical stream events are not currently cached, while your final status and report remain intact."}
              </p>
            </>
          ) : (
            <>
              <div className="w-8 h-8 rounded-full bg-slate-800 text-slate-400 flex items-center justify-center text-sm font-semibold">
                ⏳
              </div>
              <p className="text-xs text-slate-400 font-medium max-w-sm">
                No events streamed yet. Execution events will appear here in real-time as the research engine dispatches workers and queries search providers.
              </p>
            </>
          )}
        </div>
      ) : (
        <div className="pt-2 pl-2">
          {events.map((event, idx) => (
            <TimelineEvent
              key={event.streamId || `event-${idx}`}
              event={event}
              isLast={idx === events.length - 1}
            />
          ))}
        </div>
      )}
    </div>
  );
}
