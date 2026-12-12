import { NextResponse } from "next/server";
import { env } from "@/lib/env";
import { fetchBackendWithClientIdentity } from "@/lib/auth-bff";
import { createNoStoreHeaders, validateSameOrigin } from "@/lib/security";

export async function GET(request: Request) {
  if (!validateSameOrigin(request)) {
    return NextResponse.json(
      { detail: "Cross-origin request rejected" },
      { status: 403, headers: createNoStoreHeaders() }
    );
  }

  const authHeader = request.headers.get("authorization");
  if (!authHeader) {
    return NextResponse.json(
      { detail: "Not authenticated" },
      { status: 401, headers: createNoStoreHeaders() }
    );
  }

  try {
    const upstreamRes = await fetchBackendWithClientIdentity(`${env.BACKEND_INTERNAL_URL}/api/v1/auth/me`, {
      headers: {
        Authorization: authHeader,
      },
    });

    if (!upstreamRes.ok) {
      return NextResponse.json(
        { detail: "Failed to retrieve user" },
        { status: upstreamRes.status, headers: createNoStoreHeaders() }
      );
    }

    const user = await upstreamRes.json();
    return NextResponse.json(user, {
      status: 200,
      headers: createNoStoreHeaders(),
    });
  } catch (err) {
    return NextResponse.json(
      { detail: "Identity service unavailable" },
      { status: 503, headers: createNoStoreHeaders() }
    );
  }
}
