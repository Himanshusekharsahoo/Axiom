"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useParams, usePathname, useRouter, useSearchParams } from "next/navigation";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Eye, EyeOff, KeyRound, Monitor, Shield, UserRound } from "lucide-react";
import { Alert } from "@/components/ui/Alert";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/Card";
import { ConfirmationDialog } from "@/components/ui/ConfirmationDialog";
import { Breadcrumbs } from "@/components/navigation/Breadcrumbs";
import { Input } from "@/components/ui/Input";
import { Spinner } from "@/components/ui/Spinner";
import { authApi, AuthApiError, type AuthSessionItem } from "@/lib/api/auth";
import { ApiError } from "@/types/api";
import { useAuthStore } from "@/lib/auth-store";
import { invalidateAuthSession } from "@/lib/auth-sync";
import { accountKeys, clearAccountClientState } from "@/lib/query-client";
import type { User } from "@/types/auth";
import { AppearanceSettings, ResearchPreferencesSettings } from "@/components/settings/PreferenceSections";
import { WorkspaceSettingsSection } from "@/components/settings/WorkspaceSettingsSection";
import { DataPrivacySettings } from "@/components/settings/DataPrivacySettings";

type Section = "profile" | "security" | "appearance" | "workspace" | "research" | "data-privacy";
const sections: { id: Section; label: string; available: boolean }[] = [
  { id: "profile", label: "Profile", available: true },
  { id: "security", label: "Security", available: true },
  { id: "appearance", label: "Appearance", available: true },
  { id: "workspace", label: "Workspace", available: true },
  { id: "research", label: "Research preferences", available: true },
  { id: "data-privacy", label: "Data & privacy", available: true },
];
const SESSION_PAGE_SIZE = 50;

function safeErrorMessage(error: unknown, fallback: string): string {
  if (error instanceof AuthApiError) {
    if (error.code === "INVALID_CURRENT_PASSWORD") return "The current password is incorrect.";
    if (error.code === "PASSWORD_UNCHANGED") return "Choose a new password that differs from your current password.";
    if (error.code === "PASSWORD_NOT_CONFIGURED") return "This account does not have a local password configured.";
    if (error.code === "AUTH_MUTATION_OUTCOME_UNCERTAIN") return "The server outcome could not be confirmed. Sign in again and check the current account state before retrying.";
    if (error.status === 429 || error.code?.includes("RATE_LIMIT")) return "Too many attempts. Wait a little before trying again.";
    if (error.code === "PASSWORD_CHANGE_UNAVAILABLE") return "Password changes are temporarily unavailable. Please try again later.";
    if (error.status === 401 || error.status === 403) return "Your session is no longer authorized. Sign in again.";
  }
  if (error instanceof ApiError) {
    if (error.status === 401 || error.status === 403) return "Your session is no longer authorized. Sign in again.";
    if (error.status === 429) return "Too many attempts. Wait a little before trying again.";
  }
  return fallback;
}

function isAuthorizationError(error: unknown): boolean {
  return (error instanceof AuthApiError || error instanceof ApiError) && (error.status === 401 || error.status === 403);
}

function displayDate(value?: string | null): string {
  if (!value) return "Unavailable";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Unavailable" : new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(date);
}

function initials(name: string | null | undefined, email: string): string {
  const source = name?.trim() || email.trim();
  const parts = source.split(/\s+/).filter(Boolean);
  return (parts.length > 1 ? `${parts[0][0]}${parts.at(-1)?.[0]}` : source.slice(0, 2)).toUpperCase() || "A";
}

