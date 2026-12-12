"use client";

import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
  type InfiniteData,
  type Query,
  type QueryClient,
} from "@tanstack/react-query";
import { ApiError } from "@/types/api";
import { useAuthStore } from "@/lib/auth-store";
import {
  captureAuthRevision,
  invalidateAuthSession,
  isAuthRevisionCurrent,
} from "@/lib/auth-sync";
import { clearAccountClientState, workspaceKeys } from "@/lib/query-client";
import { NotificationResponseError, notificationsApi } from "@/lib/api/notifications";
import {
  clearNotificationQueries,
  notificationKeys,
  type NotificationListingQueryFilters,
} from "@/lib/notifications/query-keys";
import type {
  NotificationCategoryFilter,
  NotificationEventType,
  NotificationItem,
  NotificationListingResponse,
  NotificationMarkAllReadResponse,
  NotificationMarkReadResponse,
  NotificationReadStatusFilter,
  NotificationStateResponse,
  NotificationUnreadCountResponse,
} from "@/types/notifications";

export const NOTIFICATION_POLL_INTERVAL_MS = 30_000;
export const NOTIFICATION_PAGE_REFRESH_INTERVAL_MS = 60_000;
export const NOTIFICATION_PREVIEW_PAGE_SIZE = 5;
export const NOTIFICATION_PAGE_SIZE = 30;

interface MeaningfulNotificationState {
  unread_count: number;
  latest_notification_id: string | null;
  latest_created_at: string | null;
  latest_is_read: boolean | null;
  workspace_scope_token: string;
}

export function extractMeaningfulState(
  state: NotificationStateResponse
): MeaningfulNotificationState {
  return {
    unread_count: state.unread_count,
    latest_notification_id: state.latest_notification_id,
    latest_created_at: state.latest_created_at,
    latest_is_read: state.latest_is_read,
    workspace_scope_token: state.workspace_scope_token,
  };
}

export function hasMeaningfulNotificationStateChanged(
  previous: MeaningfulNotificationState | null,
  next: MeaningfulNotificationState
): boolean {
  if (!previous) return true;
  return (
    previous.unread_count !== next.unread_count ||
    previous.latest_notification_id !== next.latest_notification_id ||
    previous.latest_created_at !== next.latest_created_at ||
    previous.latest_is_read !== next.latest_is_read ||
    previous.workspace_scope_token !== next.workspace_scope_token
  );
}

export function isNotificationAuthError(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 401 || error.status === 403);
}

export function isNotificationContextUnavailableError(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    (error.code === "NOTIFICATION_CONTEXT_UNAVAILABLE" || error.status === 503)
  );
}

export function isUncertainMutationError(error: unknown): boolean {
  if (error instanceof NotificationResponseError) return true;
  if (!(error instanceof ApiError)) return true;
  return error.status === 0 || error.status >= 500;
}

export function useDocumentVisibility(): boolean {
  const [visible, setVisible] = useState<boolean>(() =>
    typeof document === "undefined" ? true : document.visibilityState === "visible"
  );

  useEffect(() => {
    if (typeof document === "undefined") return;
    const syncVisibility = () => setVisible(document.visibilityState === "visible");
    syncVisibility();
    document.addEventListener("visibilitychange", syncVisibility);
    return () => document.removeEventListener("visibilitychange", syncVisibility);
  }, []);

  return visible;
}

function isInfiniteQueryData(data: unknown): data is InfiniteData<NotificationListingResponse> {
  return Boolean(data && typeof data === "object" && "pages" in data && Array.isArray((data as InfiniteData<unknown>).pages));
}

