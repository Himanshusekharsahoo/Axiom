import { NextResponse } from "next/server";
import { z } from "zod";
import { cookies } from "next/headers";
import { env } from "@/lib/env";
import { fetchBackendWithClientIdentity } from "@/lib/auth-bff";
import {
  createNoStoreHeaders,
  getRefreshCookieOptions,
  validateCsrfHeader,
  validateSameOrigin,
} from "@/lib/security";
import type { SessionResponse, TokenResponse, User } from "@/types/auth";

const loginSchema = z.object({
  email: z.string().email("Invalid email address"),
  password: z.string().min(1, "Password is required"),
});

export async function POST(request: Request) {
  // 1. Security controls: Same-origin and CSRF header verification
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

  // 2. Request validation
  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return NextResponse.json(
      { detail: "Malformed JSON payload" },
      { status: 400, headers: createNoStoreHeaders() }
    );
  }

  const parseResult = loginSchema.safeParse(body);
  if (!parseResult.success) {
    return NextResponse.json(
      { detail: parseResult.error.errors[0]?.message || "Validation error" },
      { status: 422, headers: createNoStoreHeaders() }
    );
  }

  const { email, password } = parseResult.data;

  // 3. Upstream login call to FastAPI backend
  let tokenData: TokenResponse;
  try {
    const upstreamRes = await fetchBackendWithClientIdentity(`${env.BACKEND_INTERNAL_URL}/api/v1/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, password }),
    });

    if (!upstreamRes.ok) {
      const err = await upstreamRes.json().catch(() => ({ detail: "Authentication failed" }));
      return NextResponse.json(
        { detail: err.detail || "Invalid email or password", code: err.code },
        { status: upstreamRes.status, headers: createNoStoreHeaders() }
      );
    }

    tokenData = await upstreamRes.json();
  } catch (err) {
    return NextResponse.json(
      { detail: "Backend authentication service unavailable" },
      { status: 503, headers: createNoStoreHeaders() }
    );
  }

  // 4. Retrieve user profile using the fresh access token
  let user: User;
  try {
    const meRes = await fetchBackendWithClientIdentity(`${env.BACKEND_INTERNAL_URL}/api/v1/auth/me`, {
      headers: {
        Authorization: `Bearer ${tokenData.access_token}`,
      },
    });

    if (!meRes.ok) {
      return NextResponse.json(
        { detail: "Failed to retrieve user profile after authentication" },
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

  // 5. Set HttpOnly Secure SameSite refresh token cookie
  const cookieStore = await cookies();
  cookieStore.set(getRefreshCookieOptions(7 * 24 * 60 * 60).name, tokenData.refresh_token, {
    ...getRefreshCookieOptions(7 * 24 * 60 * 60),
  });

  // 6. Return in-memory access token + user profile. NEVER return refresh token in body!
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
