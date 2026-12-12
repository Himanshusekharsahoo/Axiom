import { describe, expect, it, vi } from "vitest";

const client = vi.hoisted(() => ({ apiClient: vi.fn().mockResolvedValue({ id: "ws-a", message: "deleted" }) }));
vi.mock("@/lib/api/client", () => client);

import { workspacesApi } from "@/lib/api/workspaces";

describe("workspace delete API contract", () => {
  it("opts out of automatic authentication retry for the destructive DELETE", async () => {
    await workspacesApi.deleteWorkspace("ws-a");
    expect(client.apiClient).toHaveBeenCalledWith("/api/v1/workspaces/ws-a", {
      method: "DELETE",
      retryAuthOn401: false,
    });
  });
});