function reconcileReadItemInListingData(
  queryClient: QueryClient,
  userId: string,
  result: NotificationMarkReadResponse
): void {
  const queries = queryClient.getQueryCache().findAll({
    queryKey: notificationKeys.listings(userId),
    exact: false,
  });

  const patchItem = (item: NotificationItem): NotificationItem =>
    item.id === result.notification_id
      ? { ...item, read_at: result.read_at, is_read: true }
      : item;

  for (const query of queries) {
    const data = query.state.data;
    if (!data) continue;
    if (isInfiniteQueryData(data)) {
      queryClient.setQueryData<InfiniteData<NotificationListingResponse>>(query.queryKey, {
        ...data,
        pages: data.pages.map((page) => ({
          ...page,
          items: page.items.map(patchItem),
        })),
      });
    } else if (typeof data === "object" && "items" in data) {
      const listing = data as NotificationListingResponse;
      queryClient.setQueryData<NotificationListingResponse>(query.queryKey, {
        ...listing,
        items: listing.items.map(patchItem),
      });
    }
  }
}

function invalidateSafeListingsOnChange(queryClient: QueryClient, userId: string): void {
  void queryClient.invalidateQueries({
    queryKey: notificationKeys.listings(userId),
    predicate: (query: Query) => {
      const data = query.state.data;
      if (isInfiniteQueryData(data) && data.pages.length > 1) {
        // Multi-page cursor chains are not silently merged; the dedicated page exposes a refresh notice.
        return false;
      }
      return true;
    },
  });
}

function handleAccountAuthFailure(
  queryClient: QueryClient,
  error: unknown,
  targetUserId: string | null
): void {
  if (!isNotificationAuthError(error) || !targetUserId) return;
  clearNotificationQueries(queryClient, targetUserId);
  if (error instanceof ApiError && error.status === 401 && useAuthStore.getState().user?.id === targetUserId) {
    invalidateAuthSession(targetUserId);
    clearAccountClientState(queryClient);
  }
}

/**
 * Single account-level notification polling controller mounted once in AppProviders.
 */
export function useNotificationPollingController() {
  const queryClient = useQueryClient();
  const visible = useDocumentVisibility();
  const userId = useAuthStore((state) => state.user?.id ?? null);
  const isAuthenticated = useAuthStore((state) => state.isAuthenticated);
  const accessToken = useAuthStore((state) => state.accessToken);
  const [blockedContext, setBlockedContext] = useState<{
    userId: string;
    accessToken: string | null;
  } | null>(null);
  const lastMeaningfulRef = useRef<{
    userId: string;
    snapshot: MeaningfulNotificationState;
  } | null>(null);

  const isBlockedForCurrentAuth = Boolean(
    userId &&
      blockedContext &&
      blockedContext.userId === userId &&
      blockedContext.accessToken === accessToken
  );

  const canPoll = Boolean(
    userId && isAuthenticated && accessToken && !isBlockedForCurrentAuth
  );

  useEffect(() => {
    if (!userId || !isAuthenticated) {
      lastMeaningfulRef.current = null;
      return;
    }
    if (lastMeaningfulRef.current && lastMeaningfulRef.current.userId !== userId) {
      lastMeaningfulRef.current = null;
    }
  }, [userId, isAuthenticated]);

  const stateQuery = useQuery<NotificationStateResponse>({
    queryKey: userId
      ? notificationKeys.state(userId)
      : ["account", "anonymous", "notifications", "state"],
    enabled: canPoll,
    staleTime: 0,
    refetchInterval: canPoll && visible ? NOTIFICATION_POLL_INTERVAL_MS : false,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: canPoll && visible,
    retry: (failureCount, error) => {
      if (
        isNotificationAuthError(error) ||
        isNotificationContextUnavailableError(error) ||
        error instanceof NotificationResponseError
      ) {
        return false;
      }
      return failureCount < 2;
    },
    queryFn: async ({ signal }) => {
      const targetUserId = userId;
      const revision = captureAuthRevision();
      const response = await notificationsApi.getState(signal);
      if (
        !targetUserId ||
        useAuthStore.getState().user?.id !== targetUserId ||
        !isAuthRevisionCurrent(revision)
      ) {
        throw new Error("Notification state request became stale across account switch");
      }
      return response;
    },
  });

  useEffect(() => {
    if (!stateQuery.isError || !userId || !isNotificationAuthError(stateQuery.error)) {
      return;
    }
    setBlockedContext({ userId, accessToken });
    handleAccountAuthFailure(queryClient, stateQuery.error, userId);
  }, [stateQuery.isError, stateQuery.error, userId, accessToken, queryClient]);

  useEffect(() => {
    if (!userId || !stateQuery.data || !canPoll) return;
    const nextSnapshot = extractMeaningfulState(stateQuery.data);
    const previous =
      lastMeaningfulRef.current?.userId === userId ? lastMeaningfulRef.current.snapshot : null;

    if (!hasMeaningfulNotificationStateChanged(previous, nextSnapshot)) {
      return;
    }

    lastMeaningfulRef.current = { userId, snapshot: nextSnapshot };
    queryClient.setQueryData<NotificationUnreadCountResponse>(
      notificationKeys.unreadCount(userId),
      {
        unread_count: stateQuery.data.unread_count,
        generated_at: stateQuery.data.generated_at,
      }
    );

    if (previous && previous.workspace_scope_token !== nextSnapshot.workspace_scope_token) {
      queryClient.removeQueries({ queryKey: notificationKeys.listings(userId), exact: false });
      void queryClient.invalidateQueries({ queryKey: workspaceKeys.list() });
      void queryClient.invalidateQueries({ queryKey: notificationKeys.listings(userId) });
      return;
    }

    if (previous) {
      invalidateSafeListingsOnChange(queryClient, userId);
    }
  }, [userId, stateQuery.data, canPoll, queryClient]);

  return stateQuery;
}