export default function SettingsPage() {
  const params = useParams<{ workspaceId: string }>();
  const workspaceId = params.workspaceId;
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const currentSection = searchParams.get("section") || "profile";
  const requestedSection = sections.find((item) => item.id === currentSection);
  const section: Section = requestedSection?.available ? requestedSection.id : "profile";
  const userId = useAuthStore((state) => state.user?.id ?? null);
  const queryClient = useQueryClient();

  useEffect(() => {
    if (!requestedSection?.available) router.replace(pathname, { scroll: false });
  }, [currentSection, pathname, requestedSection?.available, router]);

  const chooseSection = (next: Section) => {
    if (!sections.find((item) => item.id === next)?.available) return;
    router.push(next === "profile" ? pathname : `${pathname}?section=${next}`, { scroll: false });
  };

  const profileQuery = useQuery({
    queryKey: userId ? accountKeys.profile(userId) : ["account", "anonymous", "profile"],
    queryFn: authApi.getCurrentUser,
    enabled: !!userId && section === "profile",
    retry: (count, error) => !(error instanceof ApiError && [401, 403].includes(error.status)) && count < 2,
  });

  return (
    <div className="mx-auto w-full max-w-5xl space-y-6">
      <header className="space-y-2">
        <Breadcrumbs items={[{ label: "Workspace", href: `/w/${workspaceId}` }, { label: "Settings" }]} />
        <h1 className="text-2xl font-semibold axiom-text-primary">Settings</h1>
        <p className="text-sm axiom-text-muted">Manage your account, workspace, appearance, and research defaults.</p>
      </header>

      <div className="grid gap-6 md:grid-cols-[13rem_minmax(0,1fr)]">
        <nav role="tablist" aria-label="Settings sections" aria-orientation="vertical" className="space-y-1">
          {sections.map((item) => (
            <button
              key={item.id}
              id={`settings-tab-${item.id}`}
              type="button"
              role="tab"
              aria-selected={item.available && section === item.id}
              aria-controls="settings-panel"
              tabIndex={item.available && section === item.id ? 0 : -1}
              disabled={!item.available}
              title={item.available ? undefined : "Available in a later Settings update"}
              onClick={() => chooseSection(item.id)}
              onKeyDown={(event) => {
                if (!["ArrowDown", "ArrowUp", "ArrowRight", "ArrowLeft", "Home", "End"].includes(event.key)) return;
                const enabled = Array.from(event.currentTarget.closest('[role="tablist"]')?.querySelectorAll<HTMLButtonElement>('[role="tab"]:not(:disabled)') ?? []);
                const index = enabled.indexOf(event.currentTarget);
                const nextIndex = event.key === "Home" ? 0 : event.key === "End" ? enabled.length - 1 : (index + (event.key === "ArrowDown" || event.key === "ArrowRight" ? 1 : -1) + enabled.length) % enabled.length;
                event.preventDefault();
                enabled[nextIndex]?.focus();
                enabled[nextIndex]?.click();
              }}
              className={`flex min-h-10 shrink-0 items-center gap-2 rounded-lg px-3 text-left text-sm transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus disabled:cursor-not-allowed disabled:opacity-50 md:w-full ${section === item.id && item.available ? "axiom-bg-active axiom-text-primary" : "axiom-text-muted hover:axiom-bg-hover hover:axiom-text-primary"}`}
            >
              {item.id === "profile" ? <UserRound className="h-4 w-4" aria-hidden="true" /> : item.id === "security" ? <Shield className="h-4 w-4" aria-hidden="true" /> : <Monitor className="h-4 w-4" aria-hidden="true" />}
              <span>{item.label}</span>
              {!item.available && <span aria-hidden="true" className="text-[10px]">Later</span>}
              {!item.available && <span className="sr-only">Available in a later Settings update</span>}
            </button>
          ))}
        </nav>

        <div id="settings-panel" role="tabpanel" aria-labelledby={`settings-tab-${section}`} className="min-w-0 space-y-5">
          {section === "profile" ? <ProfileSection key={userId ?? "anonymous"} userId={userId} query={profileQuery} /> : null}
          {section === "security" ? <SecuritySection key={userId ?? "anonymous"} userId={userId} /> : null}
          {section === "appearance" ? <AppearanceSettings key={`appearance-${userId ?? "anonymous"}`} /> : null}
          {section === "workspace" ? <WorkspaceSettingsSection key={`${userId ?? "anonymous"}-${workspaceId}`} workspaceId={workspaceId} userId={userId} /> : null}
          {section === "research" ? <ResearchPreferencesSettings key={`research-${userId ?? "anonymous"}`} /> : null}
          {section === "data-privacy" ? <DataPrivacySettings workspaceId={workspaceId} /> : null}
        </div>
      </div>
    </div>
  );
}

