import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({ apiClient: vi.fn() }));
vi.mock("@/lib/api/client", () => ({ apiClient: mocks.apiClient }));

import { researchApi } from "@/lib/api/research";

describe("research management listing API", () => {
  beforeEach(() => mocks.apiClient.mockReset());

  it("sends private search text in the additive POST body, not the request URL", async () => {
    const filters = { search: "private research question", status: "running" as const, sort: "newest" as const, skip: 0, limit: 50 };
    await researchApi.listManagement("workspace-1", filters);
    expect(mocks.apiClient).toHaveBeenCalledWith(
      "/api/v1/workspaces/workspace-1/research/listing",
      { method: "POST", body: JSON.stringify(filters) },
    );
    expect(mocks.apiClient.mock.calls[0][0]).not.toContain(filters.search);
  });
});
