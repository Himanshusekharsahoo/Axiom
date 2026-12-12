import { describe, it, expect } from "vitest";
import {
  BFF_COOKIE_NAME,
  LEGACY_BFF_COOKIE_NAME,
  getRefreshCookieOptions,
  getRefreshTokenFromCookies,
  validateCsrfHeader,
  validateSameOrigin,
  createNoStoreHeaders,
} from "@/lib/security";

describe("BFF Security Utilities", () => {
  it("enforces strict cookie attributes for refresh token", () => {
    expect(BFF_COOKIE_NAME).toBe("axiom_refresh_token");
    expect(LEGACY_BFF_COOKIE_NAME).toBe("storm_refresh_token");

    const options = getRefreshCookieOptions(604800);
    expect(options.name).toBe("axiom_refresh_token");
    expect(options.httpOnly).toBe(true);
    expect(options.sameSite).toBe("lax");
    expect(options.path).toBe("/api");
    expect(options.maxAge).toBe(604800);

    const legacyOptions = getRefreshCookieOptions(0, LEGACY_BFF_COOKIE_NAME);
    expect(legacyOptions.name).toBe("storm_refresh_token");
    expect(legacyOptions.maxAge).toBe(0);
    expect(legacyOptions.path).toBe("/api");
    expect(legacyOptions.httpOnly).toBe(true);
  });

  it("extracts refresh tokens with dual-read fallback support", () => {
    // 1. Primary axiom cookie present
    const storeWithAxiom = {
      get: (name: string) => {
        if (name === "axiom_refresh_token") return { value: "axiom-token-123" };
        if (name === "storm_refresh_token") return { value: "storm-token-456" };
        return undefined;
      },
    };
    expect(getRefreshTokenFromCookies(storeWithAxiom)).toBe("axiom-token-123");

    // 2. Only legacy storm cookie present
    const storeWithLegacy = {
      get: (name: string) => {
        if (name === "storm_refresh_token") return { value: "storm-token-456" };
        return undefined;
      },
    };
    expect(getRefreshTokenFromCookies(storeWithLegacy)).toBe("storm-token-456");

    // 3. Neither present
    const emptyStore = {
      get: () => undefined,
    };
    expect(getRefreshTokenFromCookies(emptyStore)).toBeUndefined();
  });

  it("validates CSRF headers correctly with backward compatibility", () => {
    // TC-1: Valid X-Axiom-Client header
    const validAxiomReq = new Request("http://localhost:3000/api/auth/session", {
      method: "POST",
      headers: { "X-Axiom-Client": "axiom-web" },
    });
    expect(validateCsrfHeader(validAxiomReq)).toBe(true);

    // TC-2: Valid legacy X-Storm-Client header
    const validStormReq = new Request("http://localhost:3000/api/auth/session", {
      method: "POST",
      headers: { "X-Storm-Client": "storm-web" },
    });
    expect(validateCsrfHeader(validStormReq)).toBe(true);

    // TC-3: Valid XMLHttpRequest header
    const validXhrReq = new Request("http://localhost:3000/api/auth/session", {
      method: "POST",
      headers: { "X-Requested-With": "XMLHttpRequest" },
    });
    expect(validateCsrfHeader(validXhrReq)).toBe(true);

    // TC-4: Dual valid headers
    const validDualReq = new Request("http://localhost:3000/api/auth/session", {
      method: "POST",
      headers: {
        "X-Axiom-Client": "axiom-web",
        "X-Requested-With": "XMLHttpRequest",
      },
    });
    expect(validateCsrfHeader(validDualReq)).toBe(true);

    // TC-5: Missing headers
    const invalidReq = new Request("http://localhost:3000/api/auth/session", {
      method: "POST",
    });
    expect(validateCsrfHeader(invalidReq)).toBe(false);

    // TC-6: Arbitrary invalid headers
    const bogusReq = new Request("http://localhost:3000/api/auth/session", {
      method: "POST",
      headers: { "X-Requested-With": "MaliciousClient" },
    });
    expect(validateCsrfHeader(bogusReq)).toBe(false);

    // TC-7: Invalid custom client header value
    const bogusClientReq = new Request("http://localhost:3000/api/auth/session", {
      method: "POST",
      headers: { "X-Axiom-Client": "unknown-client" },
    });
    expect(validateCsrfHeader(bogusClientReq)).toBe(false);
  });

  it("produces correct no-store cache headers for sensitive auth responses", () => {
    const headers = createNoStoreHeaders();
    expect(headers.get("Cache-Control")).toContain("no-store");
    expect(headers.get("Cache-Control")).toContain("no-cache");
    expect(headers.get("Pragma")).toBe("no-cache");
    expect(headers.get("Expires")).toBe("0");
  });

  it("validates same-origin requests against allowed origins and host headers", () => {
    // Matching host header
    const reqMatchingHost = new Request("http://localhost:3000/api/auth/login", {
      method: "POST",
      headers: {
        Host: "localhost:3000",
        Origin: "http://localhost:3000",
      },
    });
    expect(validateSameOrigin(reqMatchingHost)).toBe(true);

    // Foreign origin should fail
    const reqForeign = new Request("http://localhost:3000/api/auth/login", {
      method: "POST",
      headers: {
        Host: "localhost:3000",
        Origin: "https://malicious-attacker.com",
      },
    });
    expect(validateSameOrigin(reqForeign)).toBe(false);
  });
});
