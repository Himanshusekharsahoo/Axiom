"use client";

import { useEffect, useRef, useState, useCallback } from "react";
import { SSEParser, type RawSSEEvent } from "./parser";
import { useAuthStore } from "@/lib/auth-store";
import { coordinateTokenRefresh } from "@/lib/auth-sync";
import {
  isActiveResearchJobStatus,
  type EventEnvelope,
  type ParsedTimelineEvent,
  type ConnectionStatusType,
  type ResearchJobStatus,
} from "@/types/research";
import { EVENT_TYPES } from "@/types/research";

interface UseResearchStreamOptions {
  workspaceId: string;
  jobId: string;
  initialStatus?: ResearchJobStatus;
  enabled?: boolean;
  onEvent?: (event: ParsedTimelineEvent) => void;
  onTerminalStatus?: (status: ResearchJobStatus) => void;
}

const HEARTBEAT_WATCHDOG_MS = 40_000; // Backend emits heartbeats every 15s; 40s detects dead connection
const MAX_BACKOFF_MS = 15_000;
const INITIAL_BACKOFF_MS = 1_000;
export const MAX_SSE_RETRIES = 5;

const TERMINAL_STATUSES: ReadonlySet<ResearchJobStatus> = new Set([
  "completed",
  "failed",
  "cancelled",
]);

function isTerminalJobStatus(status?: ResearchJobStatus): status is ResearchJobStatus {
  return !!status && TERMINAL_STATUSES.has(status);
}

function parseRetryAfterMs(headerValue: string | null): number | null {
  if (!headerValue) return null;
  const trimmed = headerValue.trim();
  if (/^\d+$/.test(trimmed)) {
    const seconds = Number.parseInt(trimmed, 10);
    if (Number.isFinite(seconds) && seconds >= 0) {
      return Math.min(Math.max(seconds * 1000, 1_000), 60_000);
    }
  }
  const targetMs = Date.parse(trimmed);
  if (!Number.isNaN(targetMs)) {
    const delta = targetMs - Date.now();
    return Math.min(Math.max(delta, 1_000), 60_000);
  }
  return null;
}

function extractErrorDetail(rawText: string, fallback: string): string {
  try {
    const parsed = JSON.parse(rawText);
    if (parsed && typeof parsed.detail === "string" && parsed.detail.trim()) {
      return parsed.detail;
    }
  } catch {
    // Check SSE formatted payload: data: {...}
    const dataMatch = rawText.match(/^data:\s*(.+)$/m);
    if (dataMatch) {
      try {
        const inner = JSON.parse(dataMatch[1]);
        if (inner && typeof inner.detail === "string" && inner.detail.trim()) {
          return inner.detail;
        }
      } catch {
        // Ignore parse failures
      }
    }
  }
  return fallback;
}

