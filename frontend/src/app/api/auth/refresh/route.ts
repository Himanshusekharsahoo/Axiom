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
import type { TokenResponse } from "@/types/auth";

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

  // 2. Read HttpOnly refresh token cookie (with legacy fallback)
  const cookieStore = await cookies();
  const refreshToken = getRefreshTokenFromCookies(cookieStore);

  if (!refreshToken) {
    return NextResponse.json(
      { detail: "No refresh token provided" },
      { status: 401, headers: createNoStoreHeaders() }
    );
  }

  // 3. Upstream refresh call to FastAPI backend
  try {
    const upstreamRes = await fetchBackendWithClientIdentity(`${env.BACKEND_INTERNAL_URL}/api/v1/auth/refresh`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: refreshToken }),
    });

    if (!upstreamRes.ok) {
      // If token expired or theft/reuse detected, clear both cookies immediately
      cookieStore.set(BFF_COOKIE_NAME, "", {
        ...getRefreshCookieOptions(0, BFF_COOKIE_NAME),
        name: BFF_COOKIE_NAME,
        maxAge: 0,
      });
      cookieStore.set(LEGACY_BFF_COOKIE_NAME, "", {
        ...getRefreshCookieOptions(0, LEGACY_BFF_COOKIE_NAME),
        name: LEGACY_BFF_COOKIE_NAME,
        maxAge: 0,
      });

      const err = await upstreamRes.json().catch(() => ({ detail: "Token refresh failed" }));
      return NextResponse.json(
        { detail: err.detail || "Session expired or revoked", code: err.code },
        { status: upstreamRes.status, headers: createNoStoreHeaders() }
      );
    }

    const tokenData: TokenResponse = await upstreamRes.json();

    // 4. Update HttpOnly cookie with newly rotated refresh token and evict legacy cookie
    cookieStore.set(BFF_COOKIE_NAME, tokenData.refresh_token, {
      ...getRefreshCookieOptions(7 * 24 * 60 * 60, BFF_COOKIE_NAME),
      name: BFF_COOKIE_NAME,
    });
    cookieStore.set(LEGACY_BFF_COOKIE_NAME, "", {
      ...getRefreshCookieOptions(0, LEGACY_BFF_COOKIE_NAME),
      name: LEGACY_BFF_COOKIE_NAME,
      maxAge: 0,
    });

    // 5. Return fresh in-memory access token. NEVER return refresh token in body!
    return NextResponse.json(
      {
        access_token: tokenData.access_token,
        expires_in: tokenData.expires_in,
      },
      {
        status: 200,
        headers: createNoStoreHeaders(),
      }
    );
  } catch (err) {
    return NextResponse.json(
      { detail: "Backend authentication service unavailable" },
      { status: 503, headers: createNoStoreHeaders() }
    );
  }
}
