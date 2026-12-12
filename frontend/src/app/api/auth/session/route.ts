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
import type { SessionResponse, TokenResponse, User } from "@/types/auth";

/**
 * Session Rehydration Route.
 * 
 * Implemented as an explicit POST operation to strictly prevent browser/proxy
 * caching, enforce same-origin validation, and safely rotate credentials during
 * page reloads (F5).
 */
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
    const unauthenticatedResponse: SessionResponse = {
      user: null,
      access_token: null,
      expires_in: null,
    };
    return NextResponse.json(unauthenticatedResponse, {
      status: 200,
      headers: createNoStoreHeaders(),
    });
  }

  // 3. Upstream token refresh
  let tokenData: TokenResponse;
  try {
    const refreshRes = await fetchBackendWithClientIdentity(`${env.BACKEND_INTERNAL_URL}/api/v1/auth/refresh`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: refreshToken }),
    });

    if (!refreshRes.ok) {
      // Clear both cookies on expired or revoked token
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

      const unauthenticatedResponse: SessionResponse = {
        user: null,
        access_token: null,
        expires_in: null,
      };
      return NextResponse.json(unauthenticatedResponse, {
        status: 200,
        headers: createNoStoreHeaders(),
      });
    }

    tokenData = await refreshRes.json();
  } catch (err) {
    return NextResponse.json(
      { detail: "Backend authentication service unavailable" },
      { status: 503, headers: createNoStoreHeaders() }
    );
  }

  // 4. Retrieve current user profile with fresh access token
  let user: User;
  try {
    const meRes = await fetchBackendWithClientIdentity(`${env.BACKEND_INTERNAL_URL}/api/v1/auth/me`, {
      headers: {
        Authorization: `Bearer ${tokenData.access_token}`,
      },
    });

    if (!meRes.ok) {
      return NextResponse.json(
        { detail: "Failed to fetch user profile" },
        { status: 500, headers: createNoStoreHeaders() }
      );
    }

    user = await meRes.json();
  } catch {
    return NextResponse.json(
      { detail: "Failed to connect to identity service" },
      { status: 503, headers: createNoStoreHeaders() }
    );
  }

  // 5. Update HttpOnly cookie with rotated refresh token and evict legacy cookie
  cookieStore.set(BFF_COOKIE_NAME, tokenData.refresh_token, {
    ...getRefreshCookieOptions(7 * 24 * 60 * 60, BFF_COOKIE_NAME),
    name: BFF_COOKIE_NAME,
  });
  cookieStore.set(LEGACY_BFF_COOKIE_NAME, "", {
    ...getRefreshCookieOptions(0, LEGACY_BFF_COOKIE_NAME),
    name: LEGACY_BFF_COOKIE_NAME,
    maxAge: 0,
  });

  // 6. Return fresh in-memory session. NEVER return refresh token in body!
  const responsePayload: SessionResponse = {
    user,
    access_token: tokenData.access_token,
    expires_in: tokenData.expires_in,
  };

  return NextResponse.json(responsePayload, {
    status: 200,
    headers: createNoStoreHeaders(),
  });
}
