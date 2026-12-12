import React from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { AxiomThemeProvider, APPEARANCE_STORAGE_PREFIX, useAxiomTheme } from "@/components/providers/AxiomThemeProvider";
import { AppearanceSettings, ResearchPreferencesSettings } from "@/components/settings/PreferenceSections";
import { authApi, type UserPreferences } from "@/lib/api/auth";
import { useAuthStore } from "@/lib/auth-store";
import { isUserPreferences, useUserPreferences } from "@/lib/preferences/use-user-preferences";
import { ApiError } from "@/types/api";

const defaults: UserPreferences = { theme_preference: "system", max_search_results: 10, max_perspective_count: 3, is_persisted: false, created_at: null, updated_at: null };
const user = { id: "prefs-user", email: "prefs@example.test", full_name: "Prefs User", is_active: true, is_verified: true, created_at: "2026-01-01T00:00:00Z" };

function Tree({ children }: { children: React.ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, retryDelay: 0 } } });
  return <QueryClientProvider client={client}><AxiomThemeProvider>{children}</AxiomThemeProvider></QueryClientProvider>;
}

function ThemeProbe() {
  const theme = useAxiomTheme();
  return <div><span data-testid="selected-theme">{theme.preference}</span><span data-testid="legacy-theme">{theme.legacyPreference ?? "none"}</span></div>;
}

function AccountPreferenceProbe() {
  const preferences = useUserPreferences();
  return <span data-testid="account-preference">{preferences.userId}:{preferences.data?.max_search_results ?? "loading"}</span>;
}

