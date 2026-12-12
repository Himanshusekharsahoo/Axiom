import { NextResponse } from "next/server";
import { cookies } from "next/headers";
import { z } from "zod";
import { env } from "@/lib/env";
import { fetchBackendWithClientIdentity } from "@/lib/auth-bff";
import {
  BFF_COOKIE_NAME,
  GOOGLE_LINK_TX_COOKIE_NAME,
  createNoStoreHeaders,
  getGoogleOAuthCookieOptions,
  getRefreshCookieOptions,
  validateCsrfHeader,
  validateSameOrigin,
} from "@/lib/security";
import { getSafeRedirectPath } from "@/lib/safe-redirect";
import type { SessionResponse, TokenResponse, User } from "@/types/auth";

const linkSchema = z.object({
  password: z.string().min(1, "Password is required").max(128),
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

  const parsed = linkSchema.safeParse(body);
  if (!parsed.success) {
    return NextResponse.json(
      { detail: parsed.error.errors[0]?.message || "Password is required" },
      { status: 422, headers: createNoStoreHeaders() }
    );
  }

  const cookieStore = await cookies();
  const linkCookieRaw = cookieStore.get(GOOGLE_LINK_TX_COOKIE_NAME)?.value;

  // Clear single-use link transaction cookie immediately
  cookieStore.set(GOOGLE_LINK_TX_COOKIE_NAME, "", {
    ...getGoogleOAuthCookieOptions(0, GOOGLE_LINK_TX_COOKIE_NAME),
    maxAge: 0,
  });

  if (!linkCookieRaw) {
    return NextResponse.json(
      {
        detail: "Account linking session expired. Please sign in with Google again.",
        code: "INVALID_LINK_TOKEN",
      },
      { status: 401, headers: createNoStoreHeaders() }
    );
  }

  let linkToken = "";
  let safeReturnTo = "/workspaces";
  try {
    const parsedCookie = JSON.parse(linkCookieRaw) as {
      link_token?: string;
      return_to?: string;
    };
    if (!parsedCookie.link_token) {
      throw new Error("Missing link token");
    }
    linkToken = parsedCookie.link_token;
    safeReturnTo = getSafeRedirectPath(parsedCookie.return_to);
  } catch {
    return NextResponse.json(
      {
        detail: "Invalid account linking session. Please sign in with Google again.",
        code: "INVALID_LINK_TOKEN",
      },
      { status: 401, headers: createNoStoreHeaders() }
    );
  }

  let tokenData: TokenResponse;
  try {
    const upstreamRes = await fetchBackendWithClientIdentity(`${env.BACKEND_INTERNAL_URL}/api/v1/auth/google/link`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        link_token: linkToken,
        password: parsed.data.password,
      }),
    });

    if (!upstreamRes.ok) {
      const err = await upstreamRes
        .json()
        .catch(() => ({ detail: "Account linking failed" }));
      return NextResponse.json(
        { detail: err.detail || "Account linking failed", code: err.code },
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
        { detail: "Failed to retrieve user profile after account linking" },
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
