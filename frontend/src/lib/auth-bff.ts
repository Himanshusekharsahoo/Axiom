import { NextResponse } from "next/server";
import { cookies, headers } from "next/headers";
import { isIP } from "node:net";
import { env } from "@/lib/env";
import {
  BFF_COOKIE_NAME, LEGACY_BFF_COOKIE_NAME, createNoStoreHeaders,
  getRefreshCookieOptions, getRefreshTokenFromCookies, validateCsrfHeader, validateSameOrigin,
} from "@/lib/security";
import type { TokenResponse } from "@/types/auth";

export function validateAuthMutation(request: Request): NextResponse | null {
  if (!validateSameOrigin(request)) return NextResponse.json(
    { detail: "Cross-origin request rejected", code: "CSRF_REJECTED" },
    { status: 403, headers: createNoStoreHeaders() },
  );
  if (!validateCsrfHeader(request)) return NextResponse.json(
    { detail: "Missing or invalid CSRF header", code: "CSRF_REJECTED" },
    { status: 403, headers: createNoStoreHeaders() },
  );
  return null;
}

type CookieStore = Awaited<ReturnType<typeof cookies>>;

/**
 * Forward only the single client address installed by the trusted Caddy ingress.
 * Caddy removes inbound forwarding headers before proxying to Next. In local
 * development the backend proxy allowlist is empty, so this header is ignored.
 */
export async function trustedClientForwardingHeaders(): Promise<Record<string, string>> {
  const incoming = await headers();
  const forwarded = incoming.get("x-forwarded-for")?.trim();
  if (!forwarded || forwarded.includes(",") || isIP(forwarded) === 0) return {};
  return { "X-Forwarded-For": forwarded };
}

/** Use for custom server-side BFF requests; never copies arbitrary request headers. */
export async function fetchBackendWithClientIdentity(
  input: string | URL,
  init: RequestInit = {},
): Promise<Response> {
  const requestHeaders = new Headers(init.headers);
  requestHeaders.delete("x-forwarded-for");
  Object.entries(await trustedClientForwardingHeaders()).forEach(([name, value]) => {
    requestHeaders.set(name, value);
  });
  return fetch(input, { ...init, headers: requestHeaders });
}

export function clearAuthCookies(cookieStore: CookieStore): void {
  cookieStore.set(BFF_COOKIE_NAME, "", { ...getRefreshCookieOptions(0, BFF_COOKIE_NAME), maxAge: 0 });
  cookieStore.set(LEGACY_BFF_COOKIE_NAME, "", { ...getRefreshCookieOptions(0, LEGACY_BFF_COOKIE_NAME), maxAge: 0 });
}

export function setAuthCookies(
  cookieStore: CookieStore,
  refreshToken: string,
): void {
  cookieStore.set(BFF_COOKIE_NAME, refreshToken, getRefreshCookieOptions(7 * 24 * 60 * 60, BFF_COOKIE_NAME));
  cookieStore.set(LEGACY_BFF_COOKIE_NAME, "", { ...getRefreshCookieOptions(0, LEGACY_BFF_COOKIE_NAME), maxAge: 0 });
}

export async function refreshForAuthMutation(
  cookieStore: CookieStore,
): Promise<{ tokenData: TokenResponse; error?: never } | { tokenData?: never; error: NextResponse }> {
  const refreshToken = getRefreshTokenFromCookies(cookieStore);
  if (!refreshToken) return { error: NextResponse.json(
    { detail: "Authentication is required", code: "AUTHENTICATION_REQUIRED" },
    { status: 401, headers: createNoStoreHeaders() },
  ) };
  try {
    const response = await fetchBackendWithClientIdentity(`${env.BACKEND_INTERNAL_URL}/api/v1/auth/refresh`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: refreshToken }), cache: "no-store",
    });
    if (!response.ok) {
      clearAuthCookies(cookieStore);
      return { error: NextResponse.json(
        { detail: "Authentication is no longer valid", code: "AUTHENTICATION_REQUIRED" },
        { status: 401, headers: createNoStoreHeaders() },
      ) };
    }
    const data = await response.json() as TokenResponse;
    if (!data?.access_token || !data?.refresh_token || !Number.isFinite(data.expires_in)) throw new Error("invalid refresh response");
    return { tokenData: data };
  } catch {
    return { error: NextResponse.json(
      { detail: "Authentication service is temporarily unavailable", code: "AUTH_SERVICE_UNAVAILABLE" },
      { status: 503, headers: createNoStoreHeaders() },
    ) };
  }
}

export async function safeUpstreamError(response: Response): Promise<NextResponse> {
  const payload = await response.json().catch(() => ({}));
  const detail = typeof payload?.detail === "string" ? payload.detail : "The authentication request was rejected";
  const code = typeof payload?.code === "string" ? payload.code : "AUTHENTICATION_REQUEST_FAILED";
  return NextResponse.json({ detail, code }, { status: response.status, headers: createNoStoreHeaders() });
}
