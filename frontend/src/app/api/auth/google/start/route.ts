import { NextResponse } from "next/server";
import { cookies } from "next/headers";
import { z } from "zod";
import { env } from "@/lib/env";
import { fetchBackendWithClientIdentity } from "@/lib/auth-bff";
import {
  GOOGLE_OAUTH_TX_COOKIE_NAME,
  createNoStoreHeaders,
  getGoogleOAuthCookieOptions,
  validateCsrfHeader,
  validateSameOrigin,
} from "@/lib/security";
import { getSafeRedirectPath } from "@/lib/safe-redirect";

const startSchema = z.object({
  mode: z.enum(["signin", "signup"]).optional().default("signin"),
  returnTo: z.string().max(512).optional(),
});

function resolveGoogleRedirectUri(request: Request): string {
  const configuredOrigin = new URL(env.NEXT_PUBLIC_APP_URL).origin;
  const originHeader = request.headers.get("origin");
  if (originHeader) {
    try {
      const reqOrigin = new URL(originHeader).origin;
      if (
        env.NODE_ENV !== "production" &&
        (reqOrigin === "http://localhost:3000" || reqOrigin === "http://127.0.0.1:3000")
      ) {
        return `${reqOrigin}/auth/callback/google`;
      }
    } catch {
      // Fall back to configured origin
    }
  }
  return `${configuredOrigin}/auth/callback/google`;
}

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

  let body: unknown = {};
  try {
    const rawText = await request.text();
    if (rawText.trim()) {
      body = JSON.parse(rawText);
    }
  } catch {
    return NextResponse.json(
      { detail: "Malformed JSON payload" },
      { status: 400, headers: createNoStoreHeaders() }
    );
  }

  const parsed = startSchema.safeParse(body);
  if (!parsed.success) {
    return NextResponse.json(
      { detail: parsed.error.errors[0]?.message || "Validation error" },
      { status: 422, headers: createNoStoreHeaders() }
    );
  }

  const safeReturnTo = getSafeRedirectPath(parsed.data.returnTo);
  const redirectUri = resolveGoogleRedirectUri(request);

  let authInit: {
    authorization_url: string;
    state: string;
    state_token: string;
    expires_in: number;
  };
  try {
    const upstreamRes = await fetchBackendWithClientIdentity(`${env.BACKEND_INTERNAL_URL}/api/v1/auth/google/authorize`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        mode: parsed.data.mode,
        redirect_uri: redirectUri,
        return_to: safeReturnTo,
      }),
    });

    if (!upstreamRes.ok) {
      const err = await upstreamRes
        .json()
        .catch(() => ({ detail: "Google Sign-In is currently unavailable" }));
      return NextResponse.json(
        {
          detail: err.detail || "Google Sign-In is currently unavailable",
          code: err.code,
        },
        { status: upstreamRes.status, headers: createNoStoreHeaders() }
      );
    }

    authInit = await upstreamRes.json();
  } catch {
    return NextResponse.json(
      { detail: "Backend authentication service unavailable" },
      { status: 503, headers: createNoStoreHeaders() }
    );
  }

  const cookieStore = await cookies();
  const txPayload = JSON.stringify({
    state_token: authInit.state_token,
    return_to: safeReturnTo,
  });
  const cookieOpts = getGoogleOAuthCookieOptions(
    authInit.expires_in || 600,
    GOOGLE_OAUTH_TX_COOKIE_NAME
  );
  cookieStore.set(GOOGLE_OAUTH_TX_COOKIE_NAME, txPayload, cookieOpts);

  return NextResponse.json(
    { authorization_url: authInit.authorization_url },
    { status: 200, headers: createNoStoreHeaders() }
  );
}