function ProfileSection({ userId, query }: { userId: string | null; query: { data?: User; isLoading: boolean; isError: boolean; error: unknown; refetch: () => Promise<unknown> } }) {
  const setUser = useAuthStore((state) => state.setUser);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [formError, setFormError] = useState<string | null>(null);
  const queryClient = useQueryClient();
  const mutation = useMutation({
    mutationFn: (full_name: string) => authApi.updateCurrentUser({ full_name }),
    onSuccess: (updated) => {
      if (useAuthStore.getState().user?.id !== userId || updated.id !== userId) return;
      setUser(updated);
      queryClient.setQueryData(accountKeys.profile(userId!), updated);
      setDraft(updated.full_name ?? "");
      setEditing(false);
      setFormError(null);
    },
    onError: (error) => {
      if (isAuthorizationError(error) && useAuthStore.getState().user?.id === userId) {
        invalidateAuthSession(userId ?? undefined);
        clearAccountClientState(queryClient);
        return;
      }
      setFormError(safeErrorMessage(error, "Your display name could not be saved. Please try again."));
    },
  });
  const user = query.data;
  const isDirty = (user?.full_name ?? "") !== draft;

  useEffect(() => {
    if (!editing && user) setDraft(user.full_name ?? "");
  }, [editing, user?.id, user?.full_name]);
  useEffect(() => {
    if (isAuthorizationError(query.error) && userId && useAuthStore.getState().user?.id === userId) {
      invalidateAuthSession(userId);
      clearAccountClientState(queryClient);
    }
  }, [query.error, queryClient, userId]);

  if (!userId || query.isLoading) return <div role="status" className="flex items-center gap-2 py-10 axiom-text-muted"><Spinner size="sm" />Loading account profile…</div>;
  if (query.isError || !user) return <Alert variant="danger" title="Profile unavailable">{safeErrorMessage(query.error, "Account information could not be loaded.")} <button className="ml-2 underline" type="button" onClick={() => void query.refetch()}>Retry</button></Alert>;

  return <>
    <Card>
      <CardHeader><CardTitle>Profile</CardTitle><CardDescription>Your account identity is shared across your workspaces.</CardDescription></CardHeader>
      <CardContent className="space-y-6">
        <div className="flex items-center gap-4 border-b axiom-border-soft pb-5">
          <div role="img" aria-label={`${user.full_name || user.email} initials`} className="flex h-14 w-14 shrink-0 items-center justify-center rounded-full border axiom-border axiom-bg-secondary text-lg font-semibold axiom-text-primary">{initials(user.full_name, user.email)}</div>
          <div className="min-w-0"><p className="truncate text-lg font-semibold axiom-text-primary">{user.full_name?.trim() || "Name not set"}</p><p className="truncate text-sm axiom-text-muted">{user.email}</p></div>
        </div>
        {formError && <Alert variant="danger" title="Could not save profile">{formError}</Alert>}
        {editing ? <form className="space-y-4" onSubmit={(event) => { event.preventDefault(); if (mutation.isPending) return; if (!draft.trim()) { setFormError("Enter a display name."); return; } if (draft.length > 255) { setFormError("Display name must be 255 characters or fewer."); return; } setFormError(null); mutation.mutate(draft); }}>
          <Input label="Display name" name="full_name" autoComplete="name" maxLength={255} value={draft} onChange={(event) => setDraft(event.target.value)} aria-invalid={!!formError} aria-describedby={formError ? "display-name-help display-name-error" : "display-name-help"} />
          <p id="display-name-help" className="text-xs axiom-text-muted">Up to 255 characters. The server applies its established name normalization.</p>
          {formError && <p id="display-name-error" className="sr-only" role="alert">{formError}</p>}
          <div className="flex flex-wrap gap-2"><Button type="submit" isLoading={mutation.isPending} disabled={!isDirty || !draft.trim()}>Save changes</Button><Button type="button" variant="neutralSecondary" disabled={mutation.isPending} onClick={() => { setDraft(user.full_name ?? ""); setEditing(false); setFormError(null); }}>Discard</Button></div>
        </form> : <div className="flex flex-wrap items-center justify-between gap-3"><div><p className="text-sm font-medium axiom-text-primary">Display name</p><p className="mt-1 text-sm axiom-text-muted">{user.full_name?.trim() || "No display name set"}</p></div><Button type="button" variant="outline" onClick={() => { setDraft(user.full_name ?? ""); setEditing(true); }}>Edit name</Button></div>}
      </CardContent>
    </Card>
    <Card>
      <CardHeader><CardTitle>Account information</CardTitle><CardDescription>Email changes and verification actions are not available here.</CardDescription></CardHeader>
      <CardContent className="grid gap-4 sm:grid-cols-2">
        <Info label="Email address" value={user.email} />
        <Info label="Email verification" value={typeof user.is_verified === "boolean" ? user.is_verified ? "Verified" : "Not verified" : "Status unavailable"} />
        <Info label="Account created" value={displayDate(user.created_at)} />
      </CardContent>
    </Card>
  </>;
}

