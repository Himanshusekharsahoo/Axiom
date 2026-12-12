import type {
  GoogleAuthCallbackRequest,
  GoogleAuthCallbackResponse,
  GoogleAuthLinkRequest,
  GoogleAuthStartRequest,
  GoogleAuthStartResponse,
  SessionResponse,
  User,
  UserProfileUpdateRequest,
  AccountSecurityResponse,
  UserLoginRequest,
  UserRegisterRequest,
} from "@/types/auth";
import { useAuthStore } from "@/lib/auth-store";
import { captureAuthRevision, isAuthRevisionCurrent, invalidateAuthSession, withAuthSessionLock } from "@/lib/auth-sync";
import { clearAccountClientState } from "@/lib/query-client";
import { apiClient } from "@/lib/api/client";

export class AuthApiError extends Error {
  code?: string;
  status?: number;
  email?: string;

  constructor(
    message: string,
    options?: { code?: string; status?: number; email?: string }
  ) {
    super(message);
    this.name = "AuthApiError";
    this.code = options?.code;
    this.status = options?.status;
    this.email = options?.email;
  }
}

interface PasswordChangeRequest { current_password: string; new_password: string }
interface LogoutAllResponse { sessions_revoked: number; message: string }
export interface LogoutResponse { message: string; server_revocation: "confirmed" | "not_attempted" }
interface SessionRevocationResponse { session_id: string; revoked_current: boolean; message: string }
export type ThemePreference = "light" | "dark" | "system";
export interface UserPreferences {
  theme_preference: ThemePreference;
  max_search_results: number;
  max_perspective_count: number;
  is_persisted: boolean;
  created_at: string | null;
  updated_at: string | null;
}
export type UserPreferencesUpdate = Partial<Pick<UserPreferences, "theme_preference" | "max_search_results" | "max_perspective_count">>;
export type UserPreferencesResetScope = "appearance" | "research" | "all";
export interface AuthSessionItem {
  session_id: string;
  is_current: boolean;
  created_at: string;
  last_refreshed_at: string;
  expires_at: string;
  client_label: string | null;
}
export interface AuthSessionListResponse {
  items: AuthSessionItem[];
  total: number;
  limit: number;
  offset: number;
  has_more: boolean;
  truncated: boolean;
  next_offset: number | null;
}

