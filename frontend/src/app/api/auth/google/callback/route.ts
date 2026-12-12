import { NextResponse } from "next/server";
import { cookies } from "next/headers";
import { z } from "zod";
import { env } from "@/lib/env";
import { fetchBackendWithClientIdentity } from "@/lib/auth-bff";
import {
  BFF_COOKIE_NAME,
  GOOGLE_LINK_TX_COOKIE_NAME,
  GOOGLE_OAUTH_TX_COOKIE_NAME,
  createNoStoreHeaders,
  getGoogleOAuthCookieOptions,
  getRefreshCookieOptions,
  validateCsrfHeader,
  validateSameOrigin,
} from "@/lib/security";
import { getSafeRedirectPath } from "@/lib/safe-redirect";
import type { SessionResponse, TokenResponse, User } from "@/types/auth";

const callbackSchema = z.object({
  code: z.string().min(1, "Authorization code is required").max(2048),
  state: z.string().min(1, "OAuth state is required").max(512),
});

export async function POST(request: Request) {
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

  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return NextResponse.json(
      { detail: "Malformed JSON payload" },
      { status: 400, headers: createNoStoreHeaders() }
    );
  }

  const parsed = callbackSchema.safeParse(body);
  if (!parsed.success) {
    return NextResponse.json(
      { detail: parsed.error.errors[0]?.message || "Invalid OAuth callback parameters" },
      { status: 422, headers: createNoStoreHeaders() }
    );
  }

  const cookieStore = await cookies();
  const txCookieRaw = cookieStore.get(GOOGLE_OAUTH_TX_COOKIE_NAME)?.value;

  // Clear single-use OAuth transaction cookie immediately
  cookieStore.set(GOOGLE_OAUTH_TX_COOKIE_NAME, "", {
    ...getGoogleOAuthCookieOptions(0, GOOGLE_OAUTH_TX_COOKIE_NAME),
    maxAge: 0,
  });

  if (!txCookieRaw) {
    return NextResponse.json(
      {
        detail: "Invalid or expired Google authentication session. Please try again.",
        code: "INVALID_OAUTH_STATE",
      },
      { status: 401, headers: createNoStoreHeaders() }
    );
  }

  let stateToken = "";
  let safeReturnTo = "/workspaces";
  try {
    const parsedCookie = JSON.parse(txCookieRaw) as {
      state_token?: string;
      return_to?: string;
    };
    if (!parsedCookie.state_token) {
      throw new Error("Missing state token");
    }
    stateToken = parsedCookie.state_token;
    safeReturnTo = getSafeRedirectPath(parsedCookie.return_to);
  } catch {
    return NextResponse.json(
      {
        detail: "Invalid Google authentication session. Please try again.",
        code: "INVALID_OAUTH_STATE",
      },
      { status: 401, headers: createNoStoreHeaders() }
    );
  }

  let tokenData: TokenResponse;
  try {
    const upstreamRes = await fetchBackendWithClientIdentity(`${env.BACKEND_INTERNAL_URL}/api/v1/auth/google/callback`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        code: parsed.data.code,
        state: parsed.data.state,
        state_token: stateToken,
      }),
    });

    if (!upstreamRes.ok) {
      const err = await upstreamRes
        .json()
        .catch(() => ({ detail: "Google authentication failed" }));

      if (
        upstreamRes.status === 409 &&
        err.code === "ACCOUNT_LINK_REQUIRED" &&
        typeof err.link_token === "string"
      ) {
        const linkPayload = JSON.stringify({
          link_token: err.link_token,
          return_to: safeReturnTo,
        });
        cookieStore.set(
          GOOGLE_LINK_TX_COOKIE_NAME,
          linkPayload,
          getGoogleOAuthCookieOptions(600, GOOGLE_LINK_TX_COOKIE_NAME)
        );
        return NextResponse.json(
          {
            detail: err.detail,
            code: "ACCOUNT_LINK_REQUIRED",
            email: err.email,
          },
          { status: 409, headers: createNoStoreHeaders() }
        );
      }

      return NextResponse.json(
        { detail: err.detail || "Google authentication failed", code: err.code },
        { status: upstreamRes.status, headers: createNoStoreHeaders() }
      );
    }

    tokenData = await upstreamRes.json();
  } catch {
    return NextResponse.json(
      { detail: "Backend authentication service unavailable" },
      { status: 503, headers: createNoStoreHeaders() }
    );
  }

  let user: User;
  try {
    const meRes = await fetchBackendWithClientIdentity(`${env.BACKEND_INTERNAL_URL}/api/v1/auth/me`, {
      headers: {
        Authorization: `Bearer ${tokenData.access_token}`,
      },
    });
    if (!meRes.ok) {
      return NextResponse.json(
        { detail: "Failed to retrieve user profile after Google authentication" },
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

  cookieStore.set(BFF_COOKIE_NAME, tokenData.refresh_token, {
    ...getRefreshCookieOptions(7 * 24 * 60 * 60, BFF_COOKIE_NAME),
  });

  const payload: SessionResponse & { return_to: string } = {
    user,
    access_token: tokenData.access_token,
    expires_in: tokenData.expires_in,
    return_to: safeReturnTo,
  };

  return NextResponse.json(payload, {
    status: 200,
    headers: createNoStoreHeaders(),
  });
}





