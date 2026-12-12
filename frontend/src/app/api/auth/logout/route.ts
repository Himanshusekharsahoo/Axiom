import { NextResponse } from "next/server";
import { cookies } from "next/headers";
import { env } from "@/lib/env";
import { fetchBackendWithClientIdentity } from "@/lib/auth-bff";
import {
  BFF_COOKIE_NAME,
  LEGACY_BFF_COOKIE_NAME,
  createNoStoreHeaders,
  getRefreshCookieOptions,
  getRefreshTokenFromCookies,
  validateCsrfHeader,
  validateSameOrigin,
} from "@/lib/security";

export async function POST(request: Request) {
  // 1. Same-origin and CSRF validation
  if (!validateSameOrigin(request)) {
    return NextResponse.json(
      { detail: "Cross-origin request rejected" },
      { status: 403, headers: createNoStoreHeaders() }
    );
  }

  if (!validateCsrfHeader(request)) {
    return NextResponse.json(
      { detail: "Missing or invalid CSRF header" },
      { status: 403, headers: createNoStoreHeaders() }
    );
  }

  const cookieStore = await cookies();
  const refreshToken = getRefreshTokenFromCookies(cookieStore);
  let serverRevocation: "confirmed" | "not_attempted" | "unknown" = "not_attempted";

  // 2. Revoke the server-side family when a refresh cookie is available.
  if (refreshToken) {
    try {
      const response = await fetchBackendWithClientIdentity(`${env.BACKEND_INTERNAL_URL}/api/v1/auth/logout`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh_token: refreshToken }),
        cache: "no-store",
      });
      if (response.ok) {
        serverRevocation = "confirmed";
      } else {
        serverRevocation = "unknown";
      }
    } catch {
      serverRevocation = "unknown";
    }
  }

  // 3. UNCONDITIONAL COOKIE DESTRUCTION
  // Regardless of upstream network status, both active and legacy cookies are destroyed immediately.
  cookieStore.set(BFF_COOKIE_NAME, "", {
    ...getRefreshCookieOptions(0, BFF_COOKIE_NAME),
    maxAge: 0,
  });
  cookieStore.set(LEGACY_BFF_COOKIE_NAME, "", {
    ...getRefreshCookieOptions(0, LEGACY_BFF_COOKIE_NAME),
    maxAge: 0,
  });

  if (serverRevocation === "unknown") {
    return NextResponse.json(
      { detail: "Local sign-out completed, but server-side session revocation could not be confirmed", code: "AUTH_MUTATION_OUTCOME_UNCERTAIN" },
      { status: 503, headers: createNoStoreHeaders() },
    );
  }
  return NextResponse.json({
    message: serverRevocation === "confirmed" ? "Successfully logged out" : "Signed out on this device",
    server_revocation: serverRevocation,
  }, { status: 200, headers: createNoStoreHeaders() });
}
