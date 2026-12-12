"use client";

import React, { useEffect, useState } from "react";
import { QueryClientProvider } from "@tanstack/react-query";
import { clearAccountClientState, getQueryClient } from "@/lib/query-client";
import { useAuthStore } from "@/lib/auth-store";
import { authApi } from "@/lib/api/auth";
import { initAuthSync } from "@/lib/auth-sync";
import { AxiomThemeProvider } from "@/components/providers/AxiomThemeProvider";
import { useNotificationPollingController } from "@/lib/notifications/use-notifications";
import { NotificationDrawerProvider } from "@/components/notifications/NotificationDrawerProvider";

interface AppProvidersProps {
  children: React.ReactNode;
}

function NotificationPollingBridge() {
  useNotificationPollingController();
  return null;
}

/**
 * Root providers component for client-side state, React Query,
 * and cross-tab authentication synchronization.
 */
export function AppProviders({ children }: AppProvidersProps) {
  const [queryClient] = useState(() => getQueryClient());

  useEffect(() => {
    let lastAuthenticatedUserId = useAuthStore.getState().user?.id ?? null;

    // 1. Initialize cross-tab synchronization and account-boundary cache cleanup
    const cleanupSync = initAuthSync(() => {
      lastAuthenticatedUserId = null;
      clearAccountClientState(queryClient);
    });

    const unsubscribeAuth = useAuthStore.subscribe((state) => {
      const nextUserId = state.user?.id ?? null;
      if (nextUserId && lastAuthenticatedUserId && nextUserId !== lastAuthenticatedUserId) {
        clearAccountClientState(queryClient);
      }
      if (nextUserId) {
        lastAuthenticatedUserId = nextUserId;
      } else if (!state.isAuthenticated) {
        lastAuthenticatedUserId = null;
      }
    });

    // 2. Perform initial session hydration from HttpOnly refresh cookie
    let isMounted = true;
    async function hydrateSession() {
      try {
        const session = await authApi.getSession();
        if (isMounted) {
          if (session.access_token && session.user && session.expires_in) {
            useAuthStore.getState().setSession(
              session.access_token,
              session.expires_in,
              session.user
            );
          } else {
            useAuthStore.getState().clearSession();
            clearAccountClientState(queryClient);
          }
        }
      } catch {
        if (isMounted) {
          useAuthStore.getState().clearSession();
          clearAccountClientState(queryClient);
        }
      } finally {
        if (isMounted) {
          useAuthStore.getState().setInitializing(false);
        }
      }
    }

    hydrateSession();

    return () => {
      isMounted = false;
      unsubscribeAuth();
      cleanupSync();
    };
  }, [queryClient]);

  return (
    <QueryClientProvider client={queryClient}>
      <AxiomThemeProvider>
        <NotificationPollingBridge />
        <NotificationDrawerProvider>{children}</NotificationDrawerProvider>
      </AxiomThemeProvider>
    </QueryClientProvider>
  );
}