async function securityMutation<T>(
  path: string,
  method: "POST" | "DELETE",
  body?: unknown,
  invalidateOnSuccess: (result: T) => boolean = () => true,
  clearOnUncertain = true,
): Promise<T> {
  const startingRevision = captureAuthRevision();
  const startingState = useAuthStore.getState();
  const userId = startingState.user?.id;
  const startingAccessToken = startingState.accessToken;
  const response = await fetch(path, {
    method,
    headers: { "Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest" },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    if (clearOnUncertain && response.status >= 500
        && data?.code === "AUTH_MUTATION_OUTCOME_UNCERTAIN" && userId) {
      const currentState = useAuthStore.getState();
      if (isAuthRevisionCurrent(startingRevision)
          && currentState.user?.id === userId
          && currentState.accessToken === startingAccessToken) {
        invalidateAuthSession(userId);
        clearAccountClientState();
      }
    }
    throw new AuthApiError(data?.detail || "Authentication security request failed", {
      code: data?.code, status: response.status,
    });
  }
  if (userId && invalidateOnSuccess(data as T)) {
    const currentState = useAuthStore.getState();
    if (isAuthRevisionCurrent(startingRevision)
        && currentState.user?.id === userId
        && currentState.accessToken === startingAccessToken) {
      invalidateAuthSession(userId);
      clearAccountClientState();
    }
  }
  return data as T;
}

export const authApi = {
  getCurrentUser: (): Promise<User> => apiClient<User>("/api/v1/auth/me"),

  updateCurrentUser: (data: UserProfileUpdateRequest): Promise<User> =>
    apiClient<User>("/api/v1/auth/me", { method: "PATCH", body: JSON.stringify(data) }),

  getAccountSecurity: (): Promise<AccountSecurityResponse> =>
    apiClient<AccountSecurityResponse>("/api/v1/auth/security"),

  getPreferences: (): Promise<UserPreferences> => apiClient<UserPreferences>("/api/v1/auth/preferences"),
  updatePreferences: (data: UserPreferencesUpdate): Promise<UserPreferences> =>
    apiClient<UserPreferences>("/api/v1/auth/preferences", { method: "PATCH", body: JSON.stringify(data) }),
  resetPreferences: (scope: UserPreferencesResetScope): Promise<UserPreferences> =>
    apiClient<UserPreferences>("/api/v1/auth/preferences/reset", { method: "POST", body: JSON.stringify({ scope }) }),

  /**
   * Submits login credentials to the Next.js BFF proxy.
   * BFF sets HttpOnly cookie and returns access token + user.
   */
  login: async (credentials: UserLoginRequest): Promise<SessionResponse> => withAuthSessionLock(async () => {
    const res = await fetch("/api/auth/login", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Requested-With": "XMLHttpRequest",
      },
      body: JSON.stringify(credentials),
    });

    if (!res.ok) {
      const error = await res.json().catch(() => ({ detail: "Login failed" }));
      throw new Error(error.detail || "Login failed");
    }

    return res.json();
  }),

  /**
   * Rehydrates session state from the HttpOnly refresh token cookie.
   * Explicit POST request protected against caching.
   */
  getSession: async (): Promise<SessionResponse> => {
    return withAuthSessionLock(async () => {
      const authRevision = captureAuthRevision();
      const res = await fetch("/api/auth/session", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest" },
      });
      if (!isAuthRevisionCurrent(authRevision)) return { user: null, access_token: null, expires_in: null };
      if (!res.ok) return { user: null, access_token: null, expires_in: null };
      return res.json();
    });
  },

  changePassword: (data: PasswordChangeRequest): Promise<{ message: string }> =>
    withAuthSessionLock(() => securityMutation("/api/auth/change-password", "POST", data)),

  listSessions: (limit = 50, offset = 0): Promise<AuthSessionListResponse> => {
    const query = new URLSearchParams({ limit: String(limit), offset: String(offset) });
    return apiClient<AuthSessionListResponse>(`/api/v1/auth/sessions?${query.toString()}`);
  },

  logoutAll: (): Promise<LogoutAllResponse> =>
    withAuthSessionLock(() => securityMutation("/api/auth/logout-all", "POST")),

  revokeSession: (sessionId: string): Promise<SessionRevocationResponse> =>
    withAuthSessionLock(() => securityMutation(
      `/api/auth/sessions/${encodeURIComponent(sessionId)}`, "DELETE", undefined,
      (result) => result.revoked_current,
      false,
    )),

  /**
   * Revokes refresh token in backend and clears HttpOnly cookie.
   */
  logout: async (): Promise<LogoutResponse> => withAuthSessionLock(async () => {
    try {
      const response = await fetch("/api/auth/logout", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Requested-With": "XMLHttpRequest",
        },
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        throw new AuthApiError(data?.detail || "Sign-out outcome could not be confirmed", {
          code: data?.code, status: response.status,
        });
      }
      return data as LogoutResponse;
    } catch (error) {
      if (error instanceof AuthApiError) throw error;
      // The BFF clears local cookies even when upstream revocation is uncertain.
      throw new AuthApiError("Local sign-out completed, but server-side revocation could not be confirmed", {
        code: "AUTH_MUTATION_OUTCOME_UNCERTAIN", status: 503,
      });
    }
  }),

  /**
   * Registers a new account via the backend.
   */
  register: async (data: UserRegisterRequest): Promise<User> => {
    const res = await fetch("/api/v1/auth/register", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    });

    if (!res.ok) {
      const error = await res.json().catch(() => ({ detail: "Registration failed" }));
      throw new Error(error.detail || "Registration failed");
    }

    return res.json();
  },

  /**
   * Initiates Google OAuth 2.0 / OIDC authorization via the BFF.
   */
  startGoogleAuth: async (
    params: GoogleAuthStartRequest = {}
  ): Promise<GoogleAuthStartResponse> => {
    const res = await fetch("/api/auth/google/start", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Requested-With": "XMLHttpRequest",
      },
      body: JSON.stringify(params),
    });

    if (!res.ok) {
      const error = await res
        .json()
        .catch(() => ({ detail: "Unable to start Google sign-in" }));
      throw new AuthApiError(error.detail || "Unable to start Google sign-in", {
        code: error.code,
        status: res.status,
      });
    }

    return res.json();
  },

  /**
   * Completes Google OAuth 2.0 callback exchange via the BFF.
   */
  completeGoogleAuth: async (
    params: GoogleAuthCallbackRequest
  ): Promise<GoogleAuthCallbackResponse> => withAuthSessionLock(async () => {
    const res = await fetch("/api/auth/google/callback", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Requested-With": "XMLHttpRequest",
      },
      body: JSON.stringify(params),
    });

    if (!res.ok) {
      const error = await res
        .json()
        .catch(() => ({ detail: "Google authentication failed" }));
      throw new AuthApiError(error.detail || "Google authentication failed", {
        code: error.code,
        status: res.status,
        email: error.email,
      });
    }

    return res.json();
  }),

  /**
   * Links a verified Google identity to an existing account after password confirmation.
   */
  linkGoogleAccount: async (
    params: GoogleAuthLinkRequest
  ): Promise<GoogleAuthCallbackResponse> => withAuthSessionLock(async () => {
    const res = await fetch("/api/auth/google/link", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Requested-With": "XMLHttpRequest",
      },
      body: JSON.stringify(params),
    });

    if (!res.ok) {
      const error = await res
        .json()
        .catch(() => ({ detail: "Account linking failed" }));
      throw new AuthApiError(error.detail || "Account linking failed", {
        code: error.code,
        status: res.status,
      });
    }

    return res.json();
  }),
};