/**
 * Reads shared notification state without starting an extra polling loop.
 */
export function useNotificationState() {
  const queryClient = useQueryClient();
  const userId = useAuthStore((state) => state.user?.id ?? null);
  const isAuthenticated = useAuthStore((state) => state.isAuthenticated);
  const accessToken = useAuthStore((state) => state.accessToken);
  const enabled = Boolean(userId && isAuthenticated && accessToken);

  const stateQuery = useQuery<NotificationStateResponse>({
    queryKey: userId
      ? notificationKeys.state(userId)
      : ["account", "anonymous", "notifications", "state"],
    enabled,
    staleTime: NOTIFICATION_POLL_INTERVAL_MS,
    refetchInterval: false,
    refetchIntervalInBackground: false,
    retry: (failureCount, error) => {
      if (
        isNotificationAuthError(error) ||
        isNotificationContextUnavailableError(error) ||
        error instanceof NotificationResponseError
      ) {
        return false;
      }
      return failureCount < 1;
    },
    queryFn: async ({ signal }) => {
      const targetUserId = userId;
      const revision = captureAuthRevision();
      const response = await notificationsApi.getState(signal);
      if (
        !targetUserId ||
        useAuthStore.getState().user?.id !== targetUserId ||
        !isAuthRevisionCurrent(revision)
      ) {
        throw new Error("Notification state request became stale across account switch");
      }
      queryClient.setQueryData<NotificationUnreadCountResponse>(
        notificationKeys.unreadCount(targetUserId),
        { unread_count: response.unread_count, generated_at: response.generated_at }
      );
      return response;
    },
  });

  useEffect(() => {
    if (stateQuery.isError && isNotificationAuthError(stateQuery.error)) {
      handleAccountAuthFailure(queryClient, stateQuery.error, userId);
    }
  }, [stateQuery.isError, stateQuery.error, queryClient, userId]);

  const subscribeUnreadCache = useCallback(
    (onStoreChange: () => void) =>
      queryClient.getQueryCache().subscribe((event) => {
        if (!userId) return;
        const key = event?.query?.queryKey;
        if (
          Array.isArray(key) &&
          key.length === 4 &&
          key[0] === "account" &&
          key[1] === userId &&
          key[2] === "notifications" &&
          key[3] === "unread-count"
        ) {
          onStoreChange();
        }
      }),
    [queryClient, userId]
  );

  const getUnreadCacheSnapshot = useCallback((): number | null => {
    if (!userId || !isAuthenticated || !accessToken) return null;
    return (
      queryClient.getQueryData<NotificationUnreadCountResponse>(
        notificationKeys.unreadCount(userId)
      )?.unread_count ?? null
    );
  }, [queryClient, userId, isAuthenticated, accessToken]);

  const cachedUnreadCount = useSyncExternalStore(
    subscribeUnreadCache,
    getUnreadCacheSnapshot,
    () => null
  );

  const unreadCount =
    stateQuery.data?.unread_count ?? cachedUnreadCount ?? null;

  return {
    state: stateQuery.data ?? null,
    unreadCount,
    isLoading: enabled && stateQuery.isLoading && unreadCount === null,
    isError: stateQuery.isError,
    isAuthError: stateQuery.isError && isNotificationAuthError(stateQuery.error),
    isUnavailable: stateQuery.isError && isNotificationContextUnavailableError(stateQuery.error),
    error: stateQuery.error,
    isFetching: stateQuery.isFetching,
    refetch: stateQuery.refetch,
  };
}