function Info({ label, value }: { label: string; value: string }) { return <div className="min-w-0"><p className="text-xs font-medium uppercase tracking-wide axiom-text-muted">{label}</p><p className="mt-1 break-words text-sm axiom-text-primary">{value}</p></div>; }

function SecuritySection({ userId }: { userId: string | null }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const security = useQuery({ queryKey: userId ? accountKeys.security(userId) : ["account", "anonymous", "security"], queryFn: authApi.getAccountSecurity, enabled: !!userId });
  const sessions = useInfiniteQuery({
    queryKey: userId ? accountKeys.sessions(userId) : ["account", "anonymous", "sessions"],
    queryFn: ({ pageParam }) => authApi.listSessions(SESSION_PAGE_SIZE, pageParam),
    initialPageParam: 0,
    getNextPageParam: (last) => last.has_more && last.next_offset !== null ? last.next_offset : undefined,
    enabled: !!userId,
  });
  const allSessions = useMemo(() => {
    const seen = new Set<string>();
    return (sessions.data?.pages.flatMap((page) => page.items) ?? []).filter((item) => {
      if (seen.has(item.session_id)) return false;
      seen.add(item.session_id);
      return true;
    });
  }, [sessions.data]);
  const [pendingAction, setPendingAction] = useState<{ kind: "password" | "revoke" | "current" | "all"; session?: AuthSessionItem } | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [passwordError, setPasswordError] = useState<string | null>(null);
  const [successMessage, setSuccessMessage] = useState<string | null>(null);
  const [currentLogoutPending, setCurrentLogoutPending] = useState(false);
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [showPassword, setShowPassword] = useState<Record<string, boolean>>({});
  const [busySession, setBusySession] = useState<string | null>(null);
  const actionIdentity = useRef<{ userId: string | null; accessToken: string | null } | null>(null);
  const passwordAvailable = security.data?.has_password === true;

  useEffect(() => {
    setCurrentPassword(""); setNewPassword(""); setConfirmPassword(""); setShowPassword({}); setPendingAction(null); setActionError(null); setPasswordError(null); setSuccessMessage(null);
  }, [userId]);

  const clearPasswordFields = () => {
    setCurrentPassword(""); setNewPassword(""); setConfirmPassword(""); setShowPassword({});
  };

  const goToLogin = (notice?: string) => {
    const activeState = useAuthStore.getState();
    const activeUserId = activeState.user?.id;
    const originalAction = actionIdentity.current;
    if (activeUserId && activeUserId !== userId) return;
    if (activeUserId && originalAction && activeState.accessToken !== originalAction.accessToken) {
      clearPasswordFields();
      setPendingAction(null);
      setActionError("Your sign-in changed while this request was in progress. Check the current account state before continuing.");
      return;
    }
    if (activeUserId === userId) {
      invalidateAuthSession(userId ?? undefined);
      clearAccountClientState(queryClient);
    }
    router.replace(notice ? `/login?notice=${notice}` : "/login");
  };
  useEffect(() => {
    if ((!isAuthorizationError(security.error) && !isAuthorizationError(sessions.error)) || !userId) return;
    if (useAuthStore.getState().user?.id !== userId) return;
    invalidateAuthSession(userId);
    clearAccountClientState(queryClient);
    router.replace("/login?notice=session-expired");
  }, [router, security.error, sessions.error, queryClient, userId]);
  const updateMutation = useMutation({
    mutationFn: async () => {
      if (newPassword.length < 8 || newPassword.length > 128) throw new Error("Password length must be between 8 and 128 characters.");
      if (newPassword !== confirmPassword) throw new Error("The new password fields do not match.");
      return authApi.changePassword({ current_password: currentPassword, new_password: newPassword });
    },
    onSuccess: () => { clearPasswordFields(); goToLogin("password-updated-sign-in-again"); },
    onError: (error) => {
      if (error instanceof AuthApiError && error.code === "AUTH_MUTATION_OUTCOME_UNCERTAIN") {
        clearPasswordFields();
        goToLogin("security-change-unconfirmed");
        return;
      }
      if (isAuthorizationError(error)) { clearPasswordFields(); goToLogin("session-expired"); return; }
      setPasswordError(safeErrorMessage(error, error instanceof Error && !("status" in error) ? error.message : "Password change could not be completed."));
      setPendingAction(null);
    },
  });

  const revokeMutation = useMutation({
    mutationFn: (sessionId: string) => authApi.revokeSession(sessionId),
    onMutate: (sessionId) => { setBusySession(sessionId); setActionError(null); },
    onSuccess: async (result) => {
      const activeUserId = useAuthStore.getState().user?.id;
      if (activeUserId && activeUserId !== userId) return;
      if (result.revoked_current) { goToLogin(); return; }
      if (activeUserId !== userId) return;
      setSuccessMessage("Session revocation was confirmed.");
      setPendingAction(null);
      await queryClient.invalidateQueries({ queryKey: accountKeys.sessions(userId!) });
    },
    onError: async (error) => {
      if (isAuthorizationError(error)) { goToLogin("session-expired"); return; }
      setActionError(error instanceof AuthApiError && error.code === "AUTH_MUTATION_OUTCOME_UNCERTAIN"
        ? "Session revocation was not confirmed. Your current session remains active; refreshing the session list."
        : safeErrorMessage(error, "Session revocation could not be confirmed. Refresh the list before trying again."));
      setPendingAction(null);
      await queryClient.invalidateQueries({ queryKey: accountKeys.sessions(userId!) });
    },
    onSettled: () => setBusySession(null),
  });
  const logoutAllMutation = useMutation({
    mutationFn: authApi.logoutAll,
    onSuccess: () => goToLogin(),
    onError: (error) => {
      if (error instanceof AuthApiError && error.code === "AUTH_MUTATION_OUTCOME_UNCERTAIN") { goToLogin("security-change-unconfirmed"); return; }
      if (isAuthorizationError(error)) { goToLogin("session-expired"); return; }
      setActionError(safeErrorMessage(error, "Sign out all sessions could not be confirmed."));
      setPendingAction(null);
    },
  });

  async function signOutCurrent() {
    setCurrentLogoutPending(true);
    setActionError(null);
    let notice: string | undefined;
    try {
      const result = await authApi.logout();
      if (result.server_revocation !== "confirmed") notice = "server-revocation-unconfirmed";
    } catch {
      notice = "server-revocation-unconfirmed";
    }
    goToLogin(notice);
  }

  const action = pendingAction;
  const confirmAction = () => {
    if (!action) return;
    actionIdentity.current = { userId: useAuthStore.getState().user?.id ?? null, accessToken: useAuthStore.getState().accessToken };
    if (action.kind === "password") updateMutation.mutate();
    if (action.kind === "revoke" && action.session) revokeMutation.mutate(action.session.session_id);
    if (action.kind === "current") void signOutCurrent();
    if (action.kind === "all") logoutAllMutation.mutate();
  };
  const actionPending = updateMutation.isPending || revokeMutation.isPending || logoutAllMutation.isPending || currentLogoutPending;

  return <>
    <Card>
      <CardHeader><CardTitle>Sign-in methods</CardTitle><CardDescription>These methods come from your account’s verified security settings.</CardDescription></CardHeader>
      <CardContent>
        {security.isLoading ? <p role="status" className="flex items-center gap-2 text-sm axiom-text-muted"><Spinner size="sm" />Loading sign-in methods…</p> : security.isError || !security.data ? <Alert variant="danger" title="Security summary unavailable">{safeErrorMessage(security.error, "Sign-in methods could not be loaded.")} <button type="button" className="ml-2 underline" onClick={() => void security.refetch()}>Retry</button></Alert> : <div className="space-y-3">
          <MethodRow label="Password" enabled={security.data.has_password} />
          <MethodRow label="Google sign-in" enabled={security.data.google_linked} />
          {security.data.google_linked && security.data.google?.email && <div className="ml-6 text-sm axiom-text-muted">{security.data.google.email} · {security.data.google.email_verified ? "Email verified" : "Email not verified"}</div>}
        </div>}
      </CardContent>
    </Card>

    <Card>
      <CardHeader><CardTitle>Change password</CardTitle><CardDescription>Changing your password signs out all existing sessions, including this browser.</CardDescription></CardHeader>
      <CardContent className="space-y-4">
        {security.isLoading ? <p role="status" className="flex items-center gap-2 text-sm axiom-text-muted"><Spinner size="sm" />Checking password eligibility…</p> : !security.isError && security.data && !passwordAvailable ? <Alert variant="info" title="Google sign-in account">This account has no local password configured. Initial password creation is not available here. Session management remains available below.</Alert> : null}
        {passwordAvailable && <form className="space-y-4" onSubmit={(event) => { event.preventDefault(); setPasswordError(null); if (newPassword.length < 8 || newPassword.length > 128) { setPasswordError("Password length must be between 8 and 128 characters."); return; } if (newPassword !== confirmPassword) { setPasswordError("The new password fields do not match."); return; } setPendingAction({ kind: "password" }); }}>
          <PasswordInput label="Current password" value={currentPassword} onChange={setCurrentPassword} visible={!!showPassword.current} onToggle={() => setShowPassword((value) => ({ ...value, current: !value.current }))} autoComplete="current-password" />
          <PasswordInput label="New password" value={newPassword} onChange={setNewPassword} visible={!!showPassword.next} onToggle={() => setShowPassword((value) => ({ ...value, next: !value.next }))} autoComplete="new-password" />
          <PasswordInput label="Confirm new password" value={confirmPassword} onChange={setConfirmPassword} visible={!!showPassword.confirm} onToggle={() => setShowPassword((value) => ({ ...value, confirm: !value.confirm }))} autoComplete="new-password" />
          {passwordError && <Alert variant="danger" title="Password change unavailable">{passwordError}</Alert>}
          <Button type="submit" disabled={!currentPassword || !newPassword || !confirmPassword}>Continue</Button>
        </form>}
        {!passwordAvailable && security.data?.has_password !== false && security.isError ? <p className="text-sm axiom-text-muted">The form is unavailable until account security has been verified.</p> : null}
      </CardContent>
    </Card>

    <Card>
      <CardHeader><div className="flex flex-wrap items-start justify-between gap-3"><div><CardTitle>Active sessions</CardTitle><CardDescription>Review and revoke the sessions currently associated with your account.</CardDescription></div><Button type="button" variant="outline" size="sm" onClick={() => void sessions.refetch()}>Refresh sessions</Button></div></CardHeader>
      <CardContent className="space-y-4">
        {actionError && !(passwordAvailable && action?.kind === "password") && <Alert variant="danger" title="Session action could not be confirmed">{actionError}</Alert>}
        {successMessage && <Alert variant="success" title="Session updated">{successMessage}</Alert>}
        {sessions.isLoading ? <p role="status" className="flex items-center gap-2 py-3 text-sm axiom-text-muted"><Spinner size="sm" />Loading sessions…</p> : sessions.isError && allSessions.length === 0 ? <Alert variant="danger" title="Sessions unavailable">{safeErrorMessage(sessions.error, "Active sessions could not be loaded.")} <button type="button" className="ml-2 underline" onClick={() => void sessions.refetch()}>Retry</button></Alert> : allSessions.length === 0 ? <p className="py-3 text-sm axiom-text-muted">No active sessions were returned.</p> : <>
          {sessions.isError && <Alert variant="warning" title="Could not load more sessions">Previously loaded sessions remain visible. <button type="button" className="ml-2 underline" onClick={() => void sessions.fetchNextPage()}>Retry</button></Alert>}
          {sessions.data?.pages.some((page) => page.has_more && page.next_offset === null) && <Alert variant="warning" title="Session list is incomplete">The server did not provide a continuation for the remaining sessions. Refresh the list before relying on it.</Alert>}
          <p className="text-xs axiom-text-muted">Showing {allSessions.length} of {sessions.data?.pages[0]?.total ?? allSessions.length} sessions. Offset pages may shift while sessions change.</p>
          <ul className="divide-y axiom-border-soft">
            {allSessions.map((item) => <li key={item.session_id} className="flex flex-col justify-between gap-3 py-4 sm:flex-row sm:items-center">
              <div className="min-w-0 space-y-1"><div className="flex flex-wrap items-center gap-2"><p className="font-medium axiom-text-primary">{item.client_label || "Unknown client"}</p>{item.is_current && <Badge variant="default">This session</Badge>}</div><p className="text-xs axiom-text-muted">Created {displayDate(item.created_at)} · Last refreshed {displayDate(item.last_refreshed_at)}</p><p className="text-xs axiom-text-muted">Expires {displayDate(item.expires_at)}</p></div>
              {item.is_current ? <Button type="button" variant="mutedDanger" size="sm" disabled={!!busySession} onClick={() => { setActionError(null); setPendingAction({ kind: "current", session: item }); }}>Sign out this session</Button> : <Button type="button" variant="outline" size="sm" disabled={!!busySession} isLoading={busySession === item.session_id} onClick={() => { setActionError(null); setPendingAction({ kind: "revoke", session: item }); }}>Revoke session</Button>}
            </li>)}
          </ul>
          {sessions.hasNextPage && <Button type="button" variant="outline" isLoading={sessions.isFetchingNextPage} disabled={sessions.isFetchingNextPage} onClick={() => void sessions.fetchNextPage()}>Load more sessions</Button>}
        </>}
        <div className="border-t axiom-border-soft pt-4"><Button type="button" variant="mutedDanger" disabled={logoutAllMutation.isPending} onClick={() => { setActionError(null); setPendingAction({ kind: "all" }); }}>Sign out all sessions</Button><p className="mt-2 text-xs axiom-text-muted">This signs out every session, including this browser. It does not cancel existing research jobs.</p></div>
      </CardContent>
    </Card>

    <ConfirmationDialog
      open={!!action}
      title={action?.kind === "password" ? "Change password?" : action?.kind === "revoke" ? "Revoke this session?" : action?.kind === "current" ? "Sign out this session?" : "Sign out all sessions?"}
      description={action?.kind === "password" ? "Changing your password signs you out of all existing sessions, including this browser. You will need to sign in again." : action?.kind === "revoke" ? "This session will be revoked. Other sessions will remain active." : action?.kind === "current" ? "This browser will be signed out. Server-side revocation may be reported as unconfirmed if the service is unavailable." : "All existing sessions will be revoked, including this browser. You will need to sign in again. Existing research jobs will not be cancelled."}
      confirmLabel={action?.kind === "password" ? "Change password" : action?.kind === "revoke" ? "Revoke session" : action?.kind === "current" ? "Sign out" : "Sign out all"}
      pendingLabel="Processing…"
      pending={actionPending}
      error={action?.kind === "revoke" ? actionError : null}
      confirmVariant="mutedDanger"
      onCancel={() => { if (!actionPending) { setPendingAction(null); setActionError(null); } }}
      onConfirm={confirmAction}
    />
  </>;
}

