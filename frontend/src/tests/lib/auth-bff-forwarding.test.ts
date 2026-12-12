import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { incomingHeaders, fetchMock } = vi.hoisted(() => ({
  incomingHeaders: { value: new Headers() },
  fetchMock: vi.fn(),
}));

vi.mock("next/headers", () => ({
  headers: async () => incomingHeaders.value,
  cookies: vi.fn(),
}));

import { fetchBackendWithClientIdentity } from "@/lib/auth-bff";

describe("trusted BFF client identity forwarding", () => {
  beforeEach(() => {
    incomingHeaders.value = new Headers();
    fetchMock.mockReset().mockResolvedValue(new Response("{}", { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => vi.unstubAllGlobals());

  it("forwards only the single valid ingress address and preserves explicit auth/body headers", async () => {
    incomingHeaders.value = new Headers({ "x-forwarded-for": "198.51.100.24" });
    const body = JSON.stringify({ email: "person@example.test" });

    await fetchBackendWithClientIdentity("http://api:8000/api/v1/auth/login", {
      method: "POST",
      headers: {
        Authorization: "Bearer access-token-test-value",
        "Content-Type": "application/json",
        "X-Forwarded-For": "203.0.113.99",
      },
      body,
    });

    const [, init] = fetchMock.mock.calls[0] as unknown as [RequestInfo | URL, RequestInit];
    const sentHeaders = new Headers(init.headers);
    expect(sentHeaders.get("x-forwarded-for")).toBe("198.51.100.24");
    expect(sentHeaders.get("authorization")).toBe("Bearer access-token-test-value");
    expect(sentHeaders.get("content-type")).toBe("application/json");
    expect(init.body).toBe(body);
  });

  it.each([undefined, "not-an-ip", "198.51.100.1, 203.0.113.2"])(
    "drops absent or malformed ingress identity (%s) and does not forward a caller-supplied identity",
    async (forwarded) => {
      incomingHeaders.value = new Headers(
        forwarded === undefined ? {} : { "x-forwarded-for": forwarded },
      );

      await fetchBackendWithClientIdentity("http://api:8000/api/v1/auth/refresh", {
        headers: { "X-Forwarded-For": "203.0.113.99", "Content-Type": "application/json" },
        body: "{}",
      });

      const [, init] = fetchMock.mock.calls[0] as unknown as [RequestInfo | URL, RequestInit];
      expect(new Headers(init.headers).has("x-forwarded-for")).toBe(false);
    },
  );

  it("keeps different validated ingress clients distinguishable", async () => {
    const identities = ["198.51.100.11", "198.51.100.12"];
    const forwarded: string[] = [];
    for (const address of identities) {
      incomingHeaders.value = new Headers({ "x-forwarded-for": address });
      await fetchBackendWithClientIdentity("http://api:8000/api/v1/auth/me");
      const [, init] = fetchMock.mock.calls[fetchMock.mock.calls.length - 1] as unknown as [RequestInfo | URL, RequestInit];
      forwarded.push(new Headers(init.headers).get("x-forwarded-for") ?? "");
    }
    expect(forwarded).toEqual(identities);
  });
});
