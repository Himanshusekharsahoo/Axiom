import type { AuthSyncMessage } from "@/types/auth";
import { useAuthStore } from "./auth-store";

export const AUTH_SYNC_CHANNEL_NAME = "axiom_auth_sync";
export const REFRESH_LOCK_NAME = "axiom_auth_refresh";

let authSyncChannel: BroadcastChannel | null = null;
let inFlightRefreshPromise: Promise<string | null> | null = null;
let sessionClearedListener: (() => void) | null = null;
let authRevision = 0;
let localSessionOperation: Promise<void> = Promise.resolve();

export function captureAuthRevision(): number { return authRevision; }
export function isAuthRevisionCurrent(revision: number): boolean { return revision === authRevision; }

/**
 * Initializes cross-tab synchronization listener.
 * Broadcasts ONLY non-sensitive coordination events.
 * NEVER broadcasts access tokens, refresh tokens, or user credentials.
 */
export function initAuthSync(onLogoutOrInvalidated?: () => void): () => void {
  sessionClearedListener = onLogoutOrInvalidated ?? null;

  if (typeof window === "undefined" || !("BroadcastChannel" in window)) {
    return () => {
      if (sessionClearedListener === (onLogoutOrInvalidated ?? null)) {
        sessionClearedListener = null;
      }
    };
  }

  if (!authSyncChannel) {
    authSyncChannel = new BroadcastChannel(AUTH_SYNC_CHANNEL_NAME);
  }

  const handleMessage = async (event: MessageEvent<AuthSyncMessage>) => {
    const message = event.data;
    if (!message || typeof message.type !== "string") return;
    if (message.userId && useAuthStore.getState().user?.id !== message.userId) return;

    switch (message.type) {
      case "LOGOUT_REQUESTED": {
        // Clear local in-memory session immediately
        authRevision += 1;
        useAuthStore.getState().clearSession();
        if (onLogoutOrInvalidated) {
          onLogoutOrInvalidated();
        }
        break;
      }
      case "SESSION_INVALIDATED": {
        // Preserve session-expired routing cue when another tab invalidates the session.
        authRevision += 1;
        useAuthStore.getState().clearSession("session-expired");
        if (onLogoutOrInvalidated) {
          onLogoutOrInvalidated();
        }
        break;
      }
      case "SESSION_REFRESHED": {
        // Sibling tab refreshed the backend cookie.
        // If our current token is missing or near expiration, rehydrate our own token.
        const state = useAuthStore.getState();
        const now = Date.now();
        if (!state.accessToken || !state.expiresAt || state.expiresAt - now < 60_000) {
          coordinateTokenRefresh().catch((err) => {
            console.warn("Cross-tab session rehydration failed:", err);
          });
        }
        break;
      }
      default:
        break;
    }
  };

  authSyncChannel.addEventListener("message", handleMessage);

  return () => {
    if (sessionClearedListener === (onLogoutOrInvalidated ?? null)) {
      sessionClearedListener = null;
    }
    if (authSyncChannel) {
      authSyncChannel.removeEventListener("message", handleMessage);
    }
  };
}

/**
 * Broadcasts a non-sensitive coordination message to all sibling tabs.
 */
export function broadcastAuthSync(type: AuthSyncMessage["type"], userId?: string) {
  if (typeof window === "undefined" || !("BroadcastChannel" in window)) {
    return;
  }

  try {
    if (!authSyncChannel) {
      authSyncChannel = new BroadcastChannel(AUTH_SYNC_CHANNEL_NAME);
    }
    authSyncChannel.postMessage({
      type,
      timestamp: Date.now(),
      ...(userId ? { userId } : {}),
    } satisfies AuthSyncMessage);
  } catch (err) {
    console.warn("Failed to broadcast auth sync message:", err);
  }
}

/**
 * Executes the actual POST /api/auth/session refresh call to the BFF.
 */
async function executeSessionRefresh(): Promise<string | null> {
  const startingRevision = authRevision;
  try {
    const res = await fetch("/api/auth/session", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Requested-With": "XMLHttpRequest",
        "X-Axiom-Client": "axiom-web",
      },
    });

    if (!res.ok) {
      if (startingRevision !== authRevision) return null;
      useAuthStore.getState().clearSession();
      broadcastAuthSync("SESSION_INVALIDATED");
      sessionClearedListener?.();
      return null;
    }

    const data = await res.json();
    if (startingRevision !== authRevision) return null;
    if (data.access_token && data.user && data.expires_in) {
      useAuthStore.getState().setSession(data.access_token, data.expires_in, data.user);
      broadcastAuthSync("SESSION_REFRESHED");
      return data.access_token;
    }

    if (startingRevision === authRevision) useAuthStore.getState().clearSession();
    broadcastAuthSync("SESSION_INVALIDATED");
    if (startingRevision === authRevision) sessionClearedListener?.();
    return null;
  } catch (err) {
    console.error("Session refresh network failure:", err);
    return null;
  }
}

/** Use browser-wide Web Locks when available; the fallback serializes only this tab/runtime. */
export async function withAuthSessionLock<T>(operation: () => Promise<T>): Promise<T> {
  if (typeof navigator !== "undefined" && navigator.locks?.request) {
    return navigator.locks.request(REFRESH_LOCK_NAME, operation);
  }
  let release!: () => void;
  const previous = localSessionOperation;
  localSessionOperation = new Promise<void>((resolve) => { release = resolve; });
  await previous;
  try { return await operation(); } finally { release(); }
}

/** Invalidate stale in-flight refresh results after a confirmed account revocation. */
export function invalidateAuthSession(userId?: string): void {
  authRevision += 1;
  useAuthStore.getState().clearSession("session-expired");
  broadcastAuthSync("SESSION_INVALIDATED", userId);
  sessionClearedListener?.();
}

/**
 * Coordinates token refresh using the Web Locks API where supported.
 * Ensures only one tab performs a refresh operation at a time.
 * Waiting tabs re-check their state after acquiring the lock to avoid redundant calls.
 */
export async function coordinateTokenRefresh(): Promise<string | null> {
  if (typeof window === "undefined") {
    return null;
  }

  // 1. Web Locks API implementation (Supported in all modern browsers)
  if (typeof navigator !== "undefined" && "locks" in navigator && navigator.locks?.request) {
    try {
      return await navigator.locks.request(REFRESH_LOCK_NAME, async () => {
        // Re-check authentication state after acquiring lock
        const state = useAuthStore.getState();
        const now = Date.now();
        // If a sibling tab already rotated the token and our session has > 60s left, reuse
        if (state.accessToken && state.expiresAt && state.expiresAt - now > 60_000) {
          return state.accessToken;
        }

        return await executeSessionRefresh();
      });
    } catch (lockError) {
      console.warn("Web Locks request failed, falling back to local promise coordination:", lockError);
    }
  }

  // 2. Tab-local fallback for environments lacking Web Locks. This is not cross-tab exclusion.
  return withAuthSessionLock(async () => {
    if (inFlightRefreshPromise) return inFlightRefreshPromise;
    inFlightRefreshPromise = executeSessionRefresh().finally(() => { inFlightRefreshPromise = null; });
    return inFlightRefreshPromise;
  });
}