function MethodRow({ label, enabled }: { label: string; enabled: boolean }) {
  return <div className="flex items-center justify-between gap-3"><span className="flex items-center gap-2 text-sm axiom-text-primary"><KeyRound className="h-4 w-4 axiom-text-muted" aria-hidden="true" />{label}</span><Badge variant={enabled ? "success" : "default"}>{enabled ? "Configured" : "Not configured"}</Badge></div>;
}

function PasswordInput({ label, value, onChange, visible, onToggle, autoComplete }: { label: string; value: string; onChange: (value: string) => void; visible: boolean; onToggle: () => void; autoComplete: string }) {
  const id = label.toLowerCase().replace(/[^a-z]+/g, "-");
  return <div className="space-y-1"><label htmlFor={id} className="block text-xs font-semibold uppercase tracking-wider axiom-text-secondary">{label}</label><div className="relative"><Input id={id} type={visible ? "text" : "password"} value={value} onChange={(event) => onChange(event.target.value)} autoComplete={autoComplete} maxLength={128} className="pr-12" /><button type="button" onClick={onToggle} className="absolute inset-y-0 right-1 inline-flex w-10 items-center justify-center rounded axiom-text-muted hover:axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus" aria-label={`${visible ? "Hide" : "Show"} ${label.toLowerCase()}`}><span className="sr-only">{visible ? "Hide" : "Show"} password</span>{visible ? <EyeOff className="h-4 w-4" aria-hidden="true" /> : <Eye className="h-4 w-4" aria-hidden="true" />}</button></div></div>;
}
