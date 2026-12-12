import React from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import SettingsPage from "@/app/w/[workspaceId]/settings/page";
import { authApi, AuthApiError } from "@/lib/api/auth";
import { useAuthStore } from "@/lib/auth-store";
import { ApiError } from "@/types/api";

const { nav } = vi.hoisted(() => ({ nav: { search: "", push: vi.fn(), replace: vi.fn() } }));

vi.mock("next/navigation", () => ({
  useParams: () => ({ workspaceId: "workspace-a" }),
  usePathname: () => "/w/workspace-a/settings",
  useSearchParams: () => new URLSearchParams(nav.search),
  useRouter: () => ({ push: nav.push, replace: nav.replace }),
}));

vi.mock("@/lib/api/auth", () => ({
  authApi: {
    getCurrentUser: vi.fn(),
    updateCurrentUser: vi.fn(),
    getAccountSecurity: vi.fn(),
    listSessions: vi.fn(),
    changePassword: vi.fn(),
    revokeSession: vi.fn(),
    logoutAll: vi.fn(),
    logout: vi.fn(),
  },
  AuthApiError: class AuthApiError extends Error {
    code?: string; status?: number;
    constructor(message: string, options?: { code?: string; status?: number }) { super(message); this.code = options?.code; this.status = options?.status; }
  },
}));

const user = {
  id: "account-a", email: "reader@example.test", full_name: "Research Reader",
  is_active: true, is_verified: false, created_at: "2026-02-01T00:00:00Z",
};

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><SettingsPage /></QueryClientProvider>);
}