export function useNotificationPreviewListing(
  open: boolean,
  readStatus: NotificationReadStatusFilter
) {
  const queryClient = useQueryClient();
  const userId = useAuthStore((state) => state.user?.id ?? null);
  const isAuthenticated = useAuthStore((state) => state.isAuthenticated);
  const accessToken = useAuthStore((state) => state.accessToken);
  const filters: NotificationListingQueryFilters = useMemo(
    () => ({
      read_status: readStatus,
      category: "all",
      page_size: NOTIFICATION_PREVIEW_PAGE_SIZE,
    }),
    [readStatus]
  );

  const enabled = Boolean(open && userId && isAuthenticated && accessToken);
  const query = useQuery<NotificationListingResponse>({
    queryKey: userId
      ? notificationKeys.listing(userId, filters)
      : ["account", "anonymous", "notifications", "preview", filters],
    enabled,
    staleTime: 0,
    refetchInterval: false,
    retry: (failureCount, error) => {
      if (
        isNotificationAuthError(error) ||
        isNotificationContextUnavailableError(error) ||
        error instanceof NotificationResponseError
      ) {
        return false;
      }
      return failureCount < 1;
    },
    queryFn: async ({ signal }) => {
      const targetUserId = userId;
      const revision = captureAuthRevision();
      const response = await notificationsApi.listNotifications(filters, signal);
      if (
        !targetUserId ||
        useAuthStore.getState().user?.id !== targetUserId ||
        !isAuthRevisionCurrent(revision)
      ) {
        throw new Error("Notification preview request became stale across account switch");
      }
      return response;
    },
  });

  useEffect(() => {
    if (query.isError && isNotificationAuthError(query.error)) {
      handleAccountAuthFailure(queryClient, query.error, userId);
    }
  }, [query.isError, query.error, queryClient, userId]);

  const refetch = query.refetch;
  useEffect(() => {
    if (open && enabled) {
      void refetch();
    }
  }, [open, enabled, refetch]);

  return query;
}

export interface DedicatedNotificationFilters {
  read_status: NotificationReadStatusFilter;
  category: NotificationCategoryFilter;
  event_type?: NotificationEventType;
  workspace_id?: string;
}

