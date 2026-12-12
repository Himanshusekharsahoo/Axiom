import { describe, it, expect, vi, beforeEach } from "vitest";
import { useAuthStore } from "@/lib/auth-store";
import {
  initAuthSync,
  broadcastAuthSync,
  coordinateTokenRefresh,
  AUTH_SYNC_CHANNEL_NAME,
  invalidateAuthSession,
} from "@/lib/auth-sync";

describe("Cross-Tab Auth Synchronization", () => {
  beforeEach(() => {
    useAuthStore.getState().clearSession();
  });

  it("broadcasts non-sensitive coordination messages", () => {
    const channel = new BroadcastChannel(AUTH_SYNC_CHANNEL_NAME);
    const messages: unknown[] = [];
    channel.onmessage = (event) => {
      messages.push(event.data);
    };

    broadcastAuthSync("LOGOUT_REQUESTED");

    expect(messages.length).toBe(1);
    const msg = messages[0] as { type: string; timestamp: number };
    expect(msg.type).toBe("LOGOUT_REQUESTED");
    expect(typeof msg.timestamp).toBe("number");
    // Verify that NO tokens or credentials are in the broadcast message
    expect(msg).not.toHaveProperty("accessToken");
    expect(msg).not.toHaveProperty("refreshToken");
    expect(msg).not.toHaveProperty("user");

    channel.close();
  });

  it("handles incoming LOGOUT_REQUESTED by clearing local session and firing callback", () => {
    const onLogout = vi.fn();
    const cleanup = initAuthSync(onLogout);

    // Populate local session state
    useAuthStore.getState().setSession(
      "test-token",
      900,
      {
        id: "u-123",
        email: "test@example.com",
        full_name: "Test User",
        role: "user",
        is_active: true,
        created_at: new Date().toISOString(),
      }
    );
    expect(useAuthStore.getState().isAuthenticated).toBe(true);

    // Simulate sibling tab sending LOGOUT_REQUESTED
    const siblingChannel = new BroadcastChannel(AUTH_SYNC_CHANNEL_NAME);
    siblingChannel.postMessage({
      type: "LOGOUT_REQUESTED",
      timestamp: Date.now(),
    });

    expect(useAuthStore.getState().isAuthenticated).toBe(false);
    expect(useAuthStore.getState().accessToken).toBeNull();
    expect(onLogout).toHaveBeenCalled();

    cleanup();
    siblingChannel.close();
  });

  it("coordinates token refresh via Web Locks API without concurrent duplicate calls", async () => {
    let fetchCount = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async () => {
        fetchCount++;
        // Simulate network latency
        await new Promise((r) => setTimeout(r, 20));
        return {
          ok: true,
          json: async () => ({
            user: {
              id: "u-1",
              email: "user@example.com",
              full_name: "User",
              role: "user",
              is_active: true,
              created_at: new Date().toISOString(),
            },
            access_token: "new-access-token",
            expires_in: 900,
          }),
        };
      })
    );

    // Run 3 concurrent refresh requests simultaneously
    const results = await Promise.all([
      coordinateTokenRefresh(),
      coordinateTokenRefresh(),
      coordinateTokenRefresh(),
    ]);

    expect(results).toEqual([
      "new-access-token",
      "new-access-token",
      "new-access-token",
    ]);

    // Only 1 network request should have been dispatched because of Web Locks / promise deduplication
    expect(fetchCount).toBe(1);
    expect(useAuthStore.getState().accessToken).toBe("new-access-token");
    expect(useAuthStore.getState().isAuthenticated).toBe(true);

    vi.unstubAllGlobals();
  });

  it("invokes sessionCleared callback in originating tab when refresh returns non-ok", async () => {
    const onCleared = vi.fn();
    const cleanup = initAuthSync(onCleared);

    useAuthStore.getState().setSession("stale-token", 900, {
      id: "u-123",
      email: "test@example.com",
      full_name: "Test User",
      role: "user",
      is_active: true,
      created_at: new Date().toISOString(),
    });

    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: false,
        status: 401,
        json: async () => ({ detail: "Unauthorized" }),
      })
    );

    try {
      const token = await coordinateTokenRefresh();
      expect(token).toBeNull();
      expect(useAuthStore.getState().isAuthenticated).toBe(false);
      expect(onCleared).toHaveBeenCalledTimes(1);
    } finally {
      cleanup();
      vi.unstubAllGlobals();
    }
  });

  it("invokes sessionCleared callback and broadcasts SESSION_INVALIDATED on empty refresh payload", async () => {
    const onCleared = vi.fn();
    const cleanup = initAuthSync(onCleared);
    const channel = new BroadcastChannel(AUTH_SYNC_CHANNEL_NAME);
    const messages: Array<{ type: string }> = [];
    channel.onmessage = (event) => {
      messages.push(event.data);
    };

    useAuthStore.getState().setSession("stale-token", 900, {
      id: "u-123",
      email: "test@example.com",
      full_name: "Test User",
      role: "user",
      is_active: true,
      created_at: new Date().toISOString(),
    });

    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({}),
      })
    );

    try {
      const token = await coordinateTokenRefresh();
      expect(token).toBeNull();
      expect(useAuthStore.getState().isAuthenticated).toBe(false);
      expect(onCleared).toHaveBeenCalledTimes(1);
      expect(messages.some((m) => m.type === "SESSION_INVALIDATED")).toBe(true);
    } finally {
      channel.close();
      cleanup();
      vi.unstubAllGlobals();
    }
  });

  it("ignores an invalidation for a different account after an account switch", async () => {
    const cleanup = initAuthSync();
    useAuthStore.getState().setSession("account-b-token", 900, {
      id: "user-b", email: "b@example.com", full_name: "B", role: "user",
      is_active: true, created_at: new Date().toISOString(),
    });
    const sibling = new BroadcastChannel(AUTH_SYNC_CHANNEL_NAME);
    sibling.postMessage({ type: "SESSION_INVALIDATED", timestamp: Date.now(), userId: "user-a" });
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(useAuthStore.getState().user?.id).toBe("user-b");
    expect(useAuthStore.getState().isAuthenticated).toBe(true);
    cleanup();
    sibling.close();
  });

  it("does not apply a delayed refresh response after the session revision changes", async () => {
    let resolveFetch!: (value: unknown) => void;
    vi.stubGlobal("fetch", vi.fn(() => new Promise((resolve) => { resolveFetch = resolve; })));
    const pending = coordinateTokenRefresh();
    await vi.waitFor(() => expect(resolveFetch).toBeTypeOf("function"));
    invalidateAuthSession("user-a");
    resolveFetch({
      ok: true,
      json: async () => ({
        access_token: "stale-access", expires_in: 900,
        user: { id: "user-a", email: "a@example.com", full_name: "A", role: "user", is_active: true, created_at: new Date().toISOString() },
      }),
    });
    expect(await pending).toBeNull();
    expect(useAuthStore.getState().accessToken).toBeNull();
    vi.unstubAllGlobals();
  });
});
