import { cookies } from "next/headers";
import { NextResponse } from "next/server";
import { env } from "@/lib/env";
import { fetchBackendWithClientIdentity, clearAuthCookies, refreshForAuthMutation, safeUpstreamError, setAuthCookies, validateAuthMutation } from "@/lib/auth-bff";
import { createNoStoreHeaders } from "@/lib/security";

export async function POST(request: Request) {
  const rejected = validateAuthMutation(request);
  if (rejected) return rejected;
  const cookieStore = await cookies();
  const refreshed = await refreshForAuthMutation(cookieStore);
  if (refreshed.error) return refreshed.error;
  try {
    const response = await fetchBackendWithClientIdentity(`${env.BACKEND_INTERNAL_URL}/api/v1/auth/logout-all`, {
      method: "POST", headers: { Authorization: `Bearer ${refreshed.tokenData.access_token}` }, cache: "no-store",
    });
    if (response.ok) {
      clearAuthCookies(cookieStore);
      return NextResponse.json(await response.json(), { status: response.status, headers: createNoStoreHeaders() });
    }
    if (response.status >= 500 || response.status === 401) {
      clearAuthCookies(cookieStore);
      return NextResponse.json({ detail: "The result is uncertain. Sign in again before continuing.", code: "AUTH_MUTATION_OUTCOME_UNCERTAIN" },
        { status: 503, headers: createNoStoreHeaders() });
    }
    setAuthCookies(cookieStore, refreshed.tokenData.refresh_token);
    return safeUpstreamError(response);
  } catch {
    clearAuthCookies(cookieStore);
    return NextResponse.json({ detail: "The result is uncertain. Sign in again before continuing.", code: "AUTH_MUTATION_OUTCOME_UNCERTAIN" },
      { status: 503, headers: createNoStoreHeaders() });
  }
}
