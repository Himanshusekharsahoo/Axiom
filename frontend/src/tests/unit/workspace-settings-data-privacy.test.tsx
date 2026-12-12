import React from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { WorkspaceSettingsSection } from "@/components/settings/WorkspaceSettingsSection";
import { DataPrivacySettings } from "@/components/settings/DataPrivacySettings";
import { workspacesApi } from "@/lib/api/workspaces";
import { documentsApi } from "@/lib/api/documents";
import { useAuthStore } from "@/lib/auth-store";
import { useWorkspaceStore } from "@/lib/workspace-store";
import { workspaceKeys } from "@/lib/query-client";
import type { Workspace, WorkspaceSettings } from "@/types/workspace";
import { ApiError } from "@/types/api";

const nav = vi.hoisted(() => ({ replace: vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ replace: nav.replace }), usePathname: () => "/w/ws-a/settings" }));
vi.mock("@/lib/api/workspaces", () => ({ workspacesApi: { getWorkspaceSettings: vi.fn(), updateWorkspace: vi.fn(), deleteWorkspace: vi.fn(), listWorkspaces: vi.fn() } }));
vi.mock("@/lib/api/documents", () => ({
  documentsApi: { getDeletionPolicy: vi.fn() },
  documentKeys: {
    all: (id: string) => ["workspace", id, "documents"],
    deletionPolicy: (id: string) => ["workspace", id, "documents", "deletion-policy"],
  },
}));

const workspace: Workspace = { id: "ws-a", name: "Research", slug: "research", description: "Shared work", organization_id: null, created_at: "2026-02-01T00:00:00Z" };
const settings: WorkspaceSettings = { id: workspace.id, name: workspace.name, description: workspace.description ?? null, created_at: workspace.created_at, current_user_role: "workspace_admin", can_update_settings: true, can_delete_workspace: true };

function renderWithClient(child: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return { client, ...render(<QueryClientProvider client={client}>{child}</QueryClientProvider>) };
}

