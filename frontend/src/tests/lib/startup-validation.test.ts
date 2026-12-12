import { describe, expect, it, vi } from "vitest";
import { PHASE_DEVELOPMENT_SERVER, PHASE_PRODUCTION_BUILD, PHASE_PRODUCTION_SERVER } from "next/constants";
import {
  assertEffectiveBackendRewrite,
  assertStartupConfigForPhase,
} from "@/lib/startup-validation";

const manifest = (destination: string) => ({
  rewrites: {
    beforeFiles: [],
    afterFiles: [{ source: "/api/v1/:path*", destination }],
    fallback: [],
  },
});

describe("production startup configuration", () => {
  it("validates only during the production server phase", () => {
    const validate = vi.fn();

    assertStartupConfigForPhase(PHASE_DEVELOPMENT_SERVER, validate);
    assertStartupConfigForPhase(PHASE_PRODUCTION_BUILD, validate);
    expect(validate).not.toHaveBeenCalled();

    assertStartupConfigForPhase(PHASE_PRODUCTION_SERVER, validate);
    expect(validate).toHaveBeenCalledOnce();
  });

  it("accepts the effective rewrite when it matches the runtime backend", () => {
    expect(() =>
      assertEffectiveBackendRewrite(
        manifest("https://research-api.example/api/v1/:path*"),
        "https://research-api.example/"
      )
    ).not.toThrow();
  });

  it("rejects a prohibited or incompatible built rewrite", () => {
    expect(() =>
      assertEffectiveBackendRewrite(
        manifest("http://localhost:8000/api/v1/:path*"),
        "https://research-api.example"
      )
    ).toThrow("built backend routing does not match runtime configuration");
  });

  it("rejects missing, malformed, or duplicate effective API rewrites", () => {
    expect(() => assertEffectiveBackendRewrite({}, "https://research-api.example")).toThrow();
    expect(() =>
      assertEffectiveBackendRewrite(
        { rewrites: { afterFiles: [{ source: "/api/v1/:path*" }] } },
        "https://research-api.example"
      )
    ).toThrow();
    expect(() =>
      assertEffectiveBackendRewrite(
        {
          rewrites: {
            beforeFiles: [],
            afterFiles: [
              { source: "/api/v1/:path*", destination: "https://research-api.example/api/v1/:path*" },
              { source: "/api/v1/:path*", destination: "https://research-api.example/api/v1/:path*" },
            ],
            fallback: [],
          },
        },
        "https://research-api.example"
      )
    ).toThrow();
  });
});
