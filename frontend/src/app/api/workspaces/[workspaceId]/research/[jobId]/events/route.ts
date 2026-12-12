import { cookies } from "next/headers";
import { env } from "@/lib/env";
import { fetchBackendWithClientIdentity } from "@/lib/auth-bff";
import {
  BFF_COOKIE_NAME,
  LEGACY_BFF_COOKIE_NAME,
  getRefreshCookieOptions,
  getRefreshTokenFromCookies,
} from "@/lib/security";

export const dynamic = "force-dynamic";

interface RouteParams {
  params: Promise<{
    workspaceId: string;
    jobId: string;
  }>;
}

/**
 * BFF Streaming SSE Proxy.
 * 
 * Proxies live Server-Sent Events from the FastAPI/Redis Streams backend to the browser.
 * Authenticates the user via the HttpOnly axiom_refresh_token cookie, forwards the Bearer
 * token server-side, and handles Last-Event-ID / cursor replay.
 * Explicitly detects upstream HTTP 410 (Event History Expired) and delivers a structured
 * SSE event to the client.
 */
export async function GET(request: Request, { params }: RouteParams) {
  const { workspaceId, jobId } = await params;

  // 1. Resolve access token: either from Authorization header or from HttpOnly refresh cookie
  let accessToken: string;

  const authHeader = request.headers.get("authorization");
  if (authHeader && authHeader.startsWith("Bearer ")) {
    accessToken = authHeader.substring(7).trim();
  } else {
    const cookieStore = await cookies();
    const refreshToken = getRefreshTokenFromCookies(cookieStore);

    if (!refreshToken) {
      return new Response(
        `event: error\ndata: {"detail":"Authentication required to stream research events","code":"AUTHENTICATION_REQUIRED"}\n\n`,
        {
          status: 401,
          headers: {
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache",
          },
        }
      );
    }

    // 2. Exchange refresh token for fresh access token and persist rotated refresh token
    try {
      const refreshRes = await fetchBackendWithClientIdentity(`${env.BACKEND_INTERNAL_URL}/api/v1/auth/refresh`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh_token: refreshToken }),
      });

      if (!refreshRes.ok) {
        if (refreshRes.status === 401) {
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
        }

        return new Response(
          `event: error\ndata: {"detail":"Session expired. Please log in again.","code":"SESSION_EXPIRED"}\n\n`,
          {
            status: 401,
            headers: {
              "Content-Type": "text/event-stream",
              "Cache-Control": "no-cache",
            },
          }
        );
      }

      const tokenData = (await refreshRes.json()) as {
        access_token: string;
        refresh_token?: string;
      };
      accessToken = tokenData.access_token;

      if (typeof tokenData.refresh_token === "string" && tokenData.refresh_token.length > 0) {
        cookieStore.set(BFF_COOKIE_NAME, tokenData.refresh_token, {
          ...getRefreshCookieOptions(7 * 24 * 60 * 60, BFF_COOKIE_NAME),
          name: BFF_COOKIE_NAME,
        });
        cookieStore.set(LEGACY_BFF_COOKIE_NAME, "", {
          ...getRefreshCookieOptions(0, LEGACY_BFF_COOKIE_NAME),
          name: LEGACY_BFF_COOKIE_NAME,
          maxAge: 0,
        });
      }
    } catch {
      return new Response(
        `event: error\ndata: {"detail":"Authentication service unavailable","code":"AUTH_UNAVAILABLE"}\n\n`,
        {
          status: 503,
          headers: {
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache",
          },
        }
      );
    }
  }

  // 3. Extract replay cursor from headers or query parameters
  const requestUrl = new URL(request.url);
  const cursorParam = requestUrl.searchParams.get("cursor");
  const lastEventId = request.headers.get("last-event-id") || cursorParam;

  const backendUrl = new URL(
    `${env.BACKEND_INTERNAL_URL}/api/v1/workspaces/${workspaceId}/research/${jobId}/events`
  );
  if (lastEventId) {
    backendUrl.searchParams.set("cursor", lastEventId);
  }

  const upstreamHeaders: Record<string, string> = {
    Authorization: `Bearer ${accessToken}`,
    Accept: "text/event-stream",
  };
  if (lastEventId) {
    upstreamHeaders["Last-Event-ID"] = lastEventId;
  }

  // 4. Connect to upstream FastAPI SSE stream
  let upstreamResponse: Response;
  try {
    upstreamResponse = await fetchBackendWithClientIdentity(backendUrl.toString(), {
      headers: upstreamHeaders,
    });
  } catch (fetchErr) {
    return new Response(
      `event: error\ndata: {"detail":"Failed to establish upstream event stream connection"}\n\n`,
      {
        status: 502,
        headers: {
          "Content-Type": "text/event-stream",
          "Cache-Control": "no-cache",
        },
      }
    );
  }

  // 5. Explicitly handle HTTP 410 (Event History Expired)
  if (upstreamResponse.status === 410) {
    const expiredPayload = JSON.stringify({
      detail: "Requested event history cursor has expired from stream retention",
      code: "EVENT_HISTORY_EXPIRED",
    });

    const stream = new ReadableStream({
      start(controller) {
        controller.enqueue(
          new TextEncoder().encode(
            `event: error.history_expired\ndata: ${expiredPayload}\n\n`
          )
        );
        controller.close();
      },
    });

    return new Response(stream, {
      status: 200,
      headers: {
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-cache, no-transform",
        Connection: "keep-alive",
        "X-Accel-Buffering": "no",
      },
    });
  }

  if (!upstreamResponse.ok || !upstreamResponse.body) {
    const errText = await upstreamResponse.text().catch(() => "Stream error");
    const responseHeaders: Record<string, string> = {
      "Content-Type": "text/event-stream",
      "Cache-Control": "no-cache",
    };
    const retryAfter = upstreamResponse.headers?.get("Retry-After");
    if (retryAfter) {
      responseHeaders["Retry-After"] = retryAfter;
    }
    const payload = JSON.stringify({
      detail: `Upstream stream returned status ${upstreamResponse.status}`,
      upstream: errText,
    });
    return new Response(`event: error\ndata: ${payload}\n\n`, {
      status: upstreamResponse.status,
      headers: responseHeaders,
    });
  }

  // 6. Transparently pipe the upstream stream to the client
  return new Response(upstreamResponse.body, {
    status: 200,
    headers: {
      "Content-Type": "text/event-stream",
      "Cache-Control": "no-cache, no-transform",
      Connection: "keep-alive",
      "X-Accel-Buffering": "no",
    },
  });
}
