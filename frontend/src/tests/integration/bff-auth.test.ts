import { describe, it, expect, vi, beforeEach } from "vitest";

// In-memory cookie jar mock for Next.js cookies()
const mockCookieMap = new Map<string, { value: string; options: Record<string, unknown> }>();
const recordedSetCalls: Array<{ name: string; value: string; options: Record<string, unknown> }> = [];

vi.mock("next/headers", () => ({
  cookies: vi.fn(async () => ({
    get: (name: string) => {
      const entry = mockCookieMap.get(name);
      return entry ? { name, value: entry.value } : undefined;
    },
    set: (name: string, value: string, options: Record<string, unknown>) => {
      recordedSetCalls.push({ name, value, options });
      const effectiveName = typeof options?.name === "string" ? options.name : name;
      mockCookieMap.set(effectiveName, { value, options });
    },
    delete: (name: string) => {
      mockCookieMap.delete(name);
    },
  })),
}));

import { NextResponse } from "next/server";
import { POST as loginHandler } from "@/app/api/auth/login/route";
import { POST as sessionHandler } from "@/app/api/auth/session/route";
import { POST as refreshHandler } from "@/app/api/auth/refresh/route";
import { POST as logoutHandler } from "@/app/api/auth/logout/route";
import { POST as googleStartHandler } from "@/app/api/auth/google/start/route";
import { POST as googleCallbackHandler } from "@/app/api/auth/google/callback/route";
import { POST as googleLinkHandler } from "@/app/api/auth/google/link/route";
import { POST as changePasswordHandler } from "@/app/api/auth/change-password/route";
import { POST as logoutAllHandler } from "@/app/api/auth/logout-all/route";
import { DELETE as revokeSessionHandler } from "@/app/api/auth/sessions/[sessionId]/route";
import {
  BFF_COOKIE_NAME,
  GOOGLE_LINK_TX_COOKIE_NAME,
  GOOGLE_OAUTH_TX_COOKIE_NAME,
  LEGACY_BFF_COOKIE_NAME,
} from "@/lib/security";

