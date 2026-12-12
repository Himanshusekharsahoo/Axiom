"use client";

import { useCallback, useEffect } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { authApi, type UserPreferences, type UserPreferencesResetScope, type UserPreferencesUpdate } from "@/lib/api/auth";
import { accountKeys, clearAccountClientState } from "@/lib/query-client";
import { captureAuthRevision, invalidateAuthSession, isAuthRevisionCurrent } from "@/lib/auth-sync";
import { useAuthStore } from "@/lib/auth-store";

export const DEFAULT_USER_PREFERENCES = {
  theme_preference: "system" as const,
  max_search_results: 10,
  max_perspective_count: 3,
};

export function isUserPreferences(value: unknown): value is UserPreferences {
  if (!value || typeof value !== "object") return false;
  const item = value as Record<string, unknown>;
  return (item.theme_preference === "light" || item.theme_preference === "dark" || item.theme_preference === "system")
    && Number.isInteger(item.max_search_results) && Number(item.max_search_results) >= 3 && Number(item.max_search_results) <= 30
    && Number.isInteger(item.max_perspective_count) && Number(item.max_perspective_count) >= 1 && Number(item.max_perspective_count) <= 8
    && typeof item.is_persisted === "boolean"
    && (item.created_at === null || typeof item.created_at === "string")
    && (item.updated_at === null || typeof item.updated_at === "string");
}

export class PreferencesResponseError extends Error {
  constructor() { super("Account preferences response was invalid"); this.name = "PreferencesResponseError"; }
}

export function useUserPreferences() {
  const userId = useAuthStore((state) => state.user?.id ?? null);
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: userId ? accountKeys.preferences(userId) : ["account", "anonymous", "preferences"],
    enabled: Boolean(userId),
    queryFn: async () => {
      const revision = captureAuthRevision();
      const response: unknown = await authApi.getPreferences();
      if (!isAuthRevisionCurrent(revision) || useAuthStore.getState().user?.id !== userId) throw new Error("Preference request became stale");
      if (!isUserPreferences(response)) throw new PreferencesResponseError();
      return response;
    },
    retry: (count, error) => {
      const status = (error as { status?: number })?.status;
      return status !== 401 && status !== 403 && count < 2;
    },
  });

  const mutation = useMutation({
    mutationFn: async (input: { changes?: UserPreferencesUpdate; reset?: UserPreferencesResetScope; userId: string; revision: number }) => {
      if (useAuthStore.getState().user?.id !== input.userId || !isAuthRevisionCurrent(input.revision)) throw new Error("Preference mutation became stale");
      const response: unknown = input.reset
        ? await authApi.resetPreferences(input.reset)
        : await authApi.updatePreferences(input.changes ?? {});
      if (useAuthStore.getState().user?.id !== input.userId || !isAuthRevisionCurrent(input.revision)) throw new Error("Preference mutation became stale");
      if (!isUserPreferences(response)) throw new PreferencesResponseError();
      return { response, userId: input.userId };
    },
    onSuccess: ({ response, userId: targetUserId }) => {
      if (useAuthStore.getState().user?.id === targetUserId) {
        queryClient.setQueryData(accountKeys.preferences(targetUserId), response);
      }
    },
    onError: (error, input) => {
      if (useAuthStore.getState().user?.id !== input.userId) return;
      const status = (error as { status?: number })?.status;
      if (status === 401 || status === 403) {
        invalidateAuthSession(input.userId);
        clearAccountClientState(queryClient);
      } else {
        void queryClient.invalidateQueries({ queryKey: accountKeys.preferences(input.userId) });
      }
    },
  });

  useEffect(() => {
    const status = (query.error as { status?: number } | null)?.status;
    if (query.isError && (status === 401 || status === 403) && userId && useAuthStore.getState().user?.id === userId) {
      invalidateAuthSession(userId);
      clearAccountClientState(queryClient);
    }
  }, [query.error, query.isError, queryClient, userId]);

  return {
    ...query,
    userId,
    update: useCallback((changes: UserPreferencesUpdate) => mutation.mutateAsync({ changes, userId: userId ?? "", revision: captureAuthRevision() }).then(({ response }) => response), [mutation.mutateAsync, userId]),
    reset: useCallback((scope: UserPreferencesResetScope) => mutation.mutateAsync({ reset: scope, userId: userId ?? "", revision: captureAuthRevision() }).then(({ response }) => response), [mutation.mutateAsync, userId]),
    isSaving: mutation.isPending,
  };
}
