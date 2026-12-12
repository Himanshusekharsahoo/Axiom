import React from "react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor, act } from "@testing-library/react";
import { useResearchStream, MAX_SSE_RETRIES } from "@/lib/sse/use-research-stream";
import { ResearchTimeline } from "@/components/research/ResearchTimeline";
import type { ResearchJobStatus } from "@/types/research";

function StreamHarness({
  initialStatus,
  enabled = true,
  onTerminalStatus,
}: {
  initialStatus?: ResearchJobStatus;
  enabled?: boolean;
  onTerminalStatus?: (status: ResearchJobStatus) => void;
}) {
  const { events, connectionStatus, isHistoryExpired, error, reloadStream } =
    useResearchStream({
      workspaceId: "ws-1",
      jobId: "job-1",
      initialStatus,
      enabled,
      onTerminalStatus,
    });

  return (
    <div>
      <div data-testid="conn-status">{connectionStatus}</div>
      <div data-testid="err-msg">{error || ""}</div>
      <ResearchTimeline
        events={events}
        connectionStatus={connectionStatus}
        isHistoryExpired={isHistoryExpired}
        error={error}
        jobStatus={initialStatus}
        onReloadStream={reloadStream}
      />
    </div>
  );
}

describe("SSE Reconnection, Error Handling, Terminal Sync & Timeline UI (Fix B)", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("401 stops automatic retry and shows authentication required state", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: false,
      status: 401,
      headers: new Headers(),
      text: async () => JSON.stringify({ detail: "Session expired. Please log in again." }),
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<StreamHarness initialStatus="running" />);

    await waitFor(() => {
      expect(screen.getByTestId("conn-status").textContent).toBe("auth_required");
    });

    expect(screen.getAllByText(/Authentication required/i).length).toBeGreaterThan(0);
    expect(screen.queryByText(/Establishing live connection to event stream/i)).toBeNull();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("403 stops automatic retry and renders access denied", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: false,
      status: 403,
      headers: new Headers(),
      text: async () => JSON.stringify({ detail: "Access denied" }),
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<StreamHarness initialStatus="running" />);

    await waitFor(() => {
      expect(screen.getByTestId("conn-status").textContent).toBe("forbidden");
    });

    expect(screen.getAllByText(/Access Denied/i).length).toBeGreaterThan(0);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("404 produces visible unavailable error without retries", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: false,
      status: 404,
      headers: new Headers(),
      text: async () => JSON.stringify({ detail: "Research job or event stream not found." }),
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<StreamHarness initialStatus="running" />);

    await waitFor(() => {
      expect(screen.getByTestId("conn-status").textContent).toBe("unavailable");
    });

    expect(screen.getAllByText(/Event Stream Unavailable/i).length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: /Retry Connection/i })).toBeDefined();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("410 preserves expired history alert and reset button", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: false,
      status: 410,
      headers: new Headers(),
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<StreamHarness initialStatus="running" />);

    await waitFor(() => {
      expect(screen.getByTestId("conn-status").textContent).toBe("expired");
    });

    expect(screen.getByText(/Event Stream History Expired/i)).toBeDefined();
    expect(screen.getByRole("button", { name: /Reset Stream Cursor/i })).toBeDefined();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("bounds 5xx retries to MAX_SSE_RETRIES and settles to unavailable", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn().mockResolvedValue({
      ok: false,
      status: 503,
      headers: new Headers(),
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<StreamHarness initialStatus="running" />);

    for (let i = 0; i <= MAX_SSE_RETRIES + 2; i++) {
      await act(async () => {
        await Promise.resolve();
        vi.advanceTimersByTime(20_000);
        await Promise.resolve();
      });
    }

    expect(screen.getByTestId("conn-status").textContent).toBe("unavailable");
    expect(fetchMock).toHaveBeenCalledTimes(MAX_SSE_RETRIES + 1);
  });

  it("completed, failed, and cancelled jobs do not enter infinite reconnect and preserve replayed timeline events", async () => {
    for (const terminalStatus of ["completed", "failed", "cancelled"] as const) {
      const eventPayload = JSON.stringify({
        event_id: `evt-${terminalStatus}`,
        event_type:
          terminalStatus === "completed"
            ? "job.completed"
            : terminalStatus === "failed"
            ? "job.failed"
            : "job.cancelled",
        schema_version: "1.0",
        job_id: "job-1",
        workspace_id: "ws-1",
        sequence: 1,
        timestamp: new Date().toISOString(),
        payload: {},
      });

      const stream = new ReadableStream({
        start(controller) {
          controller.enqueue(
            new TextEncoder().encode(
              `id: 1-0\nevent: job.${terminalStatus}\ndata: ${eventPayload}\n\n`
            )
          );
          controller.close();
        },
      });

      const fetchMock = vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: stream,
        headers: new Headers({ "Content-Type": "text/event-stream" }),
      });
      vi.stubGlobal("fetch", fetchMock);

      const { unmount } = render(<StreamHarness initialStatus={terminalStatus} />);

      await waitFor(() => {
        expect(screen.getByTestId("conn-status").textContent).toBe("terminal");
      });

      expect(screen.getByText(/\(1 event\)/i)).toBeDefined();
      expect(fetchMock).toHaveBeenCalledTimes(1);
      unmount();
    }
  });

  it("uses a live terminal event as a single reconciliation hint while REST still reports active", async () => {
    const eventPayload = JSON.stringify({
      event_id: "evt-cancel-reconcile",
      event_type: "job.cancelled",
      schema_version: "1.0",
      job_id: "job-1",
      workspace_id: "ws-1",
      sequence: 2,
      timestamp: new Date().toISOString(),
      payload: {},
    });
    const stream = new ReadableStream({
      start(controller) {
        controller.enqueue(new TextEncoder().encode(`id: 2-0\nevent: job.cancelled\ndata: ${eventPayload}\n\n`));
        controller.close();
      },
    });
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      body: stream,
      headers: new Headers({ "Content-Type": "text/event-stream" }),
    }));
    const onTerminalStatus = vi.fn();
    render(<StreamHarness initialStatus="running" onTerminalStatus={onTerminalStatus} />);

    await waitFor(() => expect(onTerminalStatus).toHaveBeenCalledWith("cancelled"));
    expect(onTerminalStatus).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("conn-status").textContent).not.toBe("terminal");
  });

  it("stops reconnect loop when job transitions from loading/running to completed and keeps existing events", async () => {
    const startEvent = JSON.stringify({
      event_id: "evt-start-1",
      event_type: "job.started",
      schema_version: "1.0",
      job_id: "job-1",
      workspace_id: "ws-1",
      sequence: 1,
      timestamp: new Date().toISOString(),
      payload: { engine_type: "native" },
    });

    let closeController: ReadableStreamDefaultController<Uint8Array> | null = null;
    const openStream = new ReadableStream<Uint8Array>({
      start(controller) {
        closeController = controller;
        controller.enqueue(
          new TextEncoder().encode(`id: 1-0\nevent: job.started\ndata: ${startEvent}\n\n`)
        );
      },
    });

    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      body: openStream,
      headers: new Headers({ "Content-Type": "text/event-stream" }),
    });
    vi.stubGlobal("fetch", fetchMock);

    const { rerender } = render(<StreamHarness initialStatus="running" />);

    await waitFor(() => {
      expect(screen.getByText(/Research execution started/i)).toBeDefined();
    });

    // Job transitions to completed via REST query update
    rerender(<StreamHarness initialStatus="completed" />);

    await waitFor(() => {
      expect(screen.getByTestId("conn-status").textContent).toBe("terminal");
    });

    expect(screen.getByText(/Research execution started/i)).toBeDefined();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    try {
      (closeController as any)?.close();
    } catch {
      // Ignore if already closed
    }
  });

  it("respects 429 Retry-After with bounded retry and preserves previously received events on error", async () => {
    const startEvent = JSON.stringify({
      event_id: "evt-start-keep",
      event_type: "job.started",
      schema_version: "1.0",
      job_id: "job-1",
      workspace_id: "ws-1",
      sequence: 1,
      timestamp: new Date().toISOString(),
      payload: { engine_type: "native" },
    });

    const stream = new ReadableStream({
      start(controller) {
        controller.enqueue(
          new TextEncoder().encode(`id: 1-0\nevent: job.started\ndata: ${startEvent}\n\n`)
        );
        controller.close();
      },
    });

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        body: stream,
        headers: new Headers({ "Content-Type": "text/event-stream" }),
      })
      .mockResolvedValueOnce({
        ok: false,
        status: 429,
        headers: new Headers({ "Retry-After": "1" }),
      })
      .mockResolvedValue({
        ok: false,
        status: 401,
        headers: new Headers(),
        text: async () => JSON.stringify({ detail: "Session expired" }),
      });
    vi.stubGlobal("fetch", fetchMock);

    render(<StreamHarness initialStatus="running" />);

    await waitFor(
      () => {
        expect(screen.getByTestId("conn-status").textContent).toBe("auth_required");
      },
      { timeout: 6000 }
    );

    expect(screen.getByText(/Research execution started/i)).toBeDefined();
  });

  it("renders explicit ResearchTimeline error text for failed streams and shows disconnected banner with Reconnect when active", () => {
    const onReconnect = vi.fn();
    render(
      <ResearchTimeline
        events={[]}
        connectionStatus="unavailable"
        isHistoryExpired={false}
        error="Stream endpoint returned 503"
        jobStatus="failed"
      />
    );
    expect(screen.getByText("Stream endpoint returned 503")).toBeDefined();

    render(
      <ResearchTimeline
        events={[]}
        connectionStatus="disconnected"
        isHistoryExpired={false}
        jobStatus="running"
        onReconnect={onReconnect}
      />
    );
    expect(screen.getByText("Live connection lost")).toBeDefined();
    expect(screen.getByRole("button", { name: /^Reconnect$/i })).toBeDefined();
  });
});
