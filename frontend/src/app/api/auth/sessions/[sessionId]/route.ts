import { cookies } from "next/headers";
import { NextResponse } from "next/server";
import { env } from "@/lib/env";
import { fetchBackendWithClientIdentity, clearAuthCookies, refreshForAuthMutation, safeUpstreamError, setAuthCookies, validateAuthMutation } from "@/lib/auth-bff";
import { createNoStoreHeaders } from "@/lib/security";

export async function DELETE(request: Request, context: { params: Promise<{ sessionId: string }> }) {
  const rejected = validateAuthMutation(request);
  if (rejected) return rejected;
  const { sessionId } = await context.params;
  if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(sessionId)) {
    return NextResponse.json({ detail: "Session not found", code: "NOT_FOUND" }, { status: 404, headers: createNoStoreHeaders() });
  }
  const cookieStore = await cookies();
  const refreshed = await refreshForAuthMutation(cookieStore);
  if (refreshed.error) return refreshed.error;
  try {
    const response = await fetchBackendWithClientIdentity(`${env.BACKEND_INTERNAL_URL}/api/v1/auth/sessions/${sessionId}`, {
      method: "DELETE", headers: { Authorization: `Bearer ${refreshed.tokenData.access_token}` }, cache: "no-store",
    });
    if (!response.ok) {
      if (response.status >= 500 || response.status === 401) {
        // The mutation outcome is unknown. Keep the rotated current-family cookie;
        // it remains server-authoritative and will fail refresh if this was current.
        setAuthCookies(cookieStore, refreshed.tokenData.refresh_token);
        return NextResponse.json({ detail: "The result is uncertain. Sign in again before continuing.", code: "AUTH_MUTATION_OUTCOME_UNCERTAIN" },
          { status: 503, headers: createNoStoreHeaders() });
      }
      setAuthCookies(cookieStore, refreshed.tokenData.refresh_token);
      return safeUpstreamError(response);
    }
    const result = await response.json() as { session_id: string; revoked_current: boolean; message: string };
    if (result.revoked_current) clearAuthCookies(cookieStore);
    else setAuthCookies(cookieStore, refreshed.tokenData.refresh_token);
    return NextResponse.json(result, { status: response.status, headers: createNoStoreHeaders() });
  } catch {
    // The target may have been another session. Do not destroy the current one
    // merely because the response was lost; a revoked current family cannot refresh.
    setAuthCookies(cookieStore, refreshed.tokenData.refresh_token);
    return NextResponse.json({ detail: "The result is uncertain. Sign in again before continuing.", code: "AUTH_MUTATION_OUTCOME_UNCERTAIN" },
      { status: 503, headers: createNoStoreHeaders() });
  }
}
