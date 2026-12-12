import { describe, it, expect, vi, beforeEach } from "vitest";

const mockCookieMap = new Map<string, { value: string; options: Record<string, unknown> }>();

vi.mock("next/headers", () => ({
  cookies: vi.fn(async () => ({
    get: (name: string) => {
      const entry = mockCookieMap.get(name);
      return entry ? { name, value: entry.value } : undefined;
    },
    set: (name: string, value: string, options: Record<string, unknown>) => {
      mockCookieMap.set(name, { value, options });
    },
    delete: (name: string) => {
      mockCookieMap.delete(name);
    },
  })),
}));

import { GET as sseHandler } from "@/app/api/workspaces/[workspaceId]/research/[jobId]/events/route";
import { BFF_COOKIE_NAME } from "@/lib/security";

describe("BFF SSE Route Handler", () => {
  beforeEach(() => {
    mockCookieMap.clear();
    vi.restoreAllMocks();
  });

  it("returns 401 when refresh token cookie is absent", async () => {
    const req = new Request(
      "http://localhost:3000/api/workspaces/ws-1/research/job-1/events"
    );

    const res = await sseHandler(req, {
      params: Promise.resolve({ workspaceId: "ws-1", jobId: "job-1" }),
    });

    expect(res.status).toBe(401);
    const text = await res.text();
    expect(text).toContain("Authentication required");
  });

  it("exchanges refresh cookie for access token, persists rotated refresh token, and proxies upstream stream", async () => {
    mockCookieMap.set(BFF_COOKIE_NAME, {
      value: "valid-refresh-secret",
      options: { httpOnly: true, path: "/api" },
    });

    let upstreamRequestedUrl = "";
    let upstreamAuthHeader = "";
    let upstreamLastEventId = "";

    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
        if (url.endsWith("/api/v1/auth/refresh")) {
          return {
            ok: true,
            status: 200,
            json: async () => ({
              access_token: "jwt-fresh-access-token",
              refresh_token: "jwt-rotated-refresh-token",
              expires_in: 900,
            }),
          };
        }

        // Upstream SSE call
        if (url.includes("/events")) {
          upstreamRequestedUrl = url;
          upstreamAuthHeader = (init?.headers as Record<string, string>)?.["Authorization"] || "";
          upstreamLastEventId = (init?.headers as Record<string, string>)?.["Last-Event-ID"] || "";

          // Return a readable stream
          const stream = new ReadableStream({
            start(controller) {
              controller.enqueue(
                new TextEncoder().encode("id: 1-0\nevent: job.started\ndata: {}\n\n")
              );
              controller.close();
            },
          });

          return {
            ok: true,
            status: 200,
            body: stream,
            headers: new Headers({ "Content-Type": "text/event-stream" }),
          };
        }

        return { ok: false, status: 404 };
      })
    );

    const req = new Request(
      "http://localhost:3000/api/workspaces/ws-1/research/job-1/events?cursor=prev-stream-id",
      {
        headers: {
          "Last-Event-ID": "prev-stream-id",
        },
      }
    );

    const res = await sseHandler(req, {
      params: Promise.resolve({ workspaceId: "ws-1", jobId: "job-1" }),
    });

    expect(res.status).toBe(200);
    expect(res.headers.get("Content-Type")).toBe("text/event-stream");

    // Verify upstream request parameters
    expect(upstreamAuthHeader).toBe("Bearer jwt-fresh-access-token");
    expect(upstreamLastEventId).toBe("prev-stream-id");
    expect(upstreamRequestedUrl).toContain("cursor=prev-stream-id");

    const reader = res.body?.getReader();
    const { value } = await reader!.read();
    const text = new TextDecoder().decode(value);
    expect(text).toContain("event: job.started");

    // Verify rotated refresh token was persisted with HttpOnly SameSite Path=/api security attributes
    const persistedCookie = mockCookieMap.get(BFF_COOKIE_NAME);
    expect(persistedCookie?.value).toBe("jwt-rotated-refresh-token");
    expect(persistedCookie?.options.httpOnly).toBe(true);
    expect(persistedCookie?.options.sameSite).toBe("lax");
    expect(persistedCookie?.options.path).toBe("/api");

    vi.unstubAllGlobals();
  });

  it("clears cookies cleanly when backend refresh returns 401", async () => {
    mockCookieMap.set(BFF_COOKIE_NAME, {
      value: "expired-refresh-secret",
      options: { httpOnly: true, path: "/api" },
    });

    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async (url: string) => {
        if (url.endsWith("/api/v1/auth/refresh")) {
          return {
            ok: false,
            status: 401,
          };
        }
        return { ok: false, status: 404 };
      })
    );

    const req = new Request(
      "http://localhost:3000/api/workspaces/ws-1/research/job-1/events"
    );
    const res = await sseHandler(req, {
      params: Promise.resolve({ workspaceId: "ws-1", jobId: "job-1" }),
    });

    expect(res.status).toBe(401);
    expect(mockCookieMap.get(BFF_COOKIE_NAME)?.value).toBe("");
    expect(mockCookieMap.get(BFF_COOKIE_NAME)?.options.maxAge).toBe(0);

    vi.unstubAllGlobals();
  });

  it("intercepts upstream HTTP 410 (Event History Expired) and delivers explicit error event", async () => {
    mockCookieMap.set(BFF_COOKIE_NAME, {
      value: "valid-refresh-secret",
      options: { httpOnly: true, path: "/api" },
    });

    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async (url: string) => {
        if (url.endsWith("/api/v1/auth/refresh")) {
          return {
            ok: true,
            status: 200,
            json: async () => ({
              access_token: "jwt-fresh-access-token",
              expires_in: 900,
            }),
          };
        }

        // Upstream returns 410 Gone (EventHistoryExpiredError from backend)
        if (url.includes("/events")) {
          return {
            ok: false,
            status: 410,
            body: null,
          };
        }

        return { ok: false, status: 404 };
      })
    );

    const req = new Request(
      "http://localhost:3000/api/workspaces/ws-1/research/job-1/events"
    );

    const res = await sseHandler(req, {
      params: Promise.resolve({ workspaceId: "ws-1", jobId: "job-1" }),
    });

    expect(res.status).toBe(200);
    const reader = res.body?.getReader();
    const { value } = await reader!.read();
    const text = new TextDecoder().decode(value);

    // Confirms conversion into synthetic SSE event
    expect(text).toContain("event: error.history_expired");
    expect(text).toContain("EVENT_HISTORY_EXPIRED");

    vi.unstubAllGlobals();
  });
});