describe("Workspace and Data & privacy Settings", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.mocked(workspacesApi.getWorkspaceSettings).mockReset();
    vi.mocked(workspacesApi.updateWorkspace).mockReset();
    vi.mocked(workspacesApi.deleteWorkspace).mockReset();
    vi.mocked(workspacesApi.listWorkspaces).mockReset();
    vi.mocked(documentsApi.getDeletionPolicy).mockReset();
    nav.replace.mockReset();
    window.history.replaceState({}, "", "/w/ws-a/settings");
    useAuthStore.getState().setSession("token-a", 900, { id: "account-a", email: "a@example.test", full_name: "A", is_active: true, is_verified: true, created_at: "2026-01-01T00:00:00Z" });
    useWorkspaceStore.setState({ currentWorkspaceId: workspace.id, workspaces: [workspace] });
    vi.mocked(workspacesApi.getWorkspaceSettings).mockResolvedValue(settings);
    vi.mocked(workspacesApi.updateWorkspace).mockResolvedValue({ ...workspace, description: null });
    vi.mocked(workspacesApi.deleteWorkspace).mockResolvedValue({ id: workspace.id, message: "Workspace deleted" });
    vi.mocked(workspacesApi.listWorkspaces).mockResolvedValue([workspace]);
    vi.mocked(documentsApi.getDeletionPolicy).mockResolvedValue({ permanent_delete_enabled: false });
  });

  it("renders authoritative workspace role and leaves member access read-only", async () => {
    vi.mocked(workspacesApi.getWorkspaceSettings).mockResolvedValue({ ...settings, current_user_role: "viewer", can_update_settings: false, can_delete_workspace: false });
    renderWithClient(<WorkspaceSettingsSection workspaceId={workspace.id} userId="account-a" />);
    expect(await screen.findByText("Viewer")).toBeDefined();
    expect(screen.getByText("You have read-only access to workspace information.")).toBeDefined();
    expect(screen.queryByRole("button", { name: "Delete workspace" })).toBeNull();
  });

  it("sends explicit null only when the user clears the description and synchronizes authoritative data", async () => {
    renderWithClient(<WorkspaceSettingsSection workspaceId={workspace.id} userId="account-a" />);
    const description = await screen.findByLabelText("Description") as HTMLTextAreaElement;
    fireEvent.change(description, { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(workspacesApi.updateWorkspace).toHaveBeenCalledWith(workspace.id, { name: workspace.name, description: null }));
    await waitFor(() => expect(useWorkspaceStore.getState().workspaces[0].description).toBeNull());
  });

  it("omits an unchanged description for a name-only update", async () => {
    vi.mocked(workspacesApi.updateWorkspace).mockResolvedValue({ ...workspace, name: "Renamed" });
    renderWithClient(<WorkspaceSettingsSection workspaceId={workspace.id} userId="account-a" />);
    fireEvent.change(await screen.findByLabelText("Workspace name"), { target: { value: "Renamed" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(workspacesApi.updateWorkspace).toHaveBeenCalledWith(workspace.id, { name: "Renamed" }));
  });

  it("sends both explicitly changed fields together", async () => {
    vi.mocked(workspacesApi.updateWorkspace).mockResolvedValue({ ...workspace, name: "Renamed", description: "Updated description" });
    renderWithClient(<WorkspaceSettingsSection workspaceId={workspace.id} userId="account-a" />);
    fireEvent.change(await screen.findByLabelText("Workspace name"), { target: { value: "Renamed" } });
    fireEvent.change(screen.getByLabelText("Description"), { target: { value: "Updated description" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(workspacesApi.updateWorkspace).toHaveBeenCalledWith(workspace.id, { name: "Renamed", description: "Updated description" }));
  });

  it("preserves a dirty draft and blocks save when newer server values arrive", async () => {
    const { client } = renderWithClient(<WorkspaceSettingsSection workspaceId={workspace.id} userId="account-a" />);
    fireEvent.change(await screen.findByLabelText("Workspace name"), { target: { value: "My draft" } });
    client.setQueryData(workspaceKeys.settings(workspace.id), { ...settings, name: "New server name" });
    expect(await screen.findByText(/A newer name or description is available/)).toBeDefined();
    expect(screen.getByLabelText("Workspace name")).toHaveValue("My draft");
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
  });

  it("does not synchronize a delayed workspace update after the account switches", async () => {
    let resolveUpdate!: (value: Workspace) => void;
    vi.mocked(workspacesApi.updateWorkspace).mockImplementation(() => new Promise((resolve) => { resolveUpdate = resolve; }));
    renderWithClient(<WorkspaceSettingsSection workspaceId={workspace.id} userId="account-a" />);
    fireEvent.change(await screen.findByLabelText("Workspace name"), { target: { value: "Delayed name" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(workspacesApi.updateWorkspace).toHaveBeenCalledTimes(1));
    useAuthStore.getState().setSession("token-b", 900, { id: "account-b", email: "b@example.test", full_name: "B", is_active: true, is_verified: true, created_at: "2026-01-01T00:00:00Z" });
    resolveUpdate({ ...workspace, name: "Delayed name" });
    await waitFor(() => expect(useWorkspaceStore.getState().workspaces[0].name).toBe(workspace.name));
  });

  it("does not automatically replay an uncertain delete and labels access loss without claiming deletion", async () => {
    vi.mocked(workspacesApi.deleteWorkspace).mockRejectedValue(new ApiError(0, "network"));
    vi.mocked(workspacesApi.listWorkspaces).mockResolvedValue([]);
    renderWithClient(<WorkspaceSettingsSection workspaceId={workspace.id} userId="account-a" />);
    fireEvent.click(await screen.findByRole("button", { name: "Delete workspace" }));
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Delete workspace" }));
    await screen.findByText(/This workspace is no longer in your accessible workspace list/);
    expect(workspacesApi.deleteWorkspace).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: "Go to Workspace Hub" })).toBeDefined();
    expect(screen.queryByText(/deletion was confirmed/i)).toBeNull();
  });

  it("synchronizes the store and returns to the Workspace Hub after confirmed deletion", async () => {
    const other: Workspace = { ...workspace, id: "ws-b", name: "Other workspace", slug: "other" };
    useWorkspaceStore.setState({ currentWorkspaceId: workspace.id, workspaces: [workspace, other] });
    vi.mocked(workspacesApi.listWorkspaces).mockResolvedValue([other]);
    renderWithClient(<WorkspaceSettingsSection workspaceId={workspace.id} userId="account-a" />);
    fireEvent.click(await screen.findByRole("button", { name: "Delete workspace" }));
    fireEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Delete workspace" }));
    await waitFor(() => expect(nav.replace).toHaveBeenCalledWith("/workspaces"));
    expect(useWorkspaceStore.getState().workspaces.map((item) => item.id)).toEqual(["ws-b"]);
    expect(workspacesApi.deleteWorkspace).toHaveBeenCalledTimes(1);
  });

  it("links to existing data routes and reports permanent deletion as unavailable when the policy says so", async () => {
    renderWithClient(<DataPrivacySettings workspaceId="ws-a" />);
    expect(screen.getByRole("link", { name: /Documents/ })).toHaveAttribute("href", "/w/ws-a/knowledge?tab=documents");
    expect(screen.getByRole("link", { name: /Research history/ })).toHaveAttribute("href", "/w/ws-a/research");
    expect(screen.getByRole("link", { name: /Reports and exports/ })).toHaveAttribute("href", "/w/ws-a/knowledge?tab=reports");
    expect(await screen.findByText(/Currently unavailable in the existing workflow/)).toBeDefined();
    expect(screen.queryByRole("button", { name: /Delete account|Download all data|Erase workspace/i })).toBeNull();
  });
});