describe("Settings Profile and Security", () => {
  beforeEach(() => {
    nav.search = "";
    nav.push.mockReset();
    nav.replace.mockReset();
    useAuthStore.getState().setSession("access-a", 900, user);
    vi.mocked(authApi.getCurrentUser).mockReset();
    vi.mocked(authApi.updateCurrentUser).mockReset();
    vi.mocked(authApi.getAccountSecurity).mockReset();
    vi.mocked(authApi.listSessions).mockReset();
    vi.mocked(authApi.changePassword).mockReset();
    vi.mocked(authApi.revokeSession).mockReset();
    vi.mocked(authApi.logoutAll).mockReset();
    vi.mocked(authApi.logout).mockReset();
    vi.mocked(authApi.getCurrentUser).mockResolvedValue(user);
    vi.mocked(authApi.getAccountSecurity).mockResolvedValue({
      has_password: true, google_linked: false, auth_methods: ["password"], google: null,
    });
    vi.mocked(authApi.listSessions).mockResolvedValue({
      items: [{ session_id: "family-a", is_current: true, created_at: "2026-01-01T00:00:00Z", last_refreshed_at: "2026-02-01T00:00:00Z", expires_at: "2026-02-02T00:00:00Z", client_label: null }],
      total: 1, limit: 50, offset: 0, has_more: false, truncated: false, next_offset: null,
    });
  });

  it("opens Profile by default with authoritative account information and truthful verification", async () => {
    renderPage();
    expect(await screen.findByRole("heading", { name: "Profile" })).toBeDefined();
    expect(screen.getAllByText("reader@example.test").length).toBeGreaterThan(0);
    expect(screen.getByText("Not verified")).toBeDefined();
    expect(screen.getByRole("button", { name: "Edit name" })).toBeDefined();
    expect(screen.getByRole("tab", { name: /Appearance/ }).hasAttribute("disabled")).toBe(false);
    expect(screen.getByRole("tab", { name: /Workspace/ })).not.toBeDisabled();
    expect(screen.getByRole("tab", { name: /Data & privacy/ })).not.toBeDisabled();
  });

  it("enables all six Settings sections without changing Profile as the default", () => {
    renderPage();
    expect(screen.getByRole("tab", { name: "Profile" })).toHaveAttribute("aria-selected", "true");
    for (const label of ["Profile", "Security", "Appearance", "Workspace", "Research preferences", "Data & privacy"]) {
      expect(screen.getByRole("tab", { name: new RegExp(label) })).not.toBeDisabled();
    }
  });

  it("handles a nullable name and verified email without fabricating identity details", async () => {
    vi.mocked(authApi.getCurrentUser).mockResolvedValue({ ...user, full_name: null, is_verified: true });
    renderPage();
    expect(await screen.findByText("Name not set")).toBeDefined();
    expect(screen.getByText("Verified")).toBeDefined();
    expect(screen.queryByText(user.id)).toBeNull();
  });

  it("saves the raw display-name input and synchronizes the authoritative returned user", async () => {
    vi.mocked(authApi.updateCurrentUser).mockResolvedValue({ ...user, full_name: "New Name" });
    renderPage();
    expect((await screen.findAllByText("reader@example.test")).length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: "Edit name" }));
    fireEvent.change(screen.getByLabelText("Display name"), { target: { value: " New  Name " } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(authApi.updateCurrentUser).toHaveBeenCalledWith({ full_name: " New  Name " }));
    await waitFor(() => expect(useAuthStore.getState().user?.full_name).toBe("New Name"));
  });

  it("does not apply a delayed profile response after the account switches", async () => {
    let resolveUpdate!: (value: typeof user) => void;
    vi.mocked(authApi.getCurrentUser).mockImplementation(async () => useAuthStore.getState().user!);
    vi.mocked(authApi.updateCurrentUser).mockImplementation(() => new Promise((resolve) => { resolveUpdate = resolve; }));
    renderPage();
    expect((await screen.findAllByText("reader@example.test")).length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: "Edit name" }));
    fireEvent.change(screen.getByLabelText("Display name"), { target: { value: "Updated Reader" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(resolveUpdate).toBeTypeOf("function"));
    const otherUser = { ...user, id: "account-b", email: "other@example.test", full_name: "Other Account" };
    useAuthStore.getState().setSession("access-b", 900, otherUser);
    resolveUpdate({ ...user, full_name: "Updated Reader" });
    await waitFor(() => expect(useAuthStore.getState().user?.full_name).toBe("Other Account"));
  });

  it("keeps profile failures safe and prevents duplicate name updates while saving", async () => {
    let rejectUpdate!: (error: Error) => void;
    vi.mocked(authApi.updateCurrentUser).mockImplementation(() => new Promise((_, reject) => { rejectUpdate = reject; }));
    renderPage();
    expect((await screen.findAllByText("reader@example.test")).length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: "Edit name" }));
    fireEvent.change(screen.getByLabelText("Display name"), { target: { value: "Updated Reader" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(authApi.updateCurrentUser).toHaveBeenCalledTimes(1));
    expect(screen.getByRole("button", { name: "Save changes" }).hasAttribute("disabled")).toBe(true);
    rejectUpdate(new Error("raw upstream text"));
    const alerts = await screen.findAllByRole("alert");
    expect(alerts.some((node) => /Your display name could not be saved\. Please try again\./.test(node.textContent ?? ""))).toBe(true);
    expect(screen.queryByText("raw upstream text")).toBeNull();
  });

  it("shows Security summary and paginated session controls only for its section", async () => {
    nav.search = "section=security";
    renderPage();
    expect(await screen.findByText("Google sign-in")).toBeDefined();
    expect(await screen.findByText("Unknown client")).toBeDefined();
    expect(authApi.getCurrentUser).not.toHaveBeenCalled();
    expect(screen.getByText(/Last refreshed/)).toBeDefined();
  });

  it("keeps session management available for a Google-only account without offering password setup", async () => {
    nav.search = "section=security";
    vi.mocked(authApi.getAccountSecurity).mockResolvedValue({ has_password: false, google_linked: true, auth_methods: ["google"], google: { email: "reader@gmail.test", email_verified: true } });
    renderPage();
    expect(await screen.findByText("reader@gmail.test · Email verified")).toBeDefined();
    expect(screen.getByText(/Initial password creation is not available here/)).toBeDefined();
    expect(screen.queryByLabelText("Current password")).toBeNull();
    expect(await screen.findByText("Unknown client")).toBeDefined();
  });

  it("shows both configured sign-in methods and the verified linked Google email", async () => {
    nav.search = "section=security";
    vi.mocked(authApi.getAccountSecurity).mockResolvedValue({ has_password: true, google_linked: true, auth_methods: ["password", "google"], google: { email: "reader@gmail.test", email_verified: false } });
    renderPage();
    expect(await screen.findByText("reader@gmail.test · Email not verified")).toBeDefined();
    expect(screen.getAllByText("Configured")).toHaveLength(2);
  });

  it("loads additional session pages and deduplicates a repeated family", async () => {
    nav.search = "section=security";
    const current = { session_id: "family-a", is_current: true, created_at: "2026-01-01T00:00:00Z", last_refreshed_at: "2026-02-01T00:00:00Z", expires_at: "2026-02-02T00:00:00Z", client_label: "Browser" };
    vi.mocked(authApi.listSessions).mockImplementation(async (_limit, offset = 0) => offset === 0
      ? { items: [current], total: 2, limit: 1, offset: 0, has_more: true, truncated: true, next_offset: 1 }
      : { items: [current, { ...current, session_id: "family-b", is_current: false, client_label: "Another browser" }], total: 2, limit: 1, offset: 1, has_more: false, truncated: false, next_offset: null });
    renderPage();
    await screen.findByText("Browser");
    fireEvent.click(screen.getByRole("button", { name: "Load more sessions" }));
    expect(await screen.findByText("Another browser")).toBeDefined();
    expect(screen.getAllByText("Browser")).toHaveLength(1);
  });

  it("normalizes invalid sections to Profile without rendering placeholder functionality", async () => {
    nav.search = "section=unknown";
    renderPage();
    expect(await screen.findByRole("heading", { name: "Profile" })).toBeDefined();
    await waitFor(() => expect(nav.replace).toHaveBeenCalledWith("/w/workspace-a/settings", { scroll: false }));
    expect(screen.queryByText(/Appearance preferences will appear here/i)).toBeNull();
  });

  it("supports keyboard section navigation and enables the Workspace and Data & privacy sections", () => {
    renderPage();
    const profileTab = screen.getByRole("tab", { name: "Profile" });
    fireEvent.keyDown(profileTab, { key: "ArrowRight" });
    expect(nav.push).toHaveBeenCalledWith("/w/workspace-a/settings?section=security", { scroll: false });
    expect(screen.getByRole("tab", { name: /Workspace/ }).hasAttribute("disabled")).toBe(false);
    expect(screen.getByRole("tab", { name: /Research preferences/ }).hasAttribute("disabled")).toBe(false);
    expect(screen.getByRole("tab", { name: /Data & privacy/ }).hasAttribute("disabled")).toBe(false);
    fireEvent.click(screen.getByRole("tab", { name: /Workspace/ }));
    expect(nav.push).toHaveBeenCalledWith("/w/workspace-a/settings?section=workspace", { scroll: false });
  });

  it("requires explicit confirmation and sends only current and new passwords", async () => {
    nav.search = "section=security";
    renderPage();
    await screen.findByText("Google sign-in");
    fireEvent.change(screen.getByLabelText("Current password"), { target: { value: " current " } });
    fireEvent.change(screen.getByLabelText("New password"), { target: { value: " new-password " } });
    fireEvent.change(screen.getByLabelText("Confirm new password"), { target: { value: " new-password " } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(screen.getByRole("alertdialog")).toBeDefined();
    expect(authApi.changePassword).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Change password" }));
    await waitFor(() => expect(authApi.changePassword).toHaveBeenCalledWith({
      current_password: " current ", new_password: " new-password ",
    }));
  });

  it.each([
    ["PASSWORD_UNCHANGED", 400, "Choose a new password that differs from your current password."],
    ["PASSWORD_NOT_CONFIGURED", 400, "This account does not have a local password configured."],
    ["RATE_LIMIT_EXCEEDED", 429, "Too many attempts. Wait a little before trying again."],
    ["PASSWORD_CHANGE_UNAVAILABLE", 503, "Password changes are temporarily unavailable. Please try again later."],
  ] as const)("shows a safe password outcome for %s without exposing upstream text", async (code, status, message) => {
    nav.search = "section=security";
    vi.mocked(authApi.changePassword).mockRejectedValue(new AuthApiError("internal detail is hidden", { code: String(code), status: Number(status) }));
    renderPage();
    await screen.findByText("Google sign-in");
    fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "current" } });
    fireEvent.change(screen.getByLabelText("New password"), { target: { value: "new-password" } });
    fireEvent.change(screen.getByLabelText("Confirm new password"), { target: { value: "new-password" } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Change password" }));
    expect(await screen.findByText(message)).toBeDefined();
    expect(screen.queryByText("internal detail is hidden")).toBeNull();
  });

  it("rejects mismatched new passwords without opening confirmation or calling the API", async () => {
    nav.search = "section=security";
    renderPage();
    await screen.findByText("Google sign-in");
    fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "current" } });
    fireEvent.change(screen.getByLabelText("New password"), { target: { value: "new-password" } });
    fireEvent.change(screen.getByLabelText("Confirm new password"), { target: { value: "different-password" } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByText("The new password fields do not match.")).toBeDefined();
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(authApi.changePassword).not.toHaveBeenCalled();
  });

  it("maps an incorrect current-password response safely without replaying the mutation", async () => {
    nav.search = "section=security";
    vi.mocked(authApi.changePassword).mockRejectedValue(new AuthApiError("rejected", { code: "INVALID_CURRENT_PASSWORD", status: 400 }));
    renderPage();
    await screen.findByText("Google sign-in");
    fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "wrong-current" } });
    fireEvent.change(screen.getByLabelText("New password"), { target: { value: "new-password" } });
    fireEvent.change(screen.getByLabelText("Confirm new password"), { target: { value: "new-password" } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Change password" }));
    expect(await screen.findByText("The current password is incorrect.")).toBeDefined();
    expect(authApi.changePassword).toHaveBeenCalledTimes(1);
  });

  it("routes an uncertain password outcome to the existing sign-in flow without claiming success", async () => {
    nav.search = "section=security";
    vi.mocked(authApi.changePassword).mockRejectedValue(new AuthApiError("unknown", { code: "AUTH_MUTATION_OUTCOME_UNCERTAIN", status: 503 }));
    renderPage();
    await screen.findByText("Google sign-in");
    fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "current" } });
    fireEvent.change(screen.getByLabelText("New password"), { target: { value: "new-password" } });
    fireEvent.change(screen.getByLabelText("Confirm new password"), { target: { value: "new-password" } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Change password" }));
    await waitFor(() => expect(nav.replace).toHaveBeenCalledWith("/login?notice=security-change-unconfirmed"));
    expect(authApi.changePassword).toHaveBeenCalledTimes(1);
  });

  it("confirms revocation of another session without dropping the current account session", async () => {
    nav.search = "section=security";
    const current = { session_id: "family-a", is_current: true, created_at: "2026-01-01T00:00:00Z", last_refreshed_at: "2026-02-01T00:00:00Z", expires_at: "2026-02-02T00:00:00Z", client_label: "Current browser" };
    const other = { ...current, session_id: "family-b", is_current: false, client_label: "Other browser" };
    vi.mocked(authApi.listSessions).mockResolvedValue({ items: [current, other], total: 2, limit: 50, offset: 0, has_more: false, truncated: false, next_offset: null });
    vi.mocked(authApi.revokeSession).mockResolvedValue({ session_id: "family-b", revoked_current: false, message: "Revoked" });
    renderPage();
    await screen.findByText("Other browser");
    fireEvent.click(screen.getByRole("button", { name: "Revoke session" }));
    expect(screen.getByRole("alertdialog")).toBeDefined();
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Revoke session" }));
    await waitFor(() => expect(authApi.revokeSession).toHaveBeenCalledWith("family-b"));
    expect(useAuthStore.getState().user?.id).toBe("account-a");
  });

  it("keeps the current session on an unconfirmed other-session revocation and reconciles the list", async () => {
    nav.search = "section=security";
    const current = { session_id: "family-a", is_current: true, created_at: "2026-01-01T00:00:00Z", last_refreshed_at: "2026-02-01T00:00:00Z", expires_at: "2026-02-02T00:00:00Z", client_label: "Current browser" };
    const row = { session_id: "family-b", is_current: false, created_at: "2026-01-01T00:00:00Z", last_refreshed_at: "2026-02-01T00:00:00Z", expires_at: "2026-02-02T00:00:00Z", client_label: "Other browser" };
    vi.mocked(authApi.listSessions).mockResolvedValue({ items: [current, row], total: 2, limit: 50, offset: 0, has_more: false, truncated: false, next_offset: null });
    vi.mocked(authApi.revokeSession).mockRejectedValue(new AuthApiError("unknown", { code: "AUTH_MUTATION_OUTCOME_UNCERTAIN", status: 503 }));
    renderPage();
    await screen.findByText("Other browser");
    fireEvent.click(screen.getByRole("button", { name: "Revoke session" }));
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Revoke session" }));
    expect(await screen.findByText(/Your current session remains active; refreshing the session list/)).toBeDefined();
    expect(useAuthStore.getState().user?.id).toBe("account-a");
    expect(authApi.revokeSession).toHaveBeenCalledTimes(1);
  });

  it("reports uncertain current-session revocation while completing local sign-out", async () => {
    nav.search = "section=security";
    vi.mocked(authApi.logout).mockRejectedValue(new AuthApiError("unknown", { code: "AUTH_MUTATION_OUTCOME_UNCERTAIN", status: 503 }));
    renderPage();
    await screen.findByText("Google sign-in");
    fireEvent.click(screen.getByRole("button", { name: "Sign out this session" }));
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Sign out" }));
    await waitFor(() => expect(nav.replace).toHaveBeenCalledWith("/login?notice=server-revocation-unconfirmed"));
    expect(useAuthStore.getState().isAuthenticated).toBe(false);
    expect(authApi.logout).toHaveBeenCalledTimes(1);
  });

  it("navigates after confirmed current-session sign-out", async () => {
    nav.search = "section=security";
    vi.mocked(authApi.logout).mockResolvedValue({ message: "Signed out", server_revocation: "confirmed" });
    renderPage();
    await screen.findByText("Google sign-in");
    fireEvent.click(screen.getByRole("button", { name: "Sign out this session" }));
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Sign out" }));
    await waitFor(() => expect(nav.replace).toHaveBeenCalledWith("/login"));
    expect(useAuthStore.getState().isAuthenticated).toBe(false);
  });

  it("distinguishes an empty session list from a failed session request", async () => {
    nav.search = "section=security";
    vi.mocked(authApi.listSessions).mockResolvedValue({ items: [], total: 0, limit: 50, offset: 0, has_more: false, truncated: false, next_offset: null });
    renderPage();
    expect(await screen.findByText("No active sessions were returned.")).toBeDefined();
    expect(screen.queryByText("Sessions unavailable")).toBeNull();
  });

  it("clears protected account data after authoritative session authorization fails", async () => {
    nav.search = "section=security";
    vi.mocked(authApi.listSessions).mockRejectedValue(new ApiError(401, "private detail"));
    renderPage();
    await waitFor(() => expect(nav.replace).toHaveBeenCalledWith("/login?notice=session-expired"));
    expect(useAuthStore.getState().isAuthenticated).toBe(false);
    expect(screen.queryByText("private detail")).toBeNull();
  });

  it("requires confirmation before signing out all sessions", async () => {
    nav.search = "section=security";
    vi.mocked(authApi.logoutAll).mockResolvedValue({ sessions_revoked: 2, message: "Signed out" });
    renderPage();
    await screen.findByText("Google sign-in");
    fireEvent.click(screen.getByRole("button", { name: "Sign out all sessions" }));
    expect(screen.getByText(/Existing research jobs will not be cancelled/)).toBeDefined();
    expect(authApi.logoutAll).not.toHaveBeenCalled();
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Sign out all" }));
    await waitFor(() => expect(authApi.logoutAll).toHaveBeenCalledTimes(1));
  });

  it("routes an unconfirmed sign-out-all outcome to sign-in without claiming success", async () => {
    nav.search = "section=security";
    vi.mocked(authApi.logoutAll).mockRejectedValue(new AuthApiError("unknown", { code: "AUTH_MUTATION_OUTCOME_UNCERTAIN", status: 503 }));
    renderPage();
    await screen.findByText("Google sign-in");
    fireEvent.click(screen.getByRole("button", { name: "Sign out all sessions" }));
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Sign out all" }));
    await waitFor(() => expect(nav.replace).toHaveBeenCalledWith("/login?notice=security-change-unconfirmed"));
    expect(authApi.logoutAll).toHaveBeenCalledTimes(1);
  });
});
