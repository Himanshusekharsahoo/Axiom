import { create } from "zustand";
import type { User } from "@/types/auth";

interface AuthState {
  accessToken: string | null;
  expiresAt: number | null;
  user: User | null;
  isAuthenticated: boolean;
  isInitializing: boolean;
  invalidationNotice: string | null;

  setSession: (accessToken: string, expiresIn: number, user: User) => void;
  clearSession: (notice?: string | null) => void;
  setUser: (user: User) => void;
  setInitializing: (isInitializing: boolean) => void;
}

// Module-level timer reference (never stored in state or serialized)
let refreshTimer: NodeJS.Timeout | null = null;

export const useAuthStore = create<AuthState>((set) => ({
  accessToken: null,
  expiresAt: null,
  user: null,
  isAuthenticated: false,
  isInitializing: true,
  invalidationNotice: null,

  setSession: (accessToken: string, expiresIn: number, user: User) => {
    const expiresAt = Date.now() + expiresIn * 1000;

    // Clear existing timer
    if (refreshTimer) {
      clearTimeout(refreshTimer);
      refreshTimer = null;
    }

    // Schedule silent refresh 60 seconds before access token expires
    // Default TTL is 900s (15 min), so refresh fires at 840s (14 min)
    const refreshDelayMs = Math.max((expiresIn - 60) * 1000, 5000);

    refreshTimer = setTimeout(() => {
      // Dynamic import to avoid circular dependency
      import("./auth-sync").then(({ coordinateTokenRefresh }) => {
        coordinateTokenRefresh().catch((err) => {
          console.warn("Silent token refresh failed:", err);
        });
      });
    }, refreshDelayMs);

    set({
      accessToken,
      expiresAt,
      user,
      isAuthenticated: true,
      isInitializing: false,
      invalidationNotice: null,
    });
  },

  clearSession: (notice: string | null = null) => {
    if (refreshTimer) {
      clearTimeout(refreshTimer);
      refreshTimer = null;
    }

    set({
      accessToken: null,
      expiresAt: null,
      user: null,
      isAuthenticated: false,
      isInitializing: false,
      invalidationNotice: notice ?? null,
    });
  },

  setUser: (user: User) => set({ user }),
  setInitializing: (isInitializing: boolean) => set({ isInitializing }),
}));
