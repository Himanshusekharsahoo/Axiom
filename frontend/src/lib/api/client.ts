import { ApiError } from "@/types/api";
import { useAuthStore } from "@/lib/auth-store";
import { coordinateTokenRefresh } from "@/lib/auth-sync";

interface RequestOptions extends RequestInit {
  params?: Record<string, string | number | boolean | undefined | null>;
  skipAuth?: boolean;
  retryAuthOn401?: boolean;
}

/**
 * Base HTTP client injecting ephemeral in-memory access tokens and handling errors.
 */
export async function apiClient<T>(
  endpoint: string,
  options: RequestOptions = {}
): Promise<T> {
  const { params, skipAuth = false, retryAuthOn401 = true, headers: customHeaders, ...fetchOptions } = options;

  let url = endpoint;
  if (params) {
    const searchParams = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value !== undefined && value !== null) {
        searchParams.append(key, String(value));
      }
    }
    const queryString = searchParams.toString();
    if (queryString) {
      url += (url.includes("?") ? "&" : "?") + queryString;
    }
  }

  const headers = new Headers(customHeaders);
  if (!headers.has("Content-Type") && !(fetchOptions.body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
  }

  // Inject in-memory access token unless skipAuth is explicitly requested
  if (!skipAuth) {
    let token = useAuthStore.getState().accessToken;

    // Check if current in-memory token is close to expiry
    const expiresAt = useAuthStore.getState().expiresAt;
    if (!token || (expiresAt && expiresAt - Date.now() < 30_000)) {
      // Coordinate token refresh before sending request
      token = await coordinateTokenRefresh();
    }

    if (token) {
      headers.set("Authorization", `Bearer ${token}`);
    }
  }

  let response: Response;
  try {
    response = await fetch(url, {
      ...fetchOptions,
      headers,
    });
  } catch (err) {
    throw new ApiError(0, err instanceof Error ? err.message : "Network error");
  }

  // If 401 Unauthorized occurs on an authenticated route, attempt silent refresh once and retry
  if (response.status === 401 && !skipAuth && retryAuthOn401) {
    const freshToken = await coordinateTokenRefresh();
    if (freshToken) {
      headers.set("Authorization", `Bearer ${freshToken}`);
      try {
        response = await fetch(url, {
          ...fetchOptions,
          headers,
        });
      } catch (err) {
        throw new ApiError(0, err instanceof Error ? err.message : "Network retry error");
      }
    }
  }

  if (!response.ok) {
    let errorMessage = `HTTP Error ${response.status}: ${response.statusText}`;
    let errorCode: string | undefined;

    try {
      const errorJson = await response.json();
      if (errorJson && typeof errorJson === "object") {
        errorMessage = errorJson.detail || errorMessage;
        errorCode = errorJson.code;
      }
    } catch {
      // Non-JSON error response
    }

    throw new ApiError(response.status, errorMessage, errorCode);
  }

  // Handle empty responses (e.g. 204 No Content)
  if (response.status === 204) {
    return {} as T;
  }

  return response.json() as Promise<T>;
}
