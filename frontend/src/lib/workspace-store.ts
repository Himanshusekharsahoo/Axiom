import { create } from "zustand";
import type { Workspace } from "@/types/workspace";

/**
 * Workspace State Store.
 * 
 * IMPORTANT ARCHITECTURAL BOUNDARY:
 * Client-side workspace isolation in Zustand and TanStack Query is strictly
 * an in-browser display and cache-management measure. It prevents UI cross-contamination
 * between tabs or workspace switches.
 * 
 * IT DOES NOT FIX OR MITIGATE THE BACKEND DATABASE RLS VULNERABILITY (session-settable
 * app.current_workspace_id without membership verification). Production multi-tenant
 * readiness remains blocked until Codex's database-level remediation is accepted.
 */

interface WorkspaceState {
  currentWorkspaceId: string | null;
  workspaces: Workspace[];
  onWorkspaceChangeCallback: ((prevId: string | null, nextId: string | null) => void) | null;

  setCurrentWorkspaceId: (workspaceId: string) => void;
  setWorkspaces: (workspaces: Workspace[]) => void;
  removeWorkspace: (workspaceId: string) => void;
  setOnWorkspaceChange: (cb: (prevId: string | null, nextId: string | null) => void) => void;
  clear: () => void;
}

export const useWorkspaceStore = create<WorkspaceState>((set, get) => ({
  currentWorkspaceId: null,
  workspaces: [],
  onWorkspaceChangeCallback: null,

  setCurrentWorkspaceId: (workspaceId: string) => {
    const prevId = get().currentWorkspaceId;
    if (prevId !== workspaceId) {
      set({ currentWorkspaceId: workspaceId });
      const cb = get().onWorkspaceChangeCallback;
      if (cb) {
        cb(prevId, workspaceId);
      }
    }
  },

  setWorkspaces: (workspaces: Workspace[]) => {
    const currentId = get().currentWorkspaceId;
    set({ workspaces });
    if (workspaces.length === 0) {
      if (currentId !== null) {
        set({ currentWorkspaceId: null });
        const cb = get().onWorkspaceChangeCallback;
        if (cb) {
          cb(currentId, null);
        }
      }
      return;
    }
    if (!currentId || !workspaces.some((workspace) => workspace.id === currentId)) {
      get().setCurrentWorkspaceId(workspaces[0].id);
    }
  },

  removeWorkspace: (workspaceId: string) => {
    const nextWorkspaces = get().workspaces.filter((workspace) => workspace.id !== workspaceId);
    const currentId = get().currentWorkspaceId;
    set({ workspaces: nextWorkspaces });
    if (currentId === workspaceId) {
      const nextId = nextWorkspaces[0]?.id ?? null;
      set({ currentWorkspaceId: nextId });
      const cb = get().onWorkspaceChangeCallback;
      if (cb) {
        cb(currentId, nextId);
      }
    }
  },

  setOnWorkspaceChange: (cb) => {
    set({ onWorkspaceChangeCallback: cb });
  },

  clear: () => {
    set({
      currentWorkspaceId: null,
      workspaces: [],
    });
  },
}));
