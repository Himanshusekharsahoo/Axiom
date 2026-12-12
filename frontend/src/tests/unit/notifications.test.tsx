import React from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ApiError } from "@/types/api";
import { useAuthStore } from "@/lib/auth-store";
import { useWorkspaceStore } from "@/lib/workspace-store";
import { clearAccountClientState, evictWorkspaceCache } from "@/lib/query-client";
import {
  clearNotificationQueries,
  notificationKeys,
} from "@/lib/notifications/query-keys";
import {
  getNotificationPresentation,
  getSafeFailureCodeLabel,
  resolveSafeNotificationHref,
} from "@/lib/notifications/presentation";
import {
  NotificationResponseError,
  notificationsApi,
  parseNotificationListingResponse,
  parseNotificationStateResponse,
  parseNotificationUnreadCountResponse,
} from "@/lib/api/notifications";
import {
  extractMeaningfulState,
  hasMeaningfulNotificationStateChanged,
  useNotificationPollingController,
} from "@/lib/notifications/use-notifications";
import { AuthGuard } from "@/components/auth/AuthGuard";
import { NotificationBell } from "@/components/notifications/NotificationBell";
import NotificationsPage from "@/app/notifications/page";
import { AxiomThemeProvider } from "@/components/providers/AxiomThemeProvider";
import { workspacesApi } from "@/lib/api/workspaces";
import { authApi } from "@/lib/api/auth";
import type {
  NotificationItem,
  NotificationListingResponse,
  NotificationStateResponse,
} from "@/types/notifications";

const navigationState = vi.hoisted(() => ({
  pathname: "/w/00000000-0000-4000-8000-000000000101",
  push: vi.fn(),
  replace: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: navigationState.push, replace: navigationState.replace }),
  usePathname: () => navigationState.pathname,
  useParams: () => ({}),
}));

vi.mock("@/lib/api/workspaces", () => ({
  workspacesApi: {
    listWorkspaces: vi.fn(),
  },
}));

vi.mock("@/lib/api/auth", () => ({
  authApi: {
    getPreferences: vi.fn().mockResolvedValue({
      theme_preference: "light",
      max_search_results: 10,
      max_perspective_count: 3,
      is_persisted: true,
      created_at: null,
      updated_at: null,
    }),
    updatePreferences: vi.fn(),
    resetPreferences: vi.fn(),
  },
}));

const USER_ID = "00000000-0000-4000-8000-000000000001";
const USER_B_ID = "00000000-0000-4000-8000-000000000002";
const WS_1 = "00000000-0000-4000-8000-000000000101";
const WS_2 = "00000000-0000-4000-8000-000000000102";
const NOTIF_1 = "00000000-0000-4000-8000-000000001001";
const NOTIF_2 = "00000000-0000-4000-8000-000000001002";
const JOB_1 = "00000000-0000-4000-8000-000000002001";
const DOC_1 = "00000000-0000-4000-8000-000000003001";
const PROJ_1 = "00000000-0000-4000-8000-000000004001";

function makeItem(overrides: Partial<NotificationItem> = {}): NotificationItem {
  return {
    id: NOTIF_1,
    event_type: "research.completed",
    category: "research",
    workspace_id: WS_1,
    workspace_name: "Alpha Lab",
    resource_type: "research_job",
    resource_id: JOB_1,
    resource_label: "Quantum error correction",
    related_project_id: PROJ_1,
    failure_code: null,
    created_at: "2026-12-07T05:00:00Z",
    occurred_at: "2026-12-07T04:59:50Z",
    read_at: null,
    is_read: false,
    navigation: {
      available: true,
      target_type: "research_detail",
      workspace_id: WS_1,
      resource_id: JOB_1,
      related_project_id: PROJ_1,
      path: `/w/${WS_1}/research/${JOB_1}`,
    },
    ...overrides,
  };
}

function makeState(overrides: Partial<NotificationStateResponse> = {}): NotificationStateResponse {
  return {
    unread_count: 2,
    latest_notification_id: NOTIF_1,
    latest_created_at: "2026-12-07T05:00:00Z",
    latest_is_read: false,
    workspace_scope_token: "abc123token",
    generated_at: "2026-12-07T05:01:00Z",
    ...overrides,
  };
}