export function useResearchStream({
  workspaceId,
  jobId,
  initialStatus,
  enabled = true,
  onEvent,
  onTerminalStatus,
}: UseResearchStreamOptions) {
  const [events, setEvents] = useState<ParsedTimelineEvent[]>([]);
  const [connectionStatus, setConnectionStatus] = useState<ConnectionStatusType>(() => {
    if (isTerminalJobStatus(initialStatus)) {
      return "terminal";
    }
    return enabled ? "connecting" : "disconnected";
  });
  const [isHistoryExpired, setIsHistoryExpired] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const lastEventIdRef = useRef<string | null>(null);
  const seenEventIdsRef = useRef<Set<string>>(new Set());
  const abortControllerRef = useRef<AbortController | null>(null);
  const watchdogTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const retryCountRef = useRef(0);
  const isTerminalRef = useRef(isTerminalJobStatus(initialStatus));
  const terminalReplayAttemptedRef = useRef(false);
  const connectionStatusRef = useRef<ConnectionStatusType>(connectionStatus);
  const onEventRef = useRef(onEvent);
  const onTerminalStatusRef = useRef(onTerminalStatus);
  const terminalNotifiedRef = useRef(false);
  const terminalReconcileEventRef = useRef<string | null>(null);
  const authoritativeStatusRef = useRef(initialStatus);
  authoritativeStatusRef.current = initialStatus;
  const previousStatusRef = useRef(initialStatus);
  const prevJobIdRef = useRef(jobId);
  const prevWorkspaceIdRef = useRef(workspaceId);

  useEffect(() => {
    connectionStatusRef.current = connectionStatus;
  }, [connectionStatus]);

  // Keep callback refs current so connect does not depend on their identity,
  // preventing unstable inline callbacks from triggering unnecessary reconnects.
  useEffect(() => {
    onEventRef.current = onEvent;
    onTerminalStatusRef.current = onTerminalStatus;
  }, [onEvent, onTerminalStatus]);

  // Reset cursor/event/terminal state when the component is reused for a different
  // job or workspace so stale data never leaks across job/workspace boundaries.
  useEffect(() => {
    if (prevJobIdRef.current !== jobId || prevWorkspaceIdRef.current !== workspaceId) {
      lastEventIdRef.current = null;
      seenEventIdsRef.current.clear();
      isTerminalRef.current = isTerminalJobStatus(initialStatus);
      terminalReplayAttemptedRef.current = false;
      terminalNotifiedRef.current = false;
      terminalReconcileEventRef.current = null;
      setEvents([]);
      setIsHistoryExpired(false);
      setError(null);
      prevJobIdRef.current = jobId;
      prevWorkspaceIdRef.current = workspaceId;
    }
  }, [jobId, workspaceId, initialStatus]);

  const clearTimers = useCallback(() => {
    if (watchdogTimerRef.current) {
      clearTimeout(watchdogTimerRef.current);
      watchdogTimerRef.current = null;
    }
    if (reconnectTimerRef.current) {
      clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = null;
    }
  }, []);

  const resetWatchdog = useCallback(() => {
    if (watchdogTimerRef.current) {
      clearTimeout(watchdogTimerRef.current);
    }
    watchdogTimerRef.current = setTimeout(() => {
      if (!isTerminalRef.current && connectionStatusRef.current === "connected") {
        console.warn("SSE connection watchdog timeout. Reconnecting...");
        abortControllerRef.current?.abort();
      }
    }, HEARTBEAT_WATCHDOG_MS);
  }, []);

  const normalizeEvent = useCallback(
    (raw: RawSSEEvent): ParsedTimelineEvent | null => {
      if (!raw.data) return null;

      let envelope: Partial<EventEnvelope> = {};
      try {
        envelope = JSON.parse(raw.data);
      } catch {
        envelope = {
          event_type: raw.event,
          payload: { text: raw.data },
        };
      }

      const eventType = raw.event || envelope.event_type || "message";
      const payload = envelope.payload || {};
      const streamId = raw.id || envelope.event_id || `evt-${Date.now()}-${Math.random()}`;

      if (seenEventIdsRef.current.has(streamId)) {
        return null;
      }
      seenEventIdsRef.current.add(streamId);

      if (raw.id) {
        lastEventIdRef.current = raw.id;
      }

      let title = eventType;
      let details: string | undefined;
      let stage: string | undefined;
      let sourceUrl: string | undefined;
      let sourceTitle: string | undefined;

      switch (eventType) {
        case EVENT_TYPES.JOB_QUEUED:
          title = "Research job queued";
          details = "Job received and placed into the dispatch queue";
          break;
        case EVENT_TYPES.JOB_STARTED:
          title = "Research execution started";
          details =
            (payload.engine_type ? `Engine: ${String(payload.engine_type).toUpperCase()} | ` : "") +
            "Worker dispatch confirmed";
          break;
        case EVENT_TYPES.STAGE_STARTED:
          stage = String(payload.stage || "Stage initialization");
          title = `Stage started: ${stage}`;
          details = payload.description ? String(payload.description) : undefined;
          break;
        case EVENT_TYPES.STAGE_PROGRESS:
          stage = String(payload.stage || "Progress");
          title = String(payload.message || `Executing: ${stage}`);
          details = payload.step ? `Step ${payload.step} of ${payload.total_steps || "?"}` : undefined;
          break;
        case EVENT_TYPES.STAGE_COMPLETED:
          stage = String(payload.stage || "Stage");
          title = `Stage completed: ${stage}`;
          details = payload.summary ? String(payload.summary) : undefined;
          break;
        case EVENT_TYPES.SOURCE_DISCOVERED:
          title = "Source discovered";
          sourceUrl = String(payload.url || payload.source_url || "");
          sourceTitle = String(payload.title || payload.source_title || sourceUrl);
          details = sourceTitle;
          break;
        case EVENT_TYPES.ARTICLE_GENERATED:
          title = "Research article generated";
          details = payload.word_count ? `${payload.word_count} words compiled` : undefined;
          break;
        case EVENT_TYPES.JOB_COMPLETED:
          title = "Research completed successfully";
          details = payload.execution_time_seconds
            ? `Total duration: ${payload.execution_time_seconds}s`
            : undefined;
          break;
        case EVENT_TYPES.JOB_FAILED:
          title = "Research execution failed";
          details = String(
            payload.error || payload.error_message || "An unhandled execution error occurred"
          );
          break;
        case EVENT_TYPES.JOB_CANCELLED:
          title = "Research job cancelled";
          details = "Execution cooperatively terminated per user cancellation request";
          break;
        default:
          title = eventType.replace(/_/g, " ").replace(/\./g, " ");
          details = payload.message ? String(payload.message) : undefined;
          break;
      }

      return {
        streamId,
        sequence: envelope.sequence || 0,
        eventType,
        timestamp: envelope.timestamp || new Date().toISOString(),
        title,
        details,
        stage,
        sourceUrl,
        sourceTitle,
        rawPayload: payload,
      };
    },
    []
  );

  const connect = useCallback(
    (options?: { replayOnly?: boolean }) => {
      if (!enabled || !workspaceId || !jobId) {
        return;
      }

      const replayOnly = options?.replayOnly ?? isTerminalRef.current;
      if (replayOnly) {
        if (terminalReplayAttemptedRef.current) {
          return;
        }
        terminalReplayAttemptedRef.current = true;
      } else if (isTerminalRef.current) {
        return;
      }

      clearTimers();
      if (abortControllerRef.current) {
        abortControllerRef.current.abort();
      }

      const abortController = new AbortController();
      abortControllerRef.current = abortController;

      setConnectionStatus((prev) =>
        replayOnly ? "connecting" : prev === "connected" || prev === "reconnecting" ? "reconnecting" : "connecting"
      );
      setError(null);

      const parser = new SSEParser();
      const streamUrl = new URL(
        `/api/workspaces/${workspaceId}/research/${jobId}/events`,
        window.location.origin
      );
      if (lastEventIdRef.current) {
        streamUrl.searchParams.set("cursor", lastEventIdRef.current);
      }

      const scheduleBoundedRetry = (delayOverrideMs?: number, statusMessage?: string) => {
        if (replayOnly || isTerminalRef.current || abortController.signal.aborted) {
          if (isTerminalRef.current) {
            setConnectionStatus("terminal");
          }
          return;
        }

        if (retryCountRef.current >= MAX_SSE_RETRIES) {
          setConnectionStatus("unavailable");
          setError(
            statusMessage ||
              "Unable to maintain live event stream connection after multiple retry attempts."
          );
          return;
        }

        const exponentialDelay =
          Math.min(
            INITIAL_BACKOFF_MS * Math.pow(1.5, retryCountRef.current),
            MAX_BACKOFF_MS
          ) +
          Math.random() * 500;
        const delay = delayOverrideMs ?? exponentialDelay;
        retryCountRef.current += 1;
        setConnectionStatus("reconnecting");
        if (statusMessage) {
          setError(statusMessage);
        }

        reconnectTimerRef.current = setTimeout(() => {
          connect({ replayOnly: false });
        }, delay);
      };

      const startStream = async () => {
        try {
          const requestHeaders: Record<string, string> = {
            Accept: "text/event-stream",
            ...(lastEventIdRef.current ? { "Last-Event-ID": lastEventIdRef.current } : {}),
          };

          // Reuse existing in-memory session access token when available to avoid redundant
          // concurrent cookie-refresh rotations while preserving cookie fallback.
          const authState = useAuthStore.getState();
          if (authState.isAuthenticated && authState.accessToken) {
            let token: string | null = authState.accessToken;
            if (authState.expiresAt && authState.expiresAt - Date.now() < 30_000) {
              token = await coordinateTokenRefresh();
            }
            if (token) {
              requestHeaders["Authorization"] = `Bearer ${token}`;
            }
          }

          const response = await fetch(streamUrl.toString(), {
            signal: abortController.signal,
            headers: requestHeaders,
          });

          if (abortController.signal.aborted) {
            return;
          }

          if (response.status === 410) {
            setIsHistoryExpired(true);
            setConnectionStatus("expired");
            setError("Event stream history has expired from Redis retention.");
            clearTimers();
            return;
          }

          if (response.status === 401) {
            const rawBody = await response.text().catch(() => "");
            setConnectionStatus("auth_required");
            setError(
              extractErrorDetail(
                rawBody,
                "Authentication required or session expired. Please sign in again."
              )
            );
            clearTimers();
            return;
          }

          if (response.status === 403) {
            const rawBody = await response.text().catch(() => "");
            setConnectionStatus("forbidden");
            setError(
              extractErrorDetail(
                rawBody,
                "Access denied. You do not have permission to view this research stream."
              )
            );
            clearTimers();
            return;
          }

          if (response.status === 404) {
            if (replayOnly || isTerminalRef.current) {
              setConnectionStatus("terminal");
              clearTimers();
              return;
            }
            const rawBody = await response.text().catch(() => "");
            setConnectionStatus("unavailable");
            setError(extractErrorDetail(rawBody, "Research job or event stream not found."));
            clearTimers();
            return;
          }

          if (response.status === 429) {
            const retryAfterHeader = response.headers?.get("Retry-After") ?? null;
            const retryAfterMs = parseRetryAfterMs(retryAfterHeader) ?? undefined;
            scheduleBoundedRetry(
              retryAfterMs,
              "Event stream rate limit exceeded. Retrying automatically..."
            );
            return;
          }

          if (!response.ok || !response.body) {
            if (replayOnly || isTerminalRef.current) {
              setConnectionStatus("terminal");
              clearTimers();
              return;
            }
            scheduleBoundedRetry(
              undefined,
              `Event stream temporarily unavailable (HTTP ${response.status}). Retrying...`
            );
            return;
          }

          setConnectionStatus("connected");
          setError(null);
          retryCountRef.current = 0;
          if (!replayOnly) {
            resetWatchdog();
          }

          const reader = response.body.getReader();
          const decoder = new TextDecoder();

          while (true) {
            const { done, value } = await reader.read();
            if (done) break;

            if (!replayOnly) {
              resetWatchdog();
            }
            const textChunk = decoder.decode(value, { stream: true });

            // On an already-terminal job performing one-shot historical replay, a heartbeat
            // comment means replay is exhausted and backend has switched to live waiting.
            if (replayOnly && textChunk.includes(": heartbeat")) {
              abortController.abort();
              setConnectionStatus("terminal");
              clearTimers();
              return;
            }

            const rawEvents = parser.push(textChunk);

            for (const raw of rawEvents) {
              if (raw.event === EVENT_TYPES.HISTORY_EXPIRED || raw.event === "error.history_expired") {
                setIsHistoryExpired(true);
                setConnectionStatus("expired");
                setError("Event history has expired from stream retention.");
                clearTimers();
                return;
              }

              if (raw.event === "error") {
                const detail = extractErrorDetail(raw.data, "Event stream reported an error.");
                if (detail.toLowerCase().includes("session expired") || detail.toLowerCase().includes("authentication required")) {
                  setConnectionStatus("auth_required");
                } else {
                  setConnectionStatus("unavailable");
                }
                setError(detail);
                clearTimers();
                return;
              }

              const parsed = normalizeEvent(raw);
              if (parsed) {
                setEvents((prev) => [...prev, parsed]);
                onEventRef.current?.(parsed);

                if (
                  parsed.eventType === EVENT_TYPES.JOB_COMPLETED ||
                  parsed.eventType === EVENT_TYPES.JOB_FAILED ||
                  parsed.eventType === EVENT_TYPES.JOB_CANCELLED
                ) {
                  // A replayed terminal event from the prior attempt must not
                  // stop monitoring after REST has authoritatively re-queued it.
                  if (!isTerminalJobStatus(authoritativeStatusRef.current)) {
                    const reportedStatus = parsed.eventType === EVENT_TYPES.JOB_COMPLETED
                      ? "completed"
                      : parsed.eventType === EVENT_TYPES.JOB_CANCELLED
                      ? "cancelled"
                      : "failed";
                    if (terminalReconcileEventRef.current !== parsed.streamId) {
                      terminalReconcileEventRef.current = parsed.streamId;
                      // A live event is only a reconciliation hint here. Keep
                      // monitoring until REST confirms the authoritative state.
                      onTerminalStatusRef.current?.(reportedStatus);
                    }
                    continue;
                  }
                  isTerminalRef.current = true;
                  setConnectionStatus("terminal");
                  clearTimers();
                  const terminalStatus =
                    parsed.eventType === EVENT_TYPES.JOB_COMPLETED
                      ? "completed"
                      : parsed.eventType === EVENT_TYPES.JOB_CANCELLED
                      ? "cancelled"
                      : "failed";
                  if (!terminalNotifiedRef.current) {
                    terminalNotifiedRef.current = true;
                    onTerminalStatusRef.current?.(terminalStatus);
                  }
                  return;
                }
              }
            }
          }

          // Stream closed cleanly without a terminal event
          clearTimers();
          if (replayOnly || isTerminalRef.current) {
            setConnectionStatus("terminal");
            const terminalStatus = authoritativeStatusRef.current;
            if (isTerminalRef.current && !terminalNotifiedRef.current && terminalStatus) {
              terminalNotifiedRef.current = true;
              onTerminalStatusRef.current?.(terminalStatus);
            }
          } else {
            scheduleBoundedRetry(undefined, "Live stream disconnected unexpectedly. Reconnecting...");
          }
        } catch {
          if (abortController.signal.aborted) {
            return;
          }

          if (replayOnly || isTerminalRef.current) {
            clearTimers();
            setConnectionStatus("terminal");
            const terminalStatus = authoritativeStatusRef.current;
            if (isTerminalRef.current && !terminalNotifiedRef.current && terminalStatus) {
              terminalNotifiedRef.current = true;
              onTerminalStatusRef.current?.(terminalStatus);
            }
            return;
          }

          scheduleBoundedRetry(
            undefined,
            "Network error while streaming research events. Reconnecting..."
          );
        }
      };

      startStream();
    },
    [clearTimers, enabled, jobId, normalizeEvent, resetWatchdog, workspaceId]
  );

  // Synchronize terminal status transitions (e.g. REST query resolving to completed/failed/cancelled)
  useEffect(() => {
    const previousStatus = previousStatusRef.current;
    const terminalNow = isTerminalJobStatus(initialStatus);
    if (isTerminalJobStatus(previousStatus) && initialStatus && !terminalNow) {
      isTerminalRef.current = false;
      terminalReplayAttemptedRef.current = false;
      terminalNotifiedRef.current = false;
      terminalReconcileEventRef.current = null;
      retryCountRef.current = 0;
      setConnectionStatus("connecting");
      setError(null);
    }
    previousStatusRef.current = initialStatus;
    if (terminalNow && !isTerminalRef.current) {
      isTerminalRef.current = true;
      clearTimers();

      if (!terminalNotifiedRef.current) {
        terminalNotifiedRef.current = true;
        onTerminalStatusRef.current?.(initialStatus);
      }

      const status = connectionStatusRef.current;
      // Stop any active reconnect/retry loop immediately for terminal jobs
      if (status === "reconnecting" || status === "auth_required" || status === "forbidden") {
        abortControllerRef.current?.abort();
        if (status === "reconnecting") {
          setConnectionStatus("terminal");
          setError(null);
        }
        return;
      }

      if (enabled && !terminalReplayAttemptedRef.current && seenEventIdsRef.current.size === 0) {
        connect({ replayOnly: true });
      } else {
        abortControllerRef.current?.abort();
        setConnectionStatus("terminal");
      }
    }
  }, [clearTimers, connect, enabled, initialStatus]);

  // Primary connection effect
  useEffect(() => {
    if (!enabled || !workspaceId || !jobId) {
      return;
    }

    if (isTerminalJobStatus(initialStatus)) {
      isTerminalRef.current = true;
      if (!terminalNotifiedRef.current) {
        terminalNotifiedRef.current = true;
        onTerminalStatusRef.current?.(initialStatus);
      }
      if (!terminalReplayAttemptedRef.current && seenEventIdsRef.current.size === 0) {
        connect({ replayOnly: true });
      } else {
        setConnectionStatus("terminal");
      }
    } else if (!isTerminalRef.current) {
      connect({ replayOnly: false });
    }

    return () => {
      abortControllerRef.current?.abort();
      clearTimers();
    };
  }, [clearTimers, connect, enabled, initialStatus, jobId, workspaceId]);

  const reloadStream = useCallback(() => {
    lastEventIdRef.current = null;
    seenEventIdsRef.current.clear();
    terminalReconcileEventRef.current = null;
    setEvents([]);
    setIsHistoryExpired(false);
    setError(null);
    retryCountRef.current = 0;
    terminalReplayAttemptedRef.current = false;
    const terminalNow = isTerminalJobStatus(initialStatus);
    isTerminalRef.current = terminalNow;
    connect({ replayOnly: terminalNow });
  }, [connect, initialStatus]);

  const reconnectStream = useCallback(() => {
    if (!enabled || !isActiveResearchJobStatus(initialStatus)) return;
    clearTimers();
    abortControllerRef.current?.abort();
    retryCountRef.current = 0;
    terminalReplayAttemptedRef.current = false;
    terminalNotifiedRef.current = false;
    isTerminalRef.current = false;
    if (isHistoryExpired) {
      // Keep already rendered progress and dedupe IDs; only discard an expired
      // cursor so the server can establish a fresh live stream.
      lastEventIdRef.current = null;
      setIsHistoryExpired(false);
    }
    setError(null);
    connect({ replayOnly: false });
  }, [clearTimers, connect, enabled, initialStatus, isHistoryExpired]);

  return {
    events,
    connectionStatus,
    isHistoryExpired,
    error,
    reloadStream,
    reconnectStream,
  };
}
