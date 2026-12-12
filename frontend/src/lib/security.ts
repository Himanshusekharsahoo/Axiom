import { env } from "./env";

export const BFF_COOKIE_NAME = "axiom_refresh_token";
export const LEGACY_BFF_COOKIE_NAME = "storm_refresh_token";
export const GOOGLE_OAUTH_TX_COOKIE_NAME = "axiom_google_oauth_tx";
export const GOOGLE_LINK_TX_COOKIE_NAME = "axiom_google_link_tx";

/**
 * Validates and normalizes an internal redirect target to prevent open redirects.
 */
export function getSafeRedirectPath(target: string | null | undefined): string {
  if (!target) return "/workspaces";
  const trimmed = target.trim();
  if (
    !trimmed.startsWith("/") ||
    trimmed.startsWith("//") ||
    trimmed.startsWith("/\\") ||
    /^[a-zA-Z][a-zA-Z\d+\-.]*:/.test(trimmed)
  ) {
    return "/workspaces";
  }
  return trimmed;
}

/**
 * Cookie options for short-lived HttpOnly Google OAuth transaction/linking cookies.
 */
export function getGoogleOAuthCookieOptions(
  maxAgeSeconds: number = 600,
  cookieName: string = GOOGLE_OAUTH_TX_COOKIE_NAME
) {
  return {
    name: cookieName,
    httpOnly: true,
    secure: env.NODE_ENV === "production",
    sameSite: "lax" as const,
    path: "/api/auth/google",
    maxAge: maxAgeSeconds,
  };
}

/**
 * Cookie options matching Phase 5 security specifications.
 * Enforces HttpOnly, Secure (in production), SameSite=Lax, and Path=/api.
 * Allows specifying cookieName to prevent legacy cookie eviction from overriding the primary cookie name.
 */
export function getRefreshCookieOptions(
  maxAgeSeconds: number = 7 * 24 * 60 * 60,
  cookieName: string = BFF_COOKIE_NAME
) {
  return {
    name: cookieName,
    httpOnly: true,
    secure: env.NODE_ENV === "production",
    sameSite: "lax" as const,
    path: "/api",
    maxAge: maxAgeSeconds,
  };
}

/**
 * Reads the refresh token from cookies with dual-read fallback support.
 * Checks primary `axiom_refresh_token` first, falling back to legacy `storm_refresh_token`.
 */
export function getRefreshTokenFromCookies(cookieStore: {
  get: (name: string) => { value: string } | undefined;
}): string | undefined {
  return cookieStore.get(BFF_COOKIE_NAME)?.value ?? cookieStore.get(LEGACY_BFF_COOKIE_NAME)?.value;
}

/**
 * Validates that an incoming state-changing request originates from the trusted app origin.
 */
export function validateSameOrigin(request: Request): boolean {
  const origin = request.headers.get("origin");
  const referer = request.headers.get("referer");

  // Derive allowed origins from configuration and Host header
  const allowedOrigins = new Set<string>();
  try {
    const configuredUrl = new URL(env.NEXT_PUBLIC_APP_URL);
    allowedOrigins.add(configuredUrl.origin);
  } catch {
    // Fallback if URL is invalid
  }

  // Also allow current Host header origin in local development
  const host = request.headers.get("host");
  if (host) {
    allowedOrigins.add(`http://${host}`);
    allowedOrigins.add(`https://${host}`);
  }

  // 1. Check Origin header
  if (origin) {
    return allowedOrigins.has(origin);
  }

  // 2. Check Referer header if Origin is not set
  if (referer) {
    try {
      const refererUrl = new URL(referer);
      return allowedOrigins.has(refererUrl.origin);
    } catch {
      return false;
    }
  }

  // In production, reject if neither Origin nor Referer is present
  return env.NODE_ENV !== "production";
}

/**
 * Validates custom anti-CSRF request header for BFF mutation endpoints.
 * Browsers block cross-origin requests from injecting arbitrary custom headers.
 */
export function validateCsrfHeader(request: Request): boolean {
  const requestedWith = request.headers.get("x-requested-with");
  const axiomClient = request.headers.get("x-axiom-client");
  const stormClient = request.headers.get("x-storm-client");

  return (
    axiomClient === "axiom-web" ||
    stormClient === "storm-web" ||
    requestedWith === "XMLHttpRequest"
  );
}

/**
 * Response headers preventing browser or proxy caching of sensitive session responses.
 */
export function createNoStoreHeaders(): Headers {
  const headers = new Headers();
  headers.set("Cache-Control", "no-store, no-cache, must-revalidate, proxy-revalidate");
  headers.set("Pragma", "no-cache");
  headers.set("Expires", "0");
  return headers;
}