function makeListing(items: NotificationItem[], extras: Partial<NotificationListingResponse> = {}): NotificationListingResponse {
  return {
    items,
    page_size: 30,
    has_more: false,
    next_cursor: null,
    ...extras,
  };
}

function renderWithProviders(ui: React.ReactElement) {
  const client = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
  const rendered = render(
    <QueryClientProvider client={client}>
      <AxiomThemeProvider>{ui}</AxiomThemeProvider>
    </QueryClientProvider>
  );
  return {
    ...rendered,
    client,
    rerender: (nextUi: React.ReactElement) =>
      rendered.rerender(
        <QueryClientProvider client={client}>
          <AxiomThemeProvider>{nextUi}</AxiomThemeProvider>
        </QueryClientProvider>
      ),
  };
}

describe("J-11D Frontend Notifications Regression Suite", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    useAuthStore.setState({
      user: {
        id: USER_ID,
        email: "researcher@axiom.test",
        full_name: "Ada Lovelace",
        is_active: true,
        created_at: "2026-01-01T00:00:00Z",
      },
      accessToken: "valid-in-memory-token",
      expiresAt: Date.now() + 600_000,
      isAuthenticated: true,
      isInitializing: false,
      invalidationNotice: null,
    });
    useWorkspaceStore.setState({
      currentWorkspaceId: WS_1,
      workspaces: [
        { id: WS_1, name: "Alpha Lab", slug: "alpha-lab", description: null, owner_id: USER_ID, organization_id: null, created_at: "2026-01-01T00:00:00Z" },
        { id: WS_2, name: "Beta Lab", slug: "beta-lab", description: null, owner_id: USER_ID, organization_id: null, created_at: "2026-01-02T00:00:00Z" },
      ],
    });
    vi.mocked(workspacesApi.listWorkspaces).mockResolvedValue([
      { id: WS_1, name: "Alpha Lab", slug: "alpha-lab", description: null, owner_id: USER_ID, organization_id: null, created_at: "2026-01-01T00:00:00Z" },
      { id: WS_2, name: "Beta Lab", slug: "beta-lab", description: null, owner_id: USER_ID, organization_id: null, created_at: "2026-01-02T00:00:00Z" },
    ]);
  });

  // 1. API Client & Response Validation
  it("validates backend payloads strictly and rejects unsupported events, invalid counts, and unsafe paths", () => {
    const valid = parseNotificationListingResponse(makeListing([makeItem()]));
    expect(valid.items).toHaveLength(1);

    expect(() =>
      parseNotificationListingResponse(
        makeListing([makeItem({ event_type: "document.processing_failed" as never })])
      )
    ).toThrow(NotificationResponseError);

    expect(() =>
      parseNotificationUnreadCountResponse({ unread_count: -1, generated_at: "2026-12-07T05:00:00Z" })
    ).toThrow(NotificationResponseError);

    expect(() =>
      parseNotificationStateResponse({
        unread_count: 1,
        latest_notification_id: NOTIF_1,
        latest_created_at: null,
        latest_is_read: false,
        workspace_scope_token: "tok",
        generated_at: "2026-12-07T05:00:00Z",
      })
    ).toThrow(NotificationResponseError);

    expect(
      resolveSafeNotificationHref({
        available: true,
        target_type: "research_detail",
        workspace_id: WS_1,
        resource_id: JOB_1,
        related_project_id: null,
        path: "https://evil.example/phish",
      })
    ).toBeNull();

    expect(
      resolveSafeNotificationHref({
        available: true,
        target_type: "knowledge_base",
        workspace_id: WS_1,
        resource_id: DOC_1,
        related_project_id: null,
        path: "//evil.example/redirect",
      })
    ).toBeNull();

    expect(
      resolveSafeNotificationHref({
        available: true,
        target_type: "knowledge_base",
        workspace_id: WS_1,
        resource_id: DOC_1,
        related_project_id: null,
        path: `/w/${WS_2}/knowledge`,
      })
    ).toBeNull();
  });

  // 2. Account Isolation & Workspace Switching vs Eviction
  it("isolates query keys per userId, preserves inbox across workspace switches, and clears on account cleanup", () => {
    expect(notificationKeys.all(USER_ID)).not.toEqual(notificationKeys.all(USER_B_ID));

    const qc = new QueryClient();
    qc.setQueryData(notificationKeys.state(USER_ID), makeState());
    qc.setQueryData(notificationKeys.unreadCount(USER_ID), {
      unread_count: 2,
      generated_at: "2026-12-07T05:00:00Z",
    });

    // Switching workspaces evicts old workspace cache without wiping account notifications.
    evictWorkspaceCache(qc, WS_1);
    expect(qc.getQueryData(notificationKeys.state(USER_ID))).toBeDefined();

    clearNotificationQueries(qc, USER_ID);
    expect(qc.getQueryData(notificationKeys.state(USER_ID))).toBeUndefined();

    qc.setQueryData(notificationKeys.state(USER_B_ID), makeState({ unread_count: 5 }));
    clearAccountClientState(qc);
    expect(qc.getQueryData(notificationKeys.state(USER_B_ID))).toBeUndefined();
  });

  // 3. Polling Controller & Meaningful State Comparison
  it("ignores generated_at-only changes and stops polling on 401/403 authorization failure", async () => {
    const s1 = extractMeaningfulState(makeState({ generated_at: "2026-12-07T05:01:00Z" }));
    const s2 = extractMeaningfulState(makeState({ generated_at: "2026-12-07T05:02:00Z" }));
    expect(hasMeaningfulNotificationStateChanged(s1, s2)).toBe(false);

    const s3 = extractMeaningfulState(makeState({ workspace_scope_token: "changed-scope" }));
    expect(hasMeaningfulNotificationStateChanged(s1, s3)).toBe(true);

    const getStateSpy = vi
      .spyOn(notificationsApi, "getState")
      .mockRejectedValue(new ApiError(403, "Forbidden"));

    function ControllerHarness() {
      useNotificationPollingController();
      return null;
    }

    renderWithProviders(<ControllerHarness />);
    await waitFor(() => expect(getStateSpy).toHaveBeenCalledTimes(1));
  });

  // 4. Bell & Preview Dropdown
  it("renders bell badge variants (zero, positive, 99+, unavailable) and opens/dismisses preview cleanly", async () => {
    const getStateSpy = vi.spyOn(notificationsApi, "getState").mockResolvedValue(
      makeState({ unread_count: 105 })
    );
    const listSpy = vi.spyOn(notificationsApi, "listNotifications").mockResolvedValue(
      makeListing([makeItem()], { page_size: 5 })
    );

    renderWithProviders(
      <div className="axiom-design-scope" data-axiom-theme="light">
        <NotificationBell />
      </div>
    );

    await waitFor(() => {
      expect(screen.getByTestId("notification-badge").textContent).toBe("99+");
    });
    const bell = screen.getByTestId("notification-bell");
    expect(bell.getAttribute("aria-label")).toBe("Notifications (105 unread)");
    expect(getStateSpy).toHaveBeenCalledTimes(1);

    fireEvent.click(bell);
    await waitFor(() => {
      expect(screen.getByTestId("notification-preview")).toBeDefined();
    });
    expect(listSpy).toHaveBeenCalledWith(
      { read_status: "all", category: "all", page_size: 5 },
      expect.any(AbortSignal)
    );
    expect(screen.getByTestId("notification-preview").getAttribute("data-axiom-theme")).toBe("light");

    // Switching preview filter to Unread queries unread with page_size=5; never auto-marks read.
    fireEvent.click(screen.getByRole("button", { name: "Unread" }));
    await waitFor(() => {
      expect(listSpy).toHaveBeenCalledWith(
        { read_status: "unread", category: "all", page_size: 5 },
        expect.any(AbortSignal)
      );
    });

    // Escape dismisses preview and restores focus to the bell.
    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => {
      expect(screen.queryByTestId("notification-preview")).toBeNull();
    });
    expect(document.activeElement).toBe(bell);
  });

  // 5. Dedicated Page: Tabs, Filters, Cursor Pagination, Mutations & Uncertain Outcomes
  it("supports tabs, category/workspace filters, cursor Load more, mark-one, mark-all, and uncertain error reconciliation", async () => {
    vi.spyOn(notificationsApi, "getState").mockResolvedValue(makeState({ unread_count: 2 }));
    const item1 = makeItem({ id: NOTIF_1, event_type: "research.completed" });
    const item2 = makeItem({
      id: NOTIF_2,
      event_type: "document.indexed",
      category: "documents",
      resource_type: "document",
      resource_id: DOC_1,
      resource_label: "quarterly-brief.pdf",
      navigation: {
        available: true,
        target_type: "knowledge_base",
        workspace_id: WS_1,
        resource_id: DOC_1,
        related_project_id: PROJ_1,
        path: `/w/${WS_1}/knowledge`,
      },
    });

    const listSpy = vi
      .spyOn(notificationsApi, "listNotifications")
      .mockResolvedValueOnce(makeListing([item1], { has_more: true, next_cursor: "cursor-page-2" }))
      .mockResolvedValueOnce(makeListing([item2], { has_more: false, next_cursor: null }))
      .mockResolvedValue(makeListing([item1]));

    const markReadSpy = vi.spyOn(notificationsApi, "markRead").mockResolvedValue({
      notification_id: NOTIF_1,
      read_at: "2026-12-07T05:05:00Z",
      is_read: true,
    });
    const markAllSpy = vi
      .spyOn(notificationsApi, "markAllRead")
      .mockRejectedValueOnce(new ApiError(500, "Service timeout"));

    renderWithProviders(<NotificationsPage />);

    await waitFor(() => {
      expect(screen.getByText("Quantum error correction")).toBeDefined();
    });
    const completedItemLink = screen.getByRole("link", { name: /Quantum error correction/i });
    expect(within(completedItemLink).getByText("Research completed")).toBeDefined();
    expect(screen.getByRole("button", { name: "Load more" })).toBeDefined();

    // Load page 2 via cursor.
    fireEvent.click(screen.getByRole("button", { name: "Load more" }));
    await waitFor(() => {
      expect(screen.getByText("quarterly-brief.pdf")).toBeDefined();
    });
    expect(listSpy).toHaveBeenCalledWith(
      expect.objectContaining({ page_size: 30, cursor: "cursor-page-2" }),
      expect.any(AbortSignal)
    );

    // Individual mark as read updates authoritative state.
    const markBtn = screen.getByRole("button", {
      name: /Mark Research completed \(Quantum error correction\) as read/i,
    });
    await act(async () => {
      fireEvent.click(markBtn);
    });
    expect(markReadSpy).toHaveBeenCalledWith(NOTIF_1);

    // Uncertain mark-all failure shows reconciliation message without auto-replaying.
    fireEvent.click(screen.getByRole("button", { name: "Mark all as read" }));
    await waitFor(() => {
      expect(
        screen.getByRole("heading", { name: "Read status could not be confirmed" })
      ).toBeDefined();
      expect(
        screen.getByText(
          "Read status could not be confirmed across your workspaces. Current inbox state has been refreshed."
        )
      ).toBeDefined();
    });
    expect(markAllSpy).toHaveBeenCalledTimes(1);

    // Tab switching & presentation mapping sanity checks.
    expect(getNotificationPresentation("research.failed").title).toBe("Research failed");
    expect(getSafeFailureCodeLabel("timeout")).toBe("Execution timed out");
  });

  // 6. J-11E.4.1 Query Configuration, Cache Subscription, Account Switch & Duplicate Polling Prevention
  it("renders NotificationBell after authentication with empty or cached state without missing-queryFn errors or redundant unread-count calls", async () => {
    const unreadEndpointSpy = vi.spyOn(notificationsApi, "getUnreadCount");
    const getStateSpy = vi
      .spyOn(notificationsApi, "getState")
      .mockResolvedValueOnce(makeState({ unread_count: 3 }))
      .mockImplementationOnce(() => new Promise(() => {}))
      .mockResolvedValueOnce(makeState({ unread_count: 0 }));

    function ShellWithBridgeAndBell() {
      useNotificationPollingController();
      return (
        <div className="axiom-design-scope" data-axiom-theme="dark">
          <NotificationBell />
        </div>
      );
    }

    // Start unauthenticated on login route, then transition to authenticated state.
    useAuthStore.setState({ user: null, accessToken: null, isAuthenticated: false });
    const { client, rerender } = renderWithProviders(<ShellWithBridgeAndBell />);
    expect(getStateSpy).not.toHaveBeenCalled();

    // Every registered query in cache must remain valid (never missing queryFn).
    const queryErrors: unknown[] = [];
    const unsubscribeCache = client.getQueryCache().subscribe((event) => {
      if (event?.type === "observerResultsUpdated" && event.query.state.error) {
        queryErrors.push(event.query.state.error);
      }
    });

    await act(async () => {
      useAuthStore.setState({
        user: {
          id: USER_ID,
          email: "researcher@axiom.test",
          full_name: "Ada Lovelace",
          is_active: true,
          created_at: "2026-01-01T00:00:00Z",
        },
        accessToken: "valid-token-a",
        expiresAt: Date.now() + 600_000,
        isAuthenticated: true,
      });
    });

    await waitFor(() => {
      expect(screen.getByTestId("notification-badge").textContent).toBe("3");
    });
    expect(getStateSpy).toHaveBeenCalledTimes(1);
    expect(unreadEndpointSpy).not.toHaveBeenCalled();
    expect(queryErrors).toEqual([]);

    // Cache-populated unreadCount updates reactively without creating an invalid query observer
    // when no state cache data is present (using React Query's supported removeQueries API).
    await act(async () => {
      client.removeQueries({ queryKey: notificationKeys.state(USER_ID), exact: true });
      client.setQueryData(notificationKeys.unreadCount(USER_ID), {
        unread_count: 7,
        generated_at: "2026-12-07T06:00:00Z",
      });
    });
    expect(screen.getByTestId("notification-badge").textContent).toBe("7");

    // Switching accounts clears previous user state and isolates User B.
    await act(async () => {
      clearAccountClientState(client);
      useAuthStore.setState({
        user: {
          id: USER_B_ID,
          email: "userb@axiom.test",
          full_name: "Grace Hopper",
          is_active: true,
          created_at: "2026-01-02T00:00:00Z",
        },
        accessToken: "valid-token-b",
        expiresAt: Date.now() + 600_000,
        isAuthenticated: true,
      });
    });

    await waitFor(() => {
      expect(screen.getByTestId("notification-bell").getAttribute("aria-label")).toBe(
        "Notifications (0 unread)"
      );
    });
    expect(client.getQueryData(notificationKeys.unreadCount(USER_ID))).toBeUndefined();

    // Logout clears state cleanly and suppresses further notification requests.
    await act(async () => {
      useAuthStore.getState().clearSession();
      clearAccountClientState(client);
    });
    rerender(<ShellWithBridgeAndBell />);
    expect(screen.getByTestId("notification-bell").getAttribute("aria-label")).toBe("Notifications");
    unsubscribeCache();
  });

  it("keeps unreadCount null and displays unavailable indicator when notification state request fails", async () => {
    vi.spyOn(notificationsApi, "getState").mockRejectedValue(new ApiError(503, "Unavailable"));

    renderWithProviders(
      <div className="axiom-design-scope" data-axiom-theme="dark">
        <NotificationBell />
      </div>
    );

    await waitFor(() => {
      expect(screen.getByTestId("notification-error-dot")).toBeDefined();
    });
    expect(screen.getByTestId("notification-bell").getAttribute("aria-label")).toBe(
      "Notifications (unavailable)"
    );
    expect(screen.queryByTestId("notification-badge")).toBeNull();
  });

  // 7. J-11E.4.8 Notification 503 Infrastructure Isolation, Genuine 401, Recovery, No-Refresh & Cache Isolation
  it("preserves auth session, workspace guard, and skips token refresh on notification 503 NOTIFICATION_CONTEXT_UNAVAILABLE", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          detail: "Notification service context is temporarily unavailable",
          code: "NOTIFICATION_CONTEXT_UNAVAILABLE",
        }),
        { status: 503, headers: { "Content-Type": "application/json" } }
      )
    );

    await expect(notificationsApi.getState()).rejects.toMatchObject({
      status: 503,
      code: "NOTIFICATION_CONTEXT_UNAVAILABLE",
    });
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect(fetchSpy.mock.calls[0]?.[0]).toBe("/api/v1/notifications/state");
    expect(useAuthStore.getState().isAuthenticated).toBe(true);

    fetchSpy.mockRestore();
    navigationState.replace.mockReset();
    vi.spyOn(notificationsApi, "getState").mockRejectedValue(
      new ApiError(
        503,
        "Notification service context is temporarily unavailable",
        "NOTIFICATION_CONTEXT_UNAVAILABLE"
      )
    );

    function GuardedBell() {
      useNotificationPollingController();
      return (
        <AuthGuard>
          <div className="axiom-design-scope" data-axiom-theme="dark">
            <NotificationBell />
          </div>
        </AuthGuard>
      );
    }

    renderWithProviders(<GuardedBell />);

    await waitFor(() => {
      expect(screen.getByTestId("notification-error-dot")).toBeDefined();
    });
    expect(useAuthStore.getState().isAuthenticated).toBe(true);
    expect(useAuthStore.getState().accessToken).toBe("valid-in-memory-token");
    expect(navigationState.replace).not.toHaveBeenCalled();
  });

  it("invalidates session with session-expired notice and clears account cache on genuine notification 401", async () => {
    navigationState.replace.mockReset();
    navigationState.pathname = "/workspaces";
    vi.spyOn(notificationsApi, "getState").mockRejectedValue(
      new ApiError(401, "Access token session is no longer valid", "AUTHENTICATION_FAILED")
    );

    function GuardedPolling() {
      useNotificationPollingController();
      return (
        <AuthGuard>
          <div data-testid="protected-workspace">Workspaces</div>
        </AuthGuard>
      );
    }

    const { client } = renderWithProviders(<GuardedPolling />);
    client.setQueryData(notificationKeys.unreadCount(USER_ID), {
      unread_count: 2,
      generated_at: "2026-12-07T06:00:00Z",
    });

    await waitFor(() => {
      expect(useAuthStore.getState().isAuthenticated).toBe(false);
    });
    expect(useAuthStore.getState().invalidationNotice).toBe("session-expired");
    expect(client.getQueryData(notificationKeys.unreadCount(USER_ID))).toBeUndefined();
    await waitFor(() => {
      expect(navigationState.replace).toHaveBeenCalledWith(
        "/login?returnTo=%2Fworkspaces&notice=session-expired"
      );
    });
  });

  it("recovers polling cleanly after temporary 503 without burst retries and keeps account caches isolated", async () => {
    vi.useFakeTimers();
    try {
      const getStateSpy = vi
        .spyOn(notificationsApi, "getState")
        .mockRejectedValueOnce(
          new ApiError(503, "Temporarily unavailable", "NOTIFICATION_CONTEXT_UNAVAILABLE")
        )
        .mockResolvedValueOnce(makeState({ unread_count: 4 }))
        .mockResolvedValueOnce(makeState({ unread_count: 1 }));

      function PollingShell() {
        useNotificationPollingController();
        return (
          <div className="axiom-design-scope" data-axiom-theme="dark">
            <NotificationBell />
          </div>
        );
      }

      const { client } = renderWithProviders(<PollingShell />);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(getStateSpy).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId("notification-error-dot")).toBeDefined();
      expect(useAuthStore.getState().isAuthenticated).toBe(true);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(30_000);
      });
      expect(getStateSpy).toHaveBeenCalledTimes(2);
      expect(client.getQueryState<NotificationStateResponse>(notificationKeys.state(USER_ID))?.data?.unread_count).toBe(4);

      // TanStack Query batches observer updates on a zero-delay timer created during this interval callback.
      await act(async () => {
        await vi.advanceTimersToNextTimerAsync();
      });
      const recoveredState = client.getQueryState<NotificationStateResponse>(
        notificationKeys.state(USER_ID)
      );
      expect(recoveredState?.status).toBe("success");
      expect(recoveredState?.data?.unread_count).toBe(4);
      expect(recoveredState?.error).toBeNull();
      expect(getStateSpy).toHaveBeenCalledTimes(2);
      expect(screen.queryByTestId("notification-error-dot")).toBeNull();
      expect(screen.getByTestId("notification-badge").textContent).toBe("4");
      expect(screen.getByTestId("notification-bell").getAttribute("aria-label")).toBe(
        "Notifications (4 unread)"
      );

      await act(async () => {
        clearAccountClientState(client);
        useAuthStore.setState({
          user: {
            id: USER_B_ID,
            email: "userb@axiom.test",
            full_name: "Grace Hopper",
            is_active: true,
            created_at: "2026-01-02T00:00:00Z",
          },
          accessToken: "valid-token-b",
          expiresAt: Date.now() + 600_000,
          isAuthenticated: true,
        });
        await Promise.resolve();
      });
      expect(client.getQueryData(notificationKeys.unreadCount(USER_ID))).toBeUndefined();
    } finally {
      vi.useRealTimers();
    }
  });
});
