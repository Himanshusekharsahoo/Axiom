import { beforeEach, describe, expect, it, vi } from "vitest";
import { apiClient } from "@/lib/api/client";
import { useAuthStore } from "@/lib/auth-store";

vi.mock("@/lib/auth-sync", () => ({ coordinateTokenRefresh: vi.fn().mockResolvedValue("fresh-token") }));

describe("workspace deletion request replay policy", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    useAuthStore.getState().setSession("valid-token", 900, { id: "account-a", email: "a@example.test", full_name: null, is_active: true, is_verified: true, created_at: "2026-01-01T00:00:00Z" });
  });

  it("does not automatically replay a DELETE after an authentication response", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: "unauthorized" }), { status: 401, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);
    await expect(apiClient("/api/v1/workspaces/ws-a", { method: "DELETE", retryAuthOn401: false })).rejects.toMatchObject({ status: 401 });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