export function useDedicatedNotifications(filters: DedicatedNotificationFilters) {
  const queryClient = useQueryClient();
  const visible = useDocumentVisibility();
  const userId = useAuthStore((state) => state.user?.id ?? null);
  const isAuthenticated = useAuthStore((state) => state.isAuthenticated);
  const accessToken = useAuthStore((state) => state.accessToken);
  const [headUpdateNotice, setHeadUpdateNotice] = useState(false);

  const queryFilters: NotificationListingQueryFilters = useMemo(
    () => ({
      read_status: filters.read_status,
      category: filters.category,
      ...(filters.event_type ? { event_type: filters.event_type } : {}),
      ...(filters.workspace_id ? { workspace_id: filters.workspace_id } : {}),
      page_size: NOTIFICATION_PAGE_SIZE,
    }),
    [filters.read_status, filters.category, filters.event_type, filters.workspace_id]
  );

  const listingKey = useMemo(
    () =>
      userId
        ? notificationKeys.listing(userId, queryFilters)
        : (["account", "anonymous", "notifications", "listing", queryFilters] as const),
    [userId, queryFilters]
  );

  const enabled = Boolean(userId && isAuthenticated && accessToken);

  const infiniteQuery = useInfiniteQuery<
    NotificationListingResponse,
    Error,
    InfiniteData<NotificationListingResponse, string | undefined>,
    readonly unknown[],
    string | undefined
  >({
    queryKey: listingKey,
    enabled,
    initialPageParam: undefined,
    staleTime: 0,
    getNextPageParam: (lastPage) =>
      lastPage.has_more && lastPage.next_cursor ? lastPage.next_cursor : undefined,
    retry: (failureCount, error) => {
      if (
        isNotificationAuthError(error) ||
        isNotificationContextUnavailableError(error) ||
        error instanceof NotificationResponseError
      ) {
        return false;
      }
      return failureCount < 1;
    },
    queryFn: async ({ pageParam, signal }) => {
      const targetUserId = userId;
      const revision = captureAuthRevision();
      const response = await notificationsApi.listNotifications(
        {
          ...queryFilters,
          ...(pageParam ? { cursor: pageParam } : {}),
        },
        signal
      );
      if (
        !targetUserId ||
        useAuthStore.getState().user?.id !== targetUserId ||
        !isAuthRevisionCurrent(revision)
      ) {
        throw new Error("Notification listing request became stale across account switch");
      }
      return response;
    },
  });

  useEffect(() => {
    setHeadUpdateNotice(false);
  }, [listingKey]);

  useEffect(() => {
    if (infiniteQuery.isError && isNotificationAuthError(infiniteQuery.error)) {
      handleAccountAuthFailure(queryClient, infiniteQuery.error, userId);
    }
  }, [infiniteQuery.isError, infiniteQuery.error, queryClient, userId]);

  const items = useMemo(() => {
    const pages = infiniteQuery.data?.pages ?? [];
    const seen = new Set<string>();
    const deduped: NotificationItem[] = [];
    for (const page of pages) {
      for (const item of page.items) {
        if (seen.has(item.id)) continue;
        seen.add(item.id);
        deduped.push(item);
      }
    }
    return deduped;
  }, [infiniteQuery.data]);

  const pageCount = infiniteQuery.data?.pages.length ?? 0;
  const loadedHeadItem = items[0] ?? null;

  const { state: polledState } = useNotificationState();
  useEffect(() => {
    if (pageCount <= 1 || !polledState || !loadedHeadItem) return;
    if (
      polledState.latest_notification_id &&
      polledState.latest_notification_id !== loadedHeadItem.id &&
      filters.read_status === "all" &&
      filters.category === "all" &&
      !filters.event_type &&
      !filters.workspace_id
    ) {
      setHeadUpdateNotice(true);
    }
  }, [
    pageCount,
    polledState,
    loadedHeadItem,
    filters.read_status,
    filters.category,
    filters.event_type,
    filters.workspace_id,
  ]);

  const refresh = useCallback(async () => {
    if (!userId || !enabled) return;
    setHeadUpdateNotice(false);
    const targetUserId = userId;
    const revision = captureAuthRevision();
    await queryClient.cancelQueries({ queryKey: listingKey, exact: true });
    const firstPage = await notificationsApi.listNotifications(queryFilters);
    if (
      useAuthStore.getState().user?.id !== targetUserId ||
      !isAuthRevisionCurrent(revision)
    ) {
      return;
    }
    queryClient.setQueryData<InfiniteData<NotificationListingResponse, string | undefined>>(
      listingKey,
      {
        pages: [firstPage],
        pageParams: [undefined],
      }
    );
    void queryClient.invalidateQueries({ queryKey: notificationKeys.state(targetUserId) });
  }, [userId, enabled, queryClient, listingKey, queryFilters]);

  useEffect(() => {
    if (!enabled || !visible) return;
    const timer = window.setInterval(async () => {
      if (!userId || useAuthStore.getState().user?.id !== userId) return;
      if (pageCount <= 1) {
        try {
          await refresh();
        } catch (error) {
          if (isNotificationAuthError(error)) {
            handleAccountAuthFailure(queryClient, error, userId);
          }
        }
        return;
      }

      try {
        const head = await notificationsApi.listNotifications({ ...queryFilters, page_size: 1 });
        if (useAuthStore.getState().user?.id !== userId) return;
        const headItem = head.items[0] ?? null;
        if (
          (headItem && (!loadedHeadItem || headItem.id !== loadedHeadItem.id || headItem.is_read !== loadedHeadItem.is_read)) ||
          (!headItem && loadedHeadItem !== null)
        ) {
          setHeadUpdateNotice(true);
        }
      } catch (error) {
        if (isNotificationAuthError(error)) {
          handleAccountAuthFailure(queryClient, error, userId);
        }
      }
    }, NOTIFICATION_PAGE_REFRESH_INTERVAL_MS);

    return () => window.clearInterval(timer);
  }, [enabled, visible, userId, pageCount, refresh, queryFilters, loadedHeadItem, queryClient]);

  return {
    items,
    isLoading: infiniteQuery.isLoading,
    isFetching: infiniteQuery.isFetching,
    isFetchingNextPage: infiniteQuery.isFetchingNextPage,
    isError: infiniteQuery.isError,
    isAuthError: infiniteQuery.isError && isNotificationAuthError(infiniteQuery.error),
    isUnavailable: infiniteQuery.isError && isNotificationContextUnavailableError(infiniteQuery.error),
    hasNextPage: Boolean(infiniteQuery.hasNextPage),
    isFetchNextPageError: infiniteQuery.isFetchNextPageError,
    headUpdateNotice,
    fetchNextPage: infiniteQuery.fetchNextPage,
    refresh,
    refetch: infiniteQuery.refetch,
  };
}