describe("account preferences frontend integration", () => {
  beforeEach(() => {
    localStorage.clear();
    useAuthStore.getState().setSession("preference-test-token", 900, user);
    vi.restoreAllMocks();
  });

  it("validates the complete backend preference response instead of trusting malformed data", () => {
    expect(isUserPreferences(defaults)).toBe(true);
    expect(isUserPreferences({ ...defaults, max_search_results: 2 })).toBe(false);
    expect(isUserPreferences({ ...defaults, max_perspective_count: 2.5 })).toBe(false);
    expect(isUserPreferences({ ...defaults, is_persisted: "false" })).toBe(false);
  });

  it("uses persisted server appearance ahead of a stale local value", async () => {
    localStorage.setItem(`${APPEARANCE_STORAGE_PREFIX}${encodeURIComponent(user.id)}`, "dark");
    vi.spyOn(authApi, "getPreferences").mockResolvedValue({ ...defaults, theme_preference: "light", is_persisted: true, created_at: "2026-01-01T00:00:00Z", updated_at: "2026-02-01T00:00:00Z" });
    render(<Tree><ThemeProbe /><AppearanceSettings /></Tree>);
    await waitFor(() => expect(screen.getByTestId("selected-theme")).toHaveTextContent("light"));
    expect(screen.getByTestId("legacy-theme")).toHaveTextContent("none");
    await waitFor(() => expect(localStorage.getItem(`${APPEARANCE_STORAGE_PREFIX}${encodeURIComponent(user.id)}`)).toBe("light"));
  });

  it("does not let a delayed previous-account response become the active account preference", async () => {
    let resolveFirst!: (value: UserPreferences) => void;
    let calls = 0;
    vi.spyOn(authApi, "getPreferences").mockImplementation(() => {
      calls += 1;
      if (calls === 1) return new Promise<UserPreferences>((resolve) => { resolveFirst = resolve; });
      return Promise.resolve({ ...defaults, max_search_results: 22, is_persisted: true });
    });
    render(<Tree><AccountPreferenceProbe /></Tree>);
    await waitFor(() => expect(calls).toBe(1));
    useAuthStore.getState().setSession("other-account-token", 900, { ...user, id: "other-prefs-user", email: "other@example.test" });
    await waitFor(() => expect(screen.getByTestId("account-preference")).toHaveTextContent("other-prefs-user:22"));
    resolveFirst({ ...defaults, max_search_results: 29, is_persisted: true });
    await waitFor(() => expect(screen.getByTestId("account-preference")).toHaveTextContent("other-prefs-user:22"));
  });

  it("requires explicit confirmation before migrating a valid local appearance", async () => {
    localStorage.setItem(`${APPEARANCE_STORAGE_PREFIX}${encodeURIComponent(user.id)}`, "dark");
    vi.spyOn(authApi, "getPreferences").mockResolvedValue(defaults);
    vi.spyOn(authApi, "updatePreferences").mockResolvedValue({ ...defaults, theme_preference: "dark", is_persisted: true, created_at: "2026-01-01T00:00:00Z", updated_at: "2026-02-01T00:00:00Z" });
    render(<Tree><ThemeProbe /><AppearanceSettings /></Tree>);
    await waitFor(() => expect(screen.getByTestId("legacy-theme")).toHaveTextContent("dark"));
    expect(authApi.updatePreferences).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: /Use this device’s saved appearance/i }));
    await waitFor(() => expect(authApi.updatePreferences).toHaveBeenCalledWith({ theme_preference: "dark" }));
    await waitFor(() => expect(screen.getByTestId("selected-theme")).toHaveTextContent("dark"));
    await waitFor(() => expect(screen.queryByRole("button", { name: /Use this device’s saved appearance/i })).toBeNull());
    expect(authApi.updatePreferences).toHaveBeenCalledTimes(1);
  });

  it("does not offer local migration when authoritative preference retrieval fails", async () => {
    localStorage.setItem(`${APPEARANCE_STORAGE_PREFIX}${encodeURIComponent(user.id)}`, "dark");
    vi.spyOn(authApi, "getPreferences").mockRejectedValue(new ApiError(503, "unavailable"));
    const update = vi.spyOn(authApi, "updatePreferences");
    render(<Tree><AppearanceSettings /></Tree>);
    expect(await screen.findByText(/Saved appearance unavailable/)).toBeDefined();
    expect(screen.queryByRole("button", { name: /Use this device’s saved appearance/i })).toBeNull();
    expect(update).not.toHaveBeenCalled();
  });

  it("rejects invalid local theme values as migration candidates", async () => {
    localStorage.setItem(`${APPEARANCE_STORAGE_PREFIX}${encodeURIComponent(user.id)}`, "sepia");
    vi.spyOn(authApi, "getPreferences").mockResolvedValue(defaults);
    render(<Tree><ThemeProbe /><AppearanceSettings /></Tree>);
    await waitFor(() => expect(screen.getByRole("button", { name: /Dark/ })).not.toBeDisabled());
    expect(screen.getByTestId("legacy-theme")).toHaveTextContent("none");
    expect(screen.queryByRole("button", { name: /Use this device’s saved appearance/i })).toBeNull();
  });

  it("uses a cross-tab storage event to refresh the server value rather than trusting the cache signal", async () => {
    vi.spyOn(authApi, "getPreferences")
      .mockResolvedValueOnce({ ...defaults, theme_preference: "dark", is_persisted: true })
      .mockResolvedValueOnce({ ...defaults, theme_preference: "light", is_persisted: true });
    const update = vi.spyOn(authApi, "updatePreferences");
    render(<Tree><ThemeProbe /></Tree>);
    await waitFor(() => expect(screen.getByTestId("selected-theme")).toHaveTextContent("dark"));
    window.dispatchEvent(new StorageEvent("storage", {
      key: `${APPEARANCE_STORAGE_PREFIX}${encodeURIComponent(user.id)}`,
      newValue: "light",
      storageArea: localStorage,
    }));
    await waitFor(() => expect(screen.getByTestId("selected-theme")).toHaveTextContent("light"));
    expect(update).not.toHaveBeenCalled();
  });

  it("keeps a failed appearance mutation unconfirmed and reconciles from the server", async () => {
    vi.spyOn(authApi, "getPreferences").mockResolvedValue(defaults);
    vi.spyOn(authApi, "updatePreferences").mockRejectedValue(new ApiError(0, "network unavailable"));
    render(<Tree><AppearanceSettings /></Tree>);
    const darkButton = screen.getByRole("button", { name: /Dark/ });
    await waitFor(() => expect(darkButton).not.toBeDisabled());
    fireEvent.click(darkButton);
    expect(await screen.findByText(/Save outcome unclear/)).toBeDefined();
    expect(screen.getByText(/Appearance preference was not saved|save could not be confirmed/i)).toBeDefined();
  });

  it("rejects fractional and out-of-range research values without persisting them", async () => {
    vi.spyOn(authApi, "getPreferences").mockResolvedValue(defaults);
    const update = vi.spyOn(authApi, "updatePreferences");
    render(<Tree><ResearchPreferencesSettings /></Tree>);
    const search = await screen.findByLabelText("Maximum search results");
    fireEvent.change(search, { target: { value: "3.5" } });
    fireEvent.click(screen.getByRole("button", { name: "Save preferences" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("must be a whole number");
    expect(update).not.toHaveBeenCalled();
  });

  it("accepts research parameter boundary values", async () => {
    vi.spyOn(authApi, "getPreferences").mockResolvedValue(defaults);
    const update = vi.spyOn(authApi, "updatePreferences").mockResolvedValue({ ...defaults, max_search_results: 30, max_perspective_count: 1, is_persisted: true });
    render(<Tree><ResearchPreferencesSettings /></Tree>);
    fireEvent.change(await screen.findByLabelText("Maximum search results"), { target: { value: "30" } });
    fireEvent.change(screen.getByLabelText("Maximum perspectives"), { target: { value: "1" } });
    fireEvent.click(screen.getByRole("button", { name: "Save preferences" }));
    await waitFor(() => expect(update).toHaveBeenCalledWith({ max_search_results: 30, max_perspective_count: 1 }));
  });

  it("persists explicit theme choices and uses the scoped appearance reset", async () => {
    vi.spyOn(authApi, "getPreferences").mockResolvedValue({ ...defaults, max_search_results: 17, max_perspective_count: 6, is_persisted: true });
    const update = vi.spyOn(authApi, "updatePreferences").mockResolvedValue({ ...defaults, theme_preference: "dark", max_search_results: 17, max_perspective_count: 6, is_persisted: true });
    const reset = vi.spyOn(authApi, "resetPreferences").mockResolvedValue({ ...defaults, theme_preference: "system", max_search_results: 17, max_perspective_count: 6, is_persisted: true });
    render(<Tree><AppearanceSettings /></Tree>);
    const darkButton = screen.getByRole("button", { name: /Dark/ });
    await waitFor(() => expect(darkButton).not.toBeDisabled());
    fireEvent.click(darkButton);
    await waitFor(() => expect(update).toHaveBeenCalledWith({ theme_preference: "dark" }));
    fireEvent.click(screen.getByRole("button", { name: "Reset appearance to System" }));
    await waitFor(() => expect(reset).toHaveBeenCalledWith("appearance"));
    expect(update.mock.calls[0][0]).toEqual({ theme_preference: "dark" });
  });

  it("saves only changed research fields and resets only the research scope", async () => {
    vi.spyOn(authApi, "getPreferences").mockResolvedValue({ ...defaults, theme_preference: "dark", max_search_results: 14, max_perspective_count: 4, is_persisted: true });
    const update = vi.spyOn(authApi, "updatePreferences").mockResolvedValue({ ...defaults, theme_preference: "dark", max_search_results: 18, max_perspective_count: 4, is_persisted: true });
    const reset = vi.spyOn(authApi, "resetPreferences").mockResolvedValue({ ...defaults, theme_preference: "dark", is_persisted: true });
    render(<Tree><ResearchPreferencesSettings /></Tree>);
    const input = await screen.findByLabelText("Maximum search results");
    fireEvent.change(input, { target: { value: "18" } });
    fireEvent.click(screen.getByRole("button", { name: "Save preferences" }));
    await waitFor(() => expect(update).toHaveBeenCalledWith({ max_search_results: 18 }));
    expect(update.mock.calls[0][0]).not.toHaveProperty("theme_preference");
    fireEvent.click(screen.getByRole("button", { name: "Reset research defaults" }));
    await waitFor(() => expect(reset).toHaveBeenCalledWith("research"));
    expect(await screen.findByLabelText("Maximum search results")).toHaveValue(10);
  });
});