describe("BFF Auth Route Handlers", () => {
  beforeEach(() => {
    mockCookieMap.clear();
    recordedSetCalls.length = 0;
    vi.restoreAllMocks();
  });

  const csrfRequest = (url: string, method: string, body?: string) => new Request(url, {
    method,
    headers: {
      Host: "localhost:3000", Origin: "http://localhost:3000",
      "X-Requested-With": "XMLHttpRequest", "Content-Type": "application/json",
    },
    ...(body === undefined ? {} : { body }),
  });
  const setRefreshCookie = () => mockCookieMap.set(BFF_COOKIE_NAME, {
    value: "opaque-cookie", options: { httpOnly: true },
  });

  it("clears both refresh cookies only after password change succeeds", async () => {
    setRefreshCookie();
    vi.stubGlobal("fetch", vi.fn()
      .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ access_token: "access", refresh_token: "rotated", expires_in: 900 }) })
      .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ message: "Password changed" }) }));
    const response = await changePasswordHandler(csrfRequest(
      "http://localhost:3000/api/auth/change-password", "POST",
      JSON.stringify({ current_password: "private-current", new_password: "private-new-password" }),
    ));
    expect(response.status).toBe(200);
    expect(recordedSetCalls.filter((call) => call.name === BFF_COOKIE_NAME || call.name === LEGACY_BFF_COOKIE_NAME)
      .every((call) => call.value === "" && call.options.maxAge === 0)).toBe(true);
    expect(await response.text()).not.toContain("refresh_token");
    vi.unstubAllGlobals();
  });

  it("preserves the rotated session when current-password verification is rejected", async () => {
    setRefreshCookie();
    vi.stubGlobal("fetch", vi.fn()
      .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ access_token: "access", refresh_token: "rotated", expires_in: 900 }) })
      .mockResolvedValueOnce({ ok: false, status: 400, json: async () => ({ detail: "Current password is incorrect", code: "INVALID_CURRENT_PASSWORD" }) }));
    const response = await changePasswordHandler(csrfRequest(
      "http://localhost:3000/api/auth/change-password", "POST",
      JSON.stringify({ current_password: "wrong", new_password: "private-new-password" }),
    ));
    expect(response.status).toBe(400);
    expect((await response.json()).code).toBe("INVALID_CURRENT_PASSWORD");
    expect(recordedSetCalls.some((call) => call.name === BFF_COOKIE_NAME && call.value === "rotated")).toBe(true);
    expect(recordedSetCalls.some((call) => call.value === "" && call.options.maxAge === 0)).toBe(false);
    vi.unstubAllGlobals();
  });

  it("rejects cross-origin and missing-CSRF security mutations without upstream calls", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const crossOrigin = await changePasswordHandler(new Request(
      "http://localhost:3000/api/auth/change-password", {
        method: "POST", headers: {
          Host: "localhost:3000", Origin: "http://attacker.test",
          "X-Requested-With": "XMLHttpRequest", "Content-Type": "application/json",
        }, body: "{}",
      },
    ));
    const missingCsrf = await logoutAllHandler(new Request(
      "http://localhost:3000/api/auth/logout-all", {
        method: "POST", headers: { Host: "localhost:3000", Origin: "http://localhost:3000" },
      },
    ));
    expect(crossOrigin.status).toBe(403);
    expect(missingCsrf.status).toBe(403);
    expect(crossOrigin.headers.get("Cache-Control")).toContain("no-store");
    expect(fetchMock).not.toHaveBeenCalled();
    vi.unstubAllGlobals();
  });

  it("keeps the current rotated cookie when another-session revocation outcome is uncertain", async () => {
    setRefreshCookie();
    vi.stubGlobal("fetch", vi.fn()
      .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ access_token: "access", refresh_token: "rotated-current", expires_in: 900 }) })
      .mockRejectedValueOnce(new Error("upstream connection lost")));
    const response = await revokeSessionHandler(
      csrfRequest("http://localhost:3000/api/auth/sessions/123e4567-e89b-42d3-a456-426614174000", "DELETE"),
      { params: Promise.resolve({ sessionId: "123e4567-e89b-42d3-a456-426614174000" }) },
    );
    expect(response.status).toBe(503);
    expect((await response.json()).code).toBe("AUTH_MUTATION_OUTCOME_UNCERTAIN");
    expect(recordedSetCalls.some((call) => call.name === BFF_COOKIE_NAME && call.value === "rotated-current")).toBe(true);
    expect(recordedSetCalls.some((call) => call.value === "" && call.options.maxAge === 0)).toBe(false);
    vi.unstubAllGlobals();
  });

  it("preserves the refreshed cookie after confirmed revocation of a different session", async () => {
    setRefreshCookie();
    vi.stubGlobal("fetch", vi.fn()
      .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ access_token: "access", refresh_token: "rotated-current", expires_in: 900 }) })
      .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ session_id: "123e4567-e89b-42d3-a456-426614174001", revoked_current: false, message: "Session revoked" }) }));
    const response = await revokeSessionHandler(
      csrfRequest("http://localhost:3000/api/auth/sessions/123e4567-e89b-42d3-a456-426614174001", "DELETE"),
      { params: Promise.resolve({ sessionId: "123e4567-e89b-42d3-a456-426614174001" }) },
    );
    expect(response.status).toBe(200);
    expect(recordedSetCalls.some((call) => call.name === BFF_COOKIE_NAME && call.value === "rotated-current")).toBe(true);
    expect(recordedSetCalls.some((call) => call.value === "" && call.options.maxAge === 0)).toBe(false);
    expect(response.headers.get("Cache-Control")).toContain("no-store");
    vi.unstubAllGlobals();
  });

  it("clears both cookies after logout-all and current-session revocation", async () => {
    setRefreshCookie();
    const success = { ok: true, status: 200, json: async () => ({ sessions_revoked: 2 }) };
    vi.stubGlobal("fetch", vi.fn()
      .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ access_token: "access", refresh_token: "rotated", expires_in: 900 }) })
      .mockResolvedValueOnce(success));
    const logoutResponse = await logoutAllHandler(csrfRequest("http://localhost:3000/api/auth/logout-all", "POST"));
    expect(logoutResponse.status).toBe(200);
    expect(recordedSetCalls.filter((call) => call.value === "" && call.options.maxAge === 0)).toHaveLength(2);

    recordedSetCalls.length = 0;
    setRefreshCookie();
    vi.stubGlobal("fetch", vi.fn()
      .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ access_token: "access", refresh_token: "rotated", expires_in: 900 }) })
      .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ session_id: "123e4567-e89b-42d3-a456-426614174000", revoked_current: true, message: "Session revoked" }) }));
    const revokeResponse = await revokeSessionHandler(
      csrfRequest("http://localhost:3000/api/auth/sessions/123e4567-e89b-42d3-a456-426614174000", "DELETE"),
      { params: Promise.resolve({ sessionId: "123e4567-e89b-42d3-a456-426614174000" }) },
    );
    expect(revokeResponse.status).toBe(200);
    expect(recordedSetCalls.filter((call) => call.value === "" && call.options.maxAge === 0)).toHaveLength(2);
    vi.unstubAllGlobals();
  });

  describe("POST /api/auth/login", () => {
    it("rejects requests missing CSRF validation header", async () => {
      const req = new Request("http://localhost:3000/api/auth/login", {
        method: "POST",
        headers: {
          Host: "localhost:3000",
          Origin: "http://localhost:3000",
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ email: "user@example.com", password: "password123" }),
      });

      const response = await loginHandler(req);
      expect(response.status).toBe(403);
      const json = await response.json();
      expect(json.detail).toContain("CSRF");
    });

    it("authenticates credentials, sets HttpOnly cookie, and omits refresh token from JSON", async () => {
      // Mock upstream backend fetch
      vi.stubGlobal(
        "fetch",
        vi.fn().mockImplementation(async (url: string) => {
          if (url.endsWith("/api/v1/auth/login")) {
            return {
              ok: true,
              status: 200,
              json: async () => ({
                access_token: "jwt-access-token-123",
                refresh_token: "jwt-refresh-secret-456",
                token_type: "bearer",
                expires_in: 900,
              }),
            };
          }
          if (url.endsWith("/api/v1/auth/me")) {
            return {
              ok: true,
              status: 200,
              json: async () => ({
                id: "user-123",
                email: "test@example.com",
                full_name: "Test User",
                role: "user",
                is_active: true,
                created_at: new Date().toISOString(),
              }),
            };
          }
          return { ok: false, status: 404 };
        })
      );

      const req = new Request("http://localhost:3000/api/auth/login", {
        method: "POST",
        headers: {
          Host: "localhost:3000",
          Origin: "http://localhost:3000",
          "X-Requested-With": "XMLHttpRequest",
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ email: "test@example.com", password: "secretpassword" }),
      });

      const response = await loginHandler(req);
      expect(response.status).toBe(200);

      // Verify cookie was set in cookieStore with strict security flags
      const cookieEntry = mockCookieMap.get(BFF_COOKIE_NAME);
      expect(cookieEntry).toBeDefined();
      expect(cookieEntry?.value).toBe("jwt-refresh-secret-456");
      expect(cookieEntry?.options.httpOnly).toBe(true);
      expect(cookieEntry?.options.sameSite).toBe("lax");
      expect(cookieEntry?.options.path).toBe("/api");

      // Verify JSON payload returned to browser
      const data = await response.json();
      expect(data.access_token).toBe("jwt-access-token-123");
      expect(data.expires_in).toBe(900);
      expect(data.user.email).toBe("test@example.com");

      // STRICT SECURITY CHECK: refresh token must NEVER be returned in JSON
      expect(data.refresh_token).toBeUndefined();

      vi.unstubAllGlobals();
    });
  });

  describe("POST /api/auth/session", () => {
    it("returns empty session when no refresh cookie is present", async () => {
      const req = new Request("http://localhost:3000/api/auth/session", {
        method: "POST",
        headers: {
          Host: "localhost:3000",
          Origin: "http://localhost:3000",
          "X-Requested-With": "XMLHttpRequest",
          "Content-Type": "application/json",
        },
      });

      const response = await sessionHandler(req);
      expect(response.status).toBe(200);
      const data = await response.json();
      expect(data).toEqual({
        user: null,
        access_token: null,
        expires_in: null,
      });
    });

    it("rotates refresh token cookie and rehydrates session when cookie is present", async () => {
      // Seed initial refresh token in cookie
      mockCookieMap.set(BFF_COOKIE_NAME, {
        value: "old-refresh-token",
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
                access_token: "new-access-token-abc",
                refresh_token: "rotated-refresh-token-xyz",
                token_type: "bearer",
                expires_in: 900,
              }),
            };
          }
          if (url.endsWith("/api/v1/auth/me")) {
            return {
              ok: true,
              status: 200,
              json: async () => ({
                id: "user-123",
                email: "test@example.com",
                full_name: "Test User",
                role: "user",
                is_active: true,
                created_at: new Date().toISOString(),
              }),
            };
          }
          return { ok: false, status: 404 };
        })
      );

      const req = new Request("http://localhost:3000/api/auth/session", {
        method: "POST",
        headers: {
          Host: "localhost:3000",
          Origin: "http://localhost:3000",
          "X-Requested-With": "XMLHttpRequest",
          "Content-Type": "application/json",
        },
      });

      const response = await sessionHandler(req);
      expect(response.status).toBe(200);

      // Verify cookie was rotated to new refresh token and legacy cookie was evicted
      const cookieEntry = mockCookieMap.get(BFF_COOKIE_NAME);
      expect(cookieEntry?.value).toBe("rotated-refresh-token-xyz");

      const legacyEntry = mockCookieMap.get(LEGACY_BFF_COOKIE_NAME);
      expect(legacyEntry?.value).toBe("");
      expect(legacyEntry?.options.maxAge).toBe(0);

      const data = await response.json();
      expect(data.access_token).toBe("new-access-token-abc");
      expect(data.refresh_token).toBeUndefined();

      vi.unstubAllGlobals();
    });

    it("migrates legacy storm_refresh_token cookie to axiom_refresh_token and evicts legacy cookie", async () => {
      // Seed legacy refresh token in cookie
      mockCookieMap.set(LEGACY_BFF_COOKIE_NAME, {
        value: "legacy-storm-token-123",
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
                access_token: "migrated-access-token",
                refresh_token: "new-axiom-refresh-token",
                token_type: "bearer",
                expires_in: 900,
              }),
            };
          }
          if (url.endsWith("/api/v1/auth/me")) {
            return {
              ok: true,
              status: 200,
              json: async () => ({
                id: "user-123",
                email: "test@example.com",
                full_name: "Test User",
                role: "user",
                is_active: true,
                created_at: new Date().toISOString(),
              }),
            };
          }
          return { ok: false, status: 404 };
        })
      );

      const req = new Request("http://localhost:3000/api/auth/session", {
        method: "POST",
        headers: {
          Host: "localhost:3000",
          Origin: "http://localhost:3000",
          "X-Requested-With": "XMLHttpRequest",
          "Content-Type": "application/json",
        },
      });

      const response = await sessionHandler(req);
      expect(response.status).toBe(200);

      // Verify axiom cookie was set and legacy cookie was evicted
      const axiomEntry = mockCookieMap.get(BFF_COOKIE_NAME);
      expect(axiomEntry?.value).toBe("new-axiom-refresh-token");

      const legacyEntry = mockCookieMap.get(LEGACY_BFF_COOKIE_NAME);
      expect(legacyEntry?.value).toBe("");
      expect(legacyEntry?.options.maxAge).toBe(0);

      const data = await response.json();
      expect(data.access_token).toBe("migrated-access-token");
      expect(data.user.email).toBe("test@example.com");

      vi.unstubAllGlobals();
    });
  });

  describe("POST /api/auth/refresh", () => {
    it("rejects refresh requests missing CSRF validation header", async () => {
      const req = new Request("http://localhost:3000/api/auth/refresh", {
        method: "POST",
        headers: {
          Host: "localhost:3000",
          Origin: "http://localhost:3000",
          "Content-Type": "application/json",
        },
      });

      const response = await refreshHandler(req);
      expect(response.status).toBe(403);
    });

    it("rotates refresh token cookie, preserves axiom cookie, and evicts legacy cookie", async () => {
      mockCookieMap.set(BFF_COOKIE_NAME, {
        value: "active-refresh-token",
        options: { httpOnly: true, path: "/api", name: BFF_COOKIE_NAME },
      });

      vi.stubGlobal(
        "fetch",
        vi.fn().mockImplementation(async (url: string) => {
          if (url.endsWith("/api/v1/auth/refresh")) {
            return {
              ok: true,
              status: 200,
              json: async () => ({
                access_token: "refreshed-access-token-123",
                refresh_token: "freshly-rotated-axiom-token",
                token_type: "bearer",
                expires_in: 900,
              }),
            };
          }
          return { ok: false, status: 404 };
        })
      );

      const req = new Request("http://localhost:3000/api/auth/refresh", {
        method: "POST",
        headers: {
          Host: "localhost:3000",
          Origin: "http://localhost:3000",
          "X-Requested-With": "XMLHttpRequest",
          "Content-Type": "application/json",
        },
      });

      const response = await refreshHandler(req);
      expect(response.status).toBe(200);

      // Verify axiom cookie was updated with new token and NOT cleared
      const axiomEntry = mockCookieMap.get(BFF_COOKIE_NAME);
      expect(axiomEntry?.value).toBe("freshly-rotated-axiom-token");
      expect(axiomEntry?.options.name).toBe(BFF_COOKIE_NAME);
      expect(axiomEntry?.options.maxAge).toBe(604800);

      // Verify legacy cookie was specifically cleared with storm_refresh_token name
      const legacyEntry = mockCookieMap.get(LEGACY_BFF_COOKIE_NAME);
      expect(legacyEntry?.value).toBe("");
      expect(legacyEntry?.options.name).toBe(LEGACY_BFF_COOKIE_NAME);
      expect(legacyEntry?.options.maxAge).toBe(0);

      const data = await response.json();
      expect(data.access_token).toBe("refreshed-access-token-123");
      expect(data.expires_in).toBe(900);
      expect(data.refresh_token).toBeUndefined();

      vi.unstubAllGlobals();
    });
  });

  describe("POST /api/auth/logout", () => {
    it("clears local cookies and reports confirmed server revocation", async () => {
      mockCookieMap.set(BFF_COOKIE_NAME, {
        value: "active-refresh-token",
        options: { httpOnly: true, path: "/api" },
      });
      mockCookieMap.set(LEGACY_BFF_COOKIE_NAME, {
        value: "stale-legacy-token",
        options: { httpOnly: true, path: "/api" },
      });

      let backendLogoutCalled = false;
      vi.stubGlobal(
        "fetch",
        vi.fn().mockImplementation(async (url: string) => {
          if (url.endsWith("/api/v1/auth/logout")) {
            backendLogoutCalled = true;
            return { ok: true, status: 200, json: async () => ({}) };
          }
          return { ok: false, status: 404 };
        })
      );

      const req = new Request("http://localhost:3000/api/auth/logout", {
        method: "POST",
        headers: {
          Host: "localhost:3000",
          Origin: "http://localhost:3000",
          "X-Requested-With": "XMLHttpRequest",
          "Content-Type": "application/json",
        },
      });

      const response = await logoutHandler(req);
      expect(response.status).toBe(200);
      expect(response.headers.get("Cache-Control")).toContain("no-store");
      expect(await response.json()).toMatchObject({ server_revocation: "confirmed" });
      expect(backendLogoutCalled).toBe(true);

      // Both cookies should be cleared (explicit options.name, value: "", maxAge: 0, path: "/api")
      const cookieEntry = mockCookieMap.get(BFF_COOKIE_NAME);
      expect(cookieEntry?.value).toBe("");
      expect(cookieEntry?.options.name).toBe(BFF_COOKIE_NAME);
      expect(cookieEntry?.options.maxAge).toBe(0);
      expect(cookieEntry?.options.path).toBe("/api");

      const legacyEntry = mockCookieMap.get(LEGACY_BFF_COOKIE_NAME);
      expect(legacyEntry?.value).toBe("");
      expect(legacyEntry?.options.name).toBe(LEGACY_BFF_COOKIE_NAME);
      expect(legacyEntry?.options.maxAge).toBe(0);
      expect(legacyEntry?.options.path).toBe("/api");

      // Replay through NextResponse.cookies (ResponseCookies) to prove Set-Cookie emits both names
      const nextRes = NextResponse.json({});
      for (const call of recordedSetCalls) {
        nextRes.cookies.set(call.name, call.value, call.options);
      }
      const setCookieHeaders = nextRes.headers.getSetCookie();
      expect(setCookieHeaders).toHaveLength(2);
      expect(setCookieHeaders.some((h) => h.startsWith(`${BFF_COOKIE_NAME}=; Path=/api; Max-Age=0`))).toBe(true);
      expect(setCookieHeaders.some((h) => h.startsWith(`${LEGACY_BFF_COOKIE_NAME}=; Path=/api; Max-Age=0`))).toBe(true);

      vi.unstubAllGlobals();
    });

    it("does not report server logout success when upstream outcome is unknown", async () => {
      mockCookieMap.set(BFF_COOKIE_NAME, {
        value: "active-refresh-token",
        options: { httpOnly: true, path: "/api" },
      });
      mockCookieMap.set(LEGACY_BFF_COOKIE_NAME, {
        value: "stale-legacy-token",
        options: { httpOnly: true, path: "/api" },
      });
      vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("upstream unavailable")));

      const response = await logoutHandler(new Request("http://localhost:3000/api/auth/logout", {
        method: "POST",
        headers: {
          Host: "localhost:3000",
          Origin: "http://localhost:3000",
          "X-Requested-With": "XMLHttpRequest",
        },
      }));

      expect(response.status).toBe(503);
      expect(response.headers.get("Cache-Control")).toContain("no-store");
      expect(await response.json()).toMatchObject({ code: "AUTH_MUTATION_OUTCOME_UNCERTAIN" });
      expect(mockCookieMap.get(BFF_COOKIE_NAME)?.value).toBe("");
      expect(mockCookieMap.get(LEGACY_BFF_COOKIE_NAME)?.value).toBe("");
      vi.unstubAllGlobals();
    });
  });

  describe("Google OAuth BFF Route Handlers", () => {
    it("POST /api/auth/google/start stores HttpOnly tx cookie and hides state_token from JSON", async () => {
      vi.stubGlobal(
        "fetch",
        vi.fn().mockImplementation(async (url: string) => {
          if (url.endsWith("/api/v1/auth/google/authorize")) {
            return {
              ok: true,
              status: 200,
              json: async () => ({
                authorization_url: "https://accounts.google.com/o/oauth2/v2/auth?state=s1",
                state: "s1",
                state_token: "encrypted-state-token-secret",
                expires_in: 600,
              }),
            };
          }
          return { ok: false, status: 404 };
        })
      );

      const req = new Request("http://localhost:3000/api/auth/google/start", {
        method: "POST",
        headers: {
          Host: "localhost:3000",
          Origin: "http://localhost:3000",
          "X-Requested-With": "XMLHttpRequest",
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ mode: "signin", returnTo: "//evil.com" }),
      });

      const res = await googleStartHandler(req);
      expect(res.status).toBe(200);
      const data = await res.json();
      expect(data.authorization_url).toBe("https://accounts.google.com/o/oauth2/v2/auth?state=s1");
      expect(data.state_token).toBeUndefined();

      const txCookie = mockCookieMap.get(GOOGLE_OAUTH_TX_COOKIE_NAME);
      expect(txCookie).toBeDefined();
      expect(txCookie?.options.httpOnly).toBe(true);
      expect(txCookie?.options.path).toBe("/api/auth/google");
      expect(JSON.parse(txCookie!.value)).toEqual({
        state_token: "encrypted-state-token-secret",
        return_to: "/workspaces",
      });

      vi.unstubAllGlobals();
    });

    it("POST /api/auth/google/callback exchanges code, sets refresh cookie, and omits refresh_token", async () => {
      mockCookieMap.set(GOOGLE_OAUTH_TX_COOKIE_NAME, {
        value: JSON.stringify({ state_token: "enc-state-tok", return_to: "/workspaces" }),
        options: { httpOnly: true, path: "/api/auth/google" },
      });

      vi.stubGlobal(
        "fetch",
        vi.fn().mockImplementation(async (url: string) => {
          if (url.endsWith("/api/v1/auth/google/callback")) {
            return {
              ok: true,
              status: 200,
              json: async () => ({
                access_token: "google-jwt-access",
                refresh_token: "google-jwt-refresh",
                token_type: "bearer",
                expires_in: 900,
              }),
            };
          }
          if (url.endsWith("/api/v1/auth/me")) {
            return {
              ok: true,
              status: 200,
              json: async () => ({
                id: "u-g-1",
                email: "g@example.com",
                full_name: "G User",
                is_active: true,
                is_verified: true,
                created_at: new Date().toISOString(),
              }),
            };
          }
          return { ok: false, status: 404 };
        })
      );

      const req = new Request("http://localhost:3000/api/auth/google/callback", {
        method: "POST",
        headers: {
          Host: "localhost:3000",
          Origin: "http://localhost:3000",
          "X-Requested-With": "XMLHttpRequest",
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ code: "code-123", state: "state-123" }),
      });

      const res = await googleCallbackHandler(req);
      expect(res.status).toBe(200);
      const data = await res.json();
      expect(data.access_token).toBe("google-jwt-access");
      expect(data.refresh_token).toBeUndefined();
      expect(data.return_to).toBe("/workspaces");

      expect(mockCookieMap.get(GOOGLE_OAUTH_TX_COOKIE_NAME)?.options.maxAge).toBe(0);
      expect(mockCookieMap.get(BFF_COOKIE_NAME)?.value).toBe("google-jwt-refresh");

      vi.unstubAllGlobals();
    });

    it("POST /api/auth/google/callback stores link_token in HttpOnly cookie on 409 ACCOUNT_LINK_REQUIRED", async () => {
      mockCookieMap.set(GOOGLE_OAUTH_TX_COOKIE_NAME, {
        value: JSON.stringify({ state_token: "enc-state-tok", return_to: "/workspaces" }),
        options: { httpOnly: true, path: "/api/auth/google" },
      });

      vi.stubGlobal(
        "fetch",
        vi.fn().mockImplementation(async (url: string) => {
          if (url.endsWith("/api/v1/auth/google/callback")) {
            return {
              ok: false,
              status: 409,
              json: async () => ({
                detail: "Confirm existing password",
                code: "ACCOUNT_LINK_REQUIRED",
                link_token: "secret-link-token",
                email: "alice@example.com",
              }),
            };
          }
          return { ok: false, status: 404 };
        })
      );

      const req = new Request("http://localhost:3000/api/auth/google/callback", {
        method: "POST",
        headers: {
          Host: "localhost:3000",
          Origin: "http://localhost:3000",
          "X-Requested-With": "XMLHttpRequest",
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ code: "code-123", state: "state-123" }),
      });

      const res = await googleCallbackHandler(req);
      expect(res.status).toBe(409);
      const data = await res.json();
      expect(data.code).toBe("ACCOUNT_LINK_REQUIRED");
      expect(data.email).toBe("alice@example.com");
      expect(data.link_token).toBeUndefined();

      const linkCookie = mockCookieMap.get(GOOGLE_LINK_TX_COOKIE_NAME);
      expect(linkCookie?.options.httpOnly).toBe(true);
      expect(JSON.parse(linkCookie!.value).link_token).toBe("secret-link-token");

      vi.unstubAllGlobals();
    });

    it("POST /api/auth/google/link verifies link cookie and establishes session", async () => {
      mockCookieMap.set(GOOGLE_LINK_TX_COOKIE_NAME, {
        value: JSON.stringify({ link_token: "secret-link-token", return_to: "/workspaces" }),
        options: { httpOnly: true, path: "/api/auth/google" },
      });

      vi.stubGlobal(
        "fetch",
        vi.fn().mockImplementation(async (url: string) => {
          if (url.endsWith("/api/v1/auth/google/link")) {
            return {
              ok: true,
              status: 200,
              json: async () => ({
                access_token: "linked-jwt-access",
                refresh_token: "linked-jwt-refresh",
                token_type: "bearer",
                expires_in: 900,
              }),
            };
          }
          if (url.endsWith("/api/v1/auth/me")) {
            return {
              ok: true,
              status: 200,
              json: async () => ({
                id: "u-alice",
                email: "alice@example.com",
                full_name: "Alice",
                is_active: true,
                is_verified: true,
                created_at: new Date().toISOString(),
              }),
            };
          }
          return { ok: false, status: 404 };
        })
      );

      const req = new Request("http://localhost:3000/api/auth/google/link", {
        method: "POST",
        headers: {
          Host: "localhost:3000",
          Origin: "http://localhost:3000",
          "X-Requested-With": "XMLHttpRequest",
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ password: "AlicePassword123!" }),
      });

      const res = await googleLinkHandler(req);
      expect(res.status).toBe(200);
      const data = await res.json();
      expect(data.access_token).toBe("linked-jwt-access");
      expect(data.refresh_token).toBeUndefined();
      expect(mockCookieMap.get(GOOGLE_LINK_TX_COOKIE_NAME)?.options.maxAge).toBe(0);
      expect(mockCookieMap.get(BFF_COOKIE_NAME)?.value).toBe("linked-jwt-refresh");

      vi.unstubAllGlobals();
    });
  });
});