export function useNotificationMutations() {
  const queryClient = useQueryClient();
  const inFlightIdsRef = useRef<Set<string>>(new Set());
  const [inFlightIds, setInFlightIds] = useState<string[]>([]);
  const [mutationFeedback, setMutationFeedback] = useState<{
    kind: "error" | "uncertain" | "info";
    message: string;
  } | null>(null);

  const addInFlight = (id: string) => {
    inFlightIdsRef.current.add(id);
    setInFlightIds(Array.from(inFlightIdsRef.current));
  };

  const removeInFlight = (id: string) => {
    inFlightIdsRef.current.delete(id);
    setInFlightIds(Array.from(inFlightIdsRef.current));
  };

  const markReadMutation = useMutation({
    mutationFn: async (input: { notificationId: string; userId: string; revision: number }) => {
      if (
        useAuthStore.getState().user?.id !== input.userId ||
        !isAuthRevisionCurrent(input.revision)
      ) {
        throw new Error("Notification read mutation aborted after account switch");
      }
      const response = await notificationsApi.markRead(input.notificationId);
      if (
        useAuthStore.getState().user?.id !== input.userId ||
        !isAuthRevisionCurrent(input.revision)
      ) {
        throw new Error("Notification read response discarded after account switch");
      }
      return { response, userId: input.userId };
    },
    onSuccess: async ({ response, userId }) => {
      if (useAuthStore.getState().user?.id !== userId) return;
      setMutationFeedback(null);
      reconcileReadItemInListingData(queryClient, userId, response);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: notificationKeys.state(userId) }),
        queryClient.invalidateQueries({ queryKey: notificationKeys.listings(userId) }),
      ]);
    },
    onError: async (error, input) => {
      if (useAuthStore.getState().user?.id !== input.userId) return;
      if (isNotificationAuthError(error)) {
        handleAccountAuthFailure(queryClient, error, input.userId);
        return;
      }
      if (error instanceof ApiError && error.status === 404) {
        setMutationFeedback({
          kind: "info",
          message: "This notification is no longer available. Your inbox has been refreshed.",
        });
        await Promise.all([
          queryClient.invalidateQueries({ queryKey: notificationKeys.state(input.userId) }),
          queryClient.invalidateQueries({ queryKey: notificationKeys.listings(input.userId) }),
        ]);
        return;
      }
      if (isUncertainMutationError(error)) {
        setMutationFeedback({
          kind: "uncertain",
          message:
            "Read status could not be confirmed. Refreshing inbox state before another retry.",
        });
        await Promise.all([
          queryClient.invalidateQueries({ queryKey: notificationKeys.state(input.userId) }),
          queryClient.invalidateQueries({ queryKey: notificationKeys.listings(input.userId) }),
        ]);
        return;
      }
      setMutationFeedback({
        kind: "error",
        message: "Notification read state could not be updated.",
      });
    },
  });

  const markRead = useCallback(
    async (notificationId: string): Promise<NotificationMarkReadResponse | null> => {
      const targetUserId = useAuthStore.getState().user?.id ?? null;
      if (!targetUserId || inFlightIdsRef.current.has(notificationId)) {
        return null;
      }
      const revision = captureAuthRevision();
      addInFlight(notificationId);
      try {
        const result = await markReadMutation.mutateAsync({
          notificationId,
          userId: targetUserId,
          revision,
        });
        return result.response;
      } catch {
        return null;
      } finally {
        removeInFlight(notificationId);
      }
    },
    [markReadMutation]
  );

  const markAllMutation = useMutation({
    mutationFn: async (input: { userId: string; revision: number }) => {
      if (
        useAuthStore.getState().user?.id !== input.userId ||
        !isAuthRevisionCurrent(input.revision)
      ) {
        throw new Error("Mark-all mutation aborted after account switch");
      }
      const response = await notificationsApi.markAllRead();
      if (
        useAuthStore.getState().user?.id !== input.userId ||
        !isAuthRevisionCurrent(input.revision)
      ) {
        throw new Error("Mark-all response discarded after account switch");
      }
      return { response, userId: input.userId };
    },
    onSuccess: async ({ response, userId }) => {
      if (useAuthStore.getState().user?.id !== userId) return;
      setMutationFeedback(null);
      queryClient.setQueryData<NotificationUnreadCountResponse>(
        notificationKeys.unreadCount(userId),
        {
          unread_count: response.unread_count,
          generated_at: response.generated_at,
        }
      );
      queryClient.setQueryData<NotificationStateResponse | undefined>(
        notificationKeys.state(userId),
        (current) =>
          current
            ? {
                ...current,
                unread_count: response.unread_count,
                latest_is_read:
                  response.unread_count === 0 && current.latest_notification_id !== null
                    ? true
                    : current.latest_is_read,
                generated_at: response.generated_at,
              }
            : current
      );
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: notificationKeys.state(userId) }),
        queryClient.invalidateQueries({ queryKey: notificationKeys.listings(userId) }),
      ]);
    },
    onError: async (error, input) => {
      if (useAuthStore.getState().user?.id !== input.userId) return;
      if (isNotificationAuthError(error)) {
        handleAccountAuthFailure(queryClient, error, input.userId);
        return;
      }
      if (isUncertainMutationError(error)) {
        setMutationFeedback({
          kind: "uncertain",
          message:
            "Read status could not be confirmed across your workspaces. Current inbox state has been refreshed.",
        });
        await Promise.all([
          queryClient.invalidateQueries({ queryKey: notificationKeys.state(input.userId) }),
          queryClient.invalidateQueries({ queryKey: notificationKeys.listings(input.userId) }),
        ]);
        return;
      }
      setMutationFeedback({
        kind: "error",
        message: "Notifications could not be marked as read.",
      });
    },
  });

  const markAllRead = useCallback(async (): Promise<NotificationMarkAllReadResponse | null> => {
    const targetUserId = useAuthStore.getState().user?.id ?? null;
    if (!targetUserId || markAllMutation.isPending) {
      return null;
    }
    const revision = captureAuthRevision();
    try {
      const result = await markAllMutation.mutateAsync({ userId: targetUserId, revision });
      return result.response;
    } catch {
      return null;
    }
  }, [markAllMutation]);

  const clearFeedback = useCallback(() => setMutationFeedback(null), []);
  const isMarkingOne = useCallback((id: string) => inFlightIds.includes(id), [inFlightIds]);

  return {
    markRead,
    markAllRead,
    inFlightIds,
    isMarkingOne,
    isMarkingAll: markAllMutation.isPending,
    mutationFeedback,
    clearFeedback,
  };
}
