import { describe, it, expect, vi, beforeEach } from "vitest";
import { useWorkspaceStore } from "@/lib/workspace-store";
import {
  clearAccountClientState,
  createQueryClient,
  evictWorkspaceCache,
  workspaceKeys,
} from "@/lib/query-client";
import { documentKeys } from "@/lib/api/documents";
import type { Workspace } from "@/types/workspace";

const mockWorkspaces: Workspace[] = [
  {
    id: "ws-alpha",
    name: "Alpha Workspace",
    slug: "alpha-workspace",
    organization_id: null,
    description: "First workspace",
    owner_id: "user-1",
    created_at: new Date().toISOString(),
  },
  {
    id: "ws-beta",
    name: "Beta Workspace",
    slug: "beta-workspace",
    organization_id: null,
    description: "Second workspace",
    owner_id: "user-1",
    created_at: new Date().toISOString(),
  },
];

describe("Workspace State and Cache Isolation", () => {
  beforeEach(() => {
    useWorkspaceStore.getState().clear();
  });

  it("sets workspaces and defaults to first workspace if none active", () => {
    const store = useWorkspaceStore.getState();
    expect(store.currentWorkspaceId).toBeNull();

    store.setWorkspaces(mockWorkspaces);
    expect(useWorkspaceStore.getState().workspaces.length).toBe(2);
    expect(useWorkspaceStore.getState().currentWorkspaceId).toBe("ws-alpha");
  });

  it("notifies registered callback when switching workspaces", () => {
    const changeCallback = vi.fn();
    useWorkspaceStore.getState().setOnWorkspaceChange(changeCallback);

    useWorkspaceStore.getState().setCurrentWorkspaceId("ws-alpha");
    expect(changeCallback).toHaveBeenCalledWith(null, "ws-alpha");

    useWorkspaceStore.getState().setCurrentWorkspaceId("ws-beta");
    expect(changeCallback).toHaveBeenCalledWith("ws-alpha", "ws-beta");

    // Switching to same workspace should not fire callback
    useWorkspaceStore.getState().setCurrentWorkspaceId("ws-beta");
    expect(changeCallback).toHaveBeenCalledTimes(2);
  });

  it("purges query cache for the departed workspace when switching", async () => {
    const queryClient = createQueryClient();

    // Populate cache for ws-alpha
    queryClient.setQueryData(workspaceKeys.detail("ws-alpha"), { data: "alpha-data" });
    queryClient.setQueryData(workspaceKeys.projects("ws-alpha"), ["proj-alpha"]);
    // Populate cache for ws-beta
    queryClient.setQueryData(workspaceKeys.detail("ws-beta"), { data: "beta-data" });

    expect(queryClient.getQueryData(workspaceKeys.detail("ws-alpha"))).toBeDefined();
    expect(queryClient.getQueryData(workspaceKeys.projects("ws-alpha"))).toBeDefined();

    // Set active workspace to ws-alpha then switch to ws-beta
    useWorkspaceStore.getState().setCurrentWorkspaceId("ws-alpha");
    useWorkspaceStore.getState().setCurrentWorkspaceId("ws-beta");

    // Queries for ws-alpha should have been removed
    expect(queryClient.getQueryData(workspaceKeys.detail("ws-alpha"))).toBeUndefined();
    expect(queryClient.getQueryData(workspaceKeys.projects("ws-alpha"))).toBeUndefined();

    // Query for ws-beta should remain untouched
    expect(queryClient.getQueryData(workspaceKeys.detail("ws-beta"))).toBeDefined();
  });

  it("evicts document, telemetry, and aggregated-artifact caches across workspace boundaries", () => {
    const queryClient = createQueryClient();

    queryClient.setQueryData(documentKeys.list("ws-alpha", { limit: 100 }), { items: ["doc-a"], total: 1 });
    queryClient.setQueryData(workspaceKeys.telemetryDocs("ws-alpha"), { items: [], total: 1 });
    queryClient.setQueryData(workspaceKeys.telemetryJobs("ws-alpha"), 3);
    queryClient.setQueryData(workspaceKeys.aggregatedArtifacts("ws-alpha", ["job-1"]), [{ id: "art-1" }]);

    queryClient.setQueryData(documentKeys.list("ws-beta", { limit: 100 }), { items: ["doc-b"], total: 1 });
    queryClient.setQueryData(workspaceKeys.telemetryDocs("ws-beta"), { items: [], total: 2 });

    evictWorkspaceCache(queryClient, "ws-alpha");

    expect(queryClient.getQueryData(documentKeys.list("ws-alpha", { limit: 100 }))).toBeUndefined();
    expect(queryClient.getQueryData(workspaceKeys.telemetryDocs("ws-alpha"))).toBeUndefined();
    expect(queryClient.getQueryData(workspaceKeys.telemetryJobs("ws-alpha"))).toBeUndefined();
    expect(queryClient.getQueryData(workspaceKeys.aggregatedArtifacts("ws-alpha", ["job-1"]))).toBeUndefined();

    expect(queryClient.getQueryData(documentKeys.list("ws-beta", { limit: 100 }))).toBeDefined();
    expect(queryClient.getQueryData(workspaceKeys.telemetryDocs("ws-beta"))).toBeDefined();
  });

  it("reselects or clears currentWorkspaceId when workspaces are removed or emptied", () => {
    const queryClient = createQueryClient();
    queryClient.setQueryData(documentKeys.list("ws-alpha", { limit: 100 }), { items: ["doc-a"], total: 1 });

    useWorkspaceStore.getState().setWorkspaces(mockWorkspaces);
    expect(useWorkspaceStore.getState().currentWorkspaceId).toBe("ws-alpha");

    useWorkspaceStore.getState().removeWorkspace("ws-alpha");
    expect(useWorkspaceStore.getState().workspaces.map((w) => w.id)).toEqual(["ws-beta"]);
    expect(useWorkspaceStore.getState().currentWorkspaceId).toBe("ws-beta");
    expect(queryClient.getQueryData(documentKeys.list("ws-alpha", { limit: 100 }))).toBeUndefined();

    useWorkspaceStore.getState().setWorkspaces([]);
    expect(useWorkspaceStore.getState().workspaces).toEqual([]);
    expect(useWorkspaceStore.getState().currentWorkspaceId).toBeNull();
  });

  it("clears React Query cache and workspace store via clearAccountClientState", async () => {
    const queryClient = createQueryClient();
    const cancelSpy = vi.spyOn(queryClient, "cancelQueries");

    useWorkspaceStore.getState().setWorkspaces(mockWorkspaces);
    queryClient.setQueryData(workspaceKeys.list(), mockWorkspaces);
    queryClient.setQueryData(documentKeys.all("ws-alpha"), { items: [] });

    clearAccountClientState(queryClient);

    expect(cancelSpy).toHaveBeenCalledTimes(1);
    expect(queryClient.getQueryData(workspaceKeys.list())).toBeUndefined();
    expect(queryClient.getQueryData(documentKeys.all("ws-alpha"))).toBeUndefined();
    expect(useWorkspaceStore.getState().workspaces).toEqual([]);
    expect(useWorkspaceStore.getState().currentWorkspaceId).toBeNull();
  });
});
