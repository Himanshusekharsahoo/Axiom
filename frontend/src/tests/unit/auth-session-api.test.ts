import { beforeEach, describe, expect, it, vi } from "vitest";
import { authApi, AuthApiError } from "@/lib/api/auth";
import { useAuthStore } from "@/lib/auth-store";

vi.mock("@/lib/api/client", () => ({ apiClient: vi.fn() }));

const setUser = (id: string, token = "access") => useAuthStore.getState().setSession(token, 900, {
  id, email: `${id}@example.test`, full_name: id, role: "user", is_active: true,
  created_at: new Date().toISOString(),
});

describe("session security API client", () => {
  beforeEach(() => {
    useAuthStore.getState().clearSession();
    vi.unstubAllGlobals();
  });

  it("does not refresh or replay an incorrect-password mutation", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(
      JSON.stringify({ detail: "Current password is incorrect", code: "INVALID_CURRENT_PASSWORD" }),
      { status: 400, headers: { "Content-Type": "application/json" } },
    ));
    vi.stubGlobal("fetch", fetchMock);
    await expect(authApi.changePassword({
      current_password: "wrong", new_password: "valid-new-password",
    })).rejects.toMatchObject({ code: "INVALID_CURRENT_PASSWORD", status: 400 });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][0]).toBe("/api/auth/change-password");
  });

  it("does not clear a newly switched account after a delayed old-account response", async () => {
    setUser("account-a");
    let resolveResponse!: (response: Response) => void;
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>((resolve) => { resolveResponse = resolve; })));
    const pending = authApi.logoutAll();
    await vi.waitFor(() => expect(resolveResponse).toBeTypeOf("function"));
    setUser("account-b");
    resolveResponse(new Response(JSON.stringify({ sessions_revoked: 1, message: "done" }), {
      status: 200, headers: { "Content-Type": "application/json" },
    }));
    await pending;
    expect(useAuthStore.getState().user?.id).toBe("account-b");
    expect(useAuthStore.getState().isAuthenticated).toBe(true);
  });

  it("does not clear a newly authenticated session for the same account after a delayed mutation response", async () => {
    setUser("account-a", "old-session-access");
    let resolveResponse!: (response: Response) => void;
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>((resolve) => { resolveResponse = resolve; })));
    const pending = authApi.logoutAll();
    await vi.waitFor(() => expect(resolveResponse).toBeTypeOf("function"));
    setUser("account-a", "new-session-access");
    resolveResponse(new Response(JSON.stringify({ sessions_revoked: 1, message: "done" }), {
      status: 200, headers: { "Content-Type": "application/json" },
    }));
    await pending;
    expect(useAuthStore.getState().accessToken).toBe("new-session-access");
    expect(useAuthStore.getState().isAuthenticated).toBe(true);
  });

  it("preserves the current client session for uncertain revocation of another session", async () => {
    setUser("account-a");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(
      JSON.stringify({ detail: "Outcome unknown", code: "AUTH_MUTATION_OUTCOME_UNCERTAIN" }),
      { status: 503, headers: { "Content-Type": "application/json" } },
    )));
    await expect(authApi.revokeSession("session-b")).rejects.toBeInstanceOf(AuthApiError);
    expect(useAuthStore.getState().user?.id).toBe("account-a");
    expect(useAuthStore.getState().isAuthenticated).toBe(true);
  });

  it("preserves the explicit uncertain server-revocation result for current-session logout", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(
      JSON.stringify({ detail: "Local sign-out completed, but server-side session revocation could not be confirmed", code: "AUTH_MUTATION_OUTCOME_UNCERTAIN" }),
      { status: 503, headers: { "Content-Type": "application/json" } },
    )));
    await expect(authApi.logout()).rejects.toMatchObject({ code: "AUTH_MUTATION_OUTCOME_UNCERTAIN", status: 503 });
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch).toHaveBeenCalledWith("/api/auth/logout", expect.objectContaining({ method: "POST" }));
  });
});
