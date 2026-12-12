"use client";

import { useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/Card";
import { ConfirmationDialog } from "@/components/ui/ConfirmationDialog";
import { Input } from "@/components/ui/Input";
import { Spinner } from "@/components/ui/Spinner";
import { workspacesApi } from "@/lib/api/workspaces";
import { useAuthStore } from "@/lib/auth-store";
import { evictWorkspaceCache, workspaceKeys } from "@/lib/query-client";
import { notificationKeys } from "@/lib/notifications/query-keys";
import { useWorkspaceStore } from "@/lib/workspace-store";
import { ApiError } from "@/types/api";
import type { Workspace, WorkspaceSettings, WorkspaceUpdate } from "@/types/workspace";

type Draft = { name: string; description: string };
type DeleteState = "confirm" | "uncertain" | "unavailable";

function dateLabel(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Unavailable" : new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(date);
}

function errorMessage(error: unknown, fallback: string): string {
  if (error instanceof ApiError && error.status === 401) return "Your session could not be authorized. Sign in again before continuing.";
  if (error instanceof ApiError && error.status === 403) return "You do not have permission to perform this workspace action.";
  if (error instanceof ApiError && error.status === 422) return "Check the workspace name and description, then try again.";
  return fallback;
}

function sameWorkspace(settings: WorkspaceSettings, workspace: Workspace): WorkspaceSettings {
  return { ...settings, id: workspace.id, name: workspace.name, description: workspace.description ?? null, created_at: workspace.created_at };
}

export function WorkspaceSettingsSection({ workspaceId, userId }: { workspaceId: string; userId: string | null }) {
  const queryClient = useQueryClient();
  const router = useRouter();
  const setWorkspaces = useWorkspaceStore((state) => state.setWorkspaces);
  const removeWorkspace = useWorkspaceStore((state) => state.removeWorkspace);
  const [baseline, setBaseline] = useState<Draft | null>(null);
  const [draft, setDraft] = useState<Draft>({ name: "", description: "" });
  const [formError, setFormError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [copySuccess, setCopySuccess] = useState<string | null>(null);
  const [copyError, setCopyError] = useState<string | null>(null);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [deleteState, setDeleteState] = useState<DeleteState>("confirm");
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);

  const settingsQuery = useQuery({
    queryKey: workspaceKeys.settings(workspaceId),
    queryFn: () => workspacesApi.getWorkspaceSettings(workspaceId),
    enabled: Boolean(userId && workspaceId),
    retry: (count, error) => !(error instanceof ApiError && [401, 403, 404].includes(error.status)) && count < 2,
  });
  const settings = settingsQuery.data;
  const dirty = Boolean(baseline && (draft.name !== baseline.name || draft.description !== baseline.description));
  const serverChangedWhileEditing = Boolean(dirty && baseline && settings && (settings.name !== baseline.name || (settings.description ?? "") !== baseline.description));
  const canEdit = settings?.can_update_settings === true;
  const canDelete = settings?.can_delete_workspace === true;

  useEffect(() => {
    if (!settings || dirty) return;
    const next = { name: settings.name, description: settings.description ?? "" };
    setBaseline(next);
    setDraft(next);
  }, [settings?.id, settings?.name, settings?.description, dirty]);

  const updateMutation = useMutation({
    mutationFn: ({ id, request }: { id: string; request: WorkspaceUpdate }) => workspacesApi.updateWorkspace(id, request),
    onSuccess: async (updated, variables) => {
      if (useAuthStore.getState().user?.id !== userId || variables.id !== workspaceId) return;
      if (updated.id !== workspaceId) {
        setFormError("The server returned a different workspace identity. Your edits were not applied locally; refresh workspace information to reconcile.");
        await queryClient.invalidateQueries({ queryKey: workspaceKeys.settings(workspaceId) });
        return;
      }
      queryClient.setQueryData<Workspace>(workspaceKeys.detail(workspaceId), updated);
      queryClient.setQueryData<WorkspaceSettings>(workspaceKeys.settings(workspaceId), (current) => current ? sameWorkspace(current, updated) : current);
      queryClient.setQueryData<Workspace[]>(workspaceKeys.list(), (current) => current?.map((item) => item.id === updated.id ? { ...item, ...updated } : item));
      const store = useWorkspaceStore.getState();
      if (useAuthStore.getState().user?.id === userId) store.setWorkspaces(store.workspaces.map((item) => item.id === updated.id ? { ...item, ...updated } : item));
      const next = { name: updated.name, description: updated.description ?? "" };
      setBaseline(next);
      setDraft(next);
      setFormError(null);
      setNotice("Workspace settings were saved.");
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: workspaceKeys.detail(workspaceId) }),
        queryClient.invalidateQueries({ queryKey: workspaceKeys.list() }),
      ]);
    },
    onError: async (error, variables) => {
      if (useAuthStore.getState().user?.id !== userId || variables.id !== workspaceId) return;
      const uncertain = !(error instanceof ApiError) || error.status === 0 || error.status >= 500;
      setFormError(uncertain
        ? "The save outcome could not be confirmed. Your edits are still here; refresh workspace information to reconcile before trying again."
        : errorMessage(error, "Workspace settings could not be saved."));
      if (uncertain) {
        await Promise.all([
          queryClient.invalidateQueries({ queryKey: workspaceKeys.settings(workspaceId) }),
          queryClient.invalidateQueries({ queryKey: workspaceKeys.detail(workspaceId) }),
        ]);
      }
    },
  });

  const handleSave = () => {
    if (!settings || !baseline || !canEdit || serverChangedWhileEditing || updateMutation.isPending) return;
    if (!draft.name.trim()) { setFormError("Enter a workspace name."); return; }
    if (draft.name.length > 255) { setFormError("Workspace names must be 255 characters or fewer."); return; }
    const request: WorkspaceUpdate = { name: draft.name !== baseline.name ? draft.name : settings.name };
    if (draft.description !== baseline.description) request.description = draft.description === "" ? null : draft.description;
    setFormError(null);
    setNotice(null);
    updateMutation.mutate({ id: workspaceId, request });
  };

  const reconcileDeletion = async (targetId: string, actorId: string) => {
    if (useAuthStore.getState().user?.id !== actorId) return;
    try {
      const accessible = await workspacesApi.listWorkspaces();
      if (useAuthStore.getState().user?.id !== actorId) return;
      queryClient.setQueryData(workspaceKeys.list(), accessible);
      setWorkspaces(accessible);
      if (accessible.some((workspace) => workspace.id === targetId)) {
        setDeleteState("uncertain");
        setDeleteError("The workspace remains in your accessible list. Deletion was not confirmed; no second delete request was sent.");
      } else {
        evictWorkspaceCache(queryClient, targetId);
        removeWorkspace(targetId);
        queryClient.removeQueries({ queryKey: notificationKeys.listings(actorId), exact: false });
        void queryClient.invalidateQueries({ queryKey: notificationKeys.all(actorId) });
        setDeleteState("unavailable");
        setDeleteError("This workspace is no longer in your accessible workspace list. Its deletion status is not confirmed. You can return to the Workspace Hub.");
      }
      await queryClient.invalidateQueries({ queryKey: workspaceKeys.list() });
    } catch {
      if (useAuthStore.getState().user?.id !== actorId) return;
      setDeleteState("uncertain");
      setDeleteError("The server outcome remains unresolved and workspace access could not be checked. No second delete request was sent.");
    }
  };

  const handleDeleteConfirm = async () => {
    const targetId = workspaceId;
    const actorId = userId;
    if (!actorId || useAuthStore.getState().user?.id !== actorId) return;
    if (deleteState === "unavailable") { setDeleteOpen(false); router.replace("/workspaces"); return; }
    setDeleteBusy(true);
    setDeleteError(null);
    if (deleteState === "uncertain") {
      await reconcileDeletion(targetId, actorId);
      setDeleteBusy(false);
      return;
    }
    try {
      const result = await workspacesApi.deleteWorkspace(targetId);
      if (useAuthStore.getState().user?.id !== actorId) return;
      if (result.id !== targetId) throw new Error("The delete response did not match the requested workspace.");
      evictWorkspaceCache(queryClient, targetId);
      queryClient.setQueryData<Workspace[]>(workspaceKeys.list(), (current) => current?.filter((item) => item.id !== targetId));
      removeWorkspace(targetId);
      queryClient.removeQueries({ queryKey: notificationKeys.listings(actorId), exact: false });
      void queryClient.invalidateQueries({ queryKey: notificationKeys.all(actorId) });
      try {
        const accessible = await workspacesApi.listWorkspaces();
        if (useAuthStore.getState().user?.id === actorId) {
          const remaining = accessible.filter((item) => item.id !== targetId);
          queryClient.setQueryData(workspaceKeys.list(), remaining);
          setWorkspaces(remaining);
        }
      } catch {
        void queryClient.invalidateQueries({ queryKey: workspaceKeys.list(), refetchType: "all" }).catch(() => undefined);
      }
      setDeleteOpen(false);
      if (useAuthStore.getState().user?.id === actorId && typeof window !== "undefined" && window.location.pathname.startsWith(`/w/${targetId}/`)) router.replace("/workspaces");
    } catch (error) {
      if (useAuthStore.getState().user?.id !== actorId) return;
      if (error instanceof ApiError && error.status >= 400 && error.status < 500 && error.status !== 404 && error.status !== 401) {
        setDeleteState("confirm");
        setDeleteError(errorMessage(error, "Workspace deletion was rejected. It has not been removed from your workspace list."));
      } else {
        setDeleteState("uncertain");
        setDeleteError("Workspace deletion could not be confirmed. Check current access before taking further action.");
        await reconcileDeletion(targetId, actorId);
      }
    } finally {
      setDeleteBusy(false);
    }
  };

  const roleLabel = useMemo(() => {
    if (settings?.current_user_role === "workspace_admin") return "Workspace administrator";
    if (settings?.current_user_role === "researcher") return "Researcher";
    if (settings?.current_user_role === "viewer") return "Viewer";
    return settings ? "Role unavailable" : "";
  }, [settings?.current_user_role]);

  if (!userId || settingsQuery.isLoading) return <div role="status" className="flex items-center gap-2 py-10 axiom-text-muted"><Spinner size="sm" />Loading workspace settings…</div>;
  if (settingsQuery.isError || !settings || settings.id !== workspaceId) return <Alert variant="danger" title="Workspace settings unavailable">{errorMessage(settingsQuery.error, "Workspace information could not be loaded.")} <button type="button" className="ml-2 underline" onClick={() => void settingsQuery.refetch()}>Retry</button></Alert>;

  return <div className="space-y-5">
    <Card>
      <CardHeader><CardTitle>General information</CardTitle><CardDescription>Workspace details are shared with its active members.</CardDescription></CardHeader>
      <CardContent className="space-y-4">
        {notice && <Alert variant="success" title="Workspace updated">{notice}</Alert>}
        {formError && <Alert variant="danger" title="Could not save workspace">{formError}</Alert>}
        {settingsQuery.isFetching && dirty && <p role="status" className="text-xs axiom-text-muted">Checking for newer workspace information…</p>}
        {serverChangedWhileEditing && <Alert variant="warning" title="Workspace changed elsewhere">A newer name or description is available. Reload the latest values before saving to avoid overwriting that change. Your draft is preserved.</Alert>}
        <Input label="Workspace name" value={draft.name} maxLength={255} disabled={!canEdit || updateMutation.isPending} onChange={(event) => { setDraft((value) => ({ ...value, name: event.target.value })); setFormError(null); }} />
        <div className="space-y-1"><label htmlFor="workspace-description" className="block text-xs font-semibold uppercase tracking-wider axiom-text-secondary">Description</label><textarea id="workspace-description" value={draft.description} disabled={!canEdit || updateMutation.isPending} onChange={(event) => { setDraft((value) => ({ ...value, description: event.target.value })); setFormError(null); }} rows={4} className="w-full rounded-md border axiom-border-interactive axiom-bg-secondary px-3 py-2 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus disabled:cursor-not-allowed disabled:opacity-60" /></div>
        {canEdit ? <div className="flex flex-wrap gap-2"><Button type="button" onClick={handleSave} isLoading={updateMutation.isPending} disabled={!dirty || serverChangedWhileEditing}>Save changes</Button><Button type="button" variant="neutralSecondary" disabled={!dirty || updateMutation.isPending} onClick={() => { const latest = { name: settings.name, description: settings.description ?? "" }; setBaseline(latest); setDraft(latest); setFormError(null); setNotice(null); }}>Discard changes</Button>{serverChangedWhileEditing && <Button type="button" variant="outline" onClick={() => { const latest = { name: settings.name, description: settings.description ?? "" }; setBaseline(latest); setDraft(latest); setFormError(null); setNotice(null); }}>Reload latest values</Button>}</div> : <p className="text-sm axiom-text-muted">You have read-only access to workspace information.</p>}
      </CardContent>
    </Card>

    <Card>
      <CardHeader><CardTitle>Workspace information</CardTitle><CardDescription>Authoritative workspace details for the current account.</CardDescription></CardHeader>
      <CardContent className="grid gap-4 sm:grid-cols-2">
        <Info label="Your role" value={roleLabel} />
        <Info label="Created" value={dateLabel(settings.created_at)} />
        <div className="sm:col-span-2"><p className="text-xs font-medium uppercase tracking-wide axiom-text-muted">Workspace identifier</p><div className="mt-1 flex flex-wrap items-center gap-2"><code className="break-all text-sm axiom-text-primary">{settings.id}</code><Button type="button" size="sm" variant="outline" onClick={async () => { try { await navigator.clipboard.writeText(settings.id); setCopyError(null); setCopySuccess("Workspace identifier copied."); } catch { setCopySuccess(null); setCopyError("Clipboard access was unavailable. Select and copy the identifier instead."); }}}>Copy ID</Button></div>{copySuccess && <p role="status" className="mt-1 text-xs axiom-text-muted">{copySuccess}</p>}{copyError && <p role="alert" className="mt-1 text-xs axiom-text-muted">{copyError}</p>}</div>
      </CardContent>
    </Card>

    <Card>
      <CardHeader><CardTitle>Danger zone</CardTitle><CardDescription>Workspace deletion uses the existing soft-deletion policy.</CardDescription></CardHeader>
      <CardContent className="space-y-3"><p className="text-sm axiom-text-muted">Deleting this workspace removes it from normal navigation and deactivates active memberships. Historical records are retained under current behavior but may not remain accessible through ordinary routes. Active research and document processing are not automatically cancelled.</p>{canDelete ? <Button type="button" variant="mutedDanger" onClick={() => { setDeleteState("confirm"); setDeleteError(null); setDeleteOpen(true); }}>Delete workspace</Button> : <p className="text-sm axiom-text-muted">Workspace deletion is unavailable for your current role.</p>}</CardContent>
    </Card>

    <ConfirmationDialog open={deleteOpen} title={deleteState === "confirm" ? "Delete this workspace?" : deleteState === "uncertain" ? "Check workspace access" : "Workspace access changed"} description={deleteState === "confirm" ? `“${settings.name}” will no longer be accessible through normal workspace navigation. Active memberships will be deactivated. Associated historical data is retained under the current soft-deletion policy, but is not necessarily accessible through ordinary routes. Active research and document-processing work will not be cancelled automatically.` : deleteState === "uncertain" ? "The delete result was not confirmed. Check your current accessible workspace list; this check will not repeat the delete request." : "The workspace is absent from your accessible workspace list. This does not confirm whether it was deleted or access changed."} resource={<span className="break-all"><strong>{settings.name}</strong><br />{settings.id}</span>} confirmLabel={deleteState === "confirm" ? "Delete workspace" : deleteState === "uncertain" ? "Check access" : "Go to Workspace Hub"} pendingLabel={deleteState === "confirm" ? "Deleting workspace…" : "Checking access…"} pending={deleteBusy} error={deleteError} errorTitle="Workspace outcome" confirmVariant="mutedDanger" onCancel={() => { if (!deleteBusy) setDeleteOpen(false); }} onConfirm={() => void handleDeleteConfirm()} />
  </div>;
}

function Info({ label, value }: { label: string; value: string }) { return <div className="min-w-0"><p className="text-xs font-medium uppercase tracking-wide axiom-text-muted">{label}</p><p className="mt-1 break-words text-sm axiom-text-primary">{value}</p></div>; }
