"use client";

import { useEffect, useState } from "react";
import { Monitor, Moon, Sun } from "lucide-react";
import { useAxiomTheme, type AppearancePreference } from "@/components/providers/AxiomThemeProvider";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/Card";
import { Input } from "@/components/ui/Input";
import { Spinner } from "@/components/ui/Spinner";
import { ApiError } from "@/types/api";
import { useUserPreferences } from "@/lib/preferences/use-user-preferences";

const appearanceOptions: { value: AppearancePreference; label: string; Icon: typeof Sun; description: string }[] = [
  { value: "light", label: "Light", Icon: Sun, description: "Use AXIOM's light appearance." },
  { value: "dark", label: "Dark", Icon: Moon, description: "Use AXIOM's dark appearance." },
  { value: "system", label: "System", Icon: Monitor, description: "Follow your device appearance." },
];

function preferenceError(error: unknown): string {
  if (error instanceof ApiError && (error.status === 401 || error.status === 403)) return "Your session is no longer authorized. Sign in again.";
  if (error instanceof ApiError && error.status >= 400 && error.status < 500) return "The preference was rejected. Check the values and try again.";
  return "Preferences could not be confirmed. Retry when the service is available.";
}

export function AppearanceSettings() {
  const { preference, resolvedTheme, setPreference, resetAppearance, migrateLocalPreference, legacyPreference, saveState, saveError, preferencesLoaded, preferencesFailed, isSaving } = useAxiomTheme();
  const preferences = useUserPreferences();
  return <div className="space-y-5">
    <Card>
      <CardHeader><CardTitle>Appearance</CardTitle><CardDescription>Choose how AXIOM looks across your signed-in devices.</CardDescription></CardHeader>
      <CardContent className="space-y-4">
        {!preferencesLoaded && !preferencesFailed && <p role="status" className="flex items-center gap-2 text-sm axiom-text-muted"><Spinner size="sm" />Loading account appearance…</p>}
        {preferencesFailed && !preferencesLoaded && <Alert variant="warning" title="Saved appearance unavailable">{preferenceError(preferences.error)} The current appearance is a device-local fallback and was not saved.</Alert>}
        {preferencesFailed && preferencesLoaded && <p role="status" className="text-xs axiom-text-muted">Refresh failed; the last successfully loaded account preference remains in use.</p>}
        <div role="group" aria-label="Appearance preference" className="grid gap-3 sm:grid-cols-3">
          {appearanceOptions.map(({ value, label, Icon, description }) => (
            <button key={value} type="button" disabled={!preferencesLoaded || isSaving}
              aria-pressed={preference === value} onClick={() => void setPreference(value)}
              className={`min-h-28 rounded-lg border p-4 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus disabled:cursor-not-allowed disabled:opacity-60 ${preference === value ? "axiom-border-interactive axiom-bg-active" : "axiom-border axiom-bg-secondary hover:axiom-bg-hover"}`}>
              <span className="flex items-center justify-between"><Icon className="h-5 w-5 axiom-text-secondary" aria-hidden="true" /><span className="text-xs axiom-text-muted">{preference === value ? "Selected" : ""}</span></span>
              <span className="mt-3 block text-sm font-medium axiom-text-primary">{label}</span>
              <span className="mt-1 block text-xs axiom-text-muted">{description}</span>
            </button>
          ))}
        </div>
        <p className="text-xs axiom-text-muted">Selected: {preference}. Current device appearance: {resolvedTheme}.</p>
        {isSaving && <p role="status" aria-live="polite" className="text-sm axiom-text-muted">Saving appearance preference…</p>}
        {saveState === "saved" && <p role="status" aria-live="polite" className="text-sm axiom-text-success">Appearance preference saved to your account.</p>}
        {saveError && <Alert variant="danger" title={saveState === "uncertain" ? "Save outcome unclear" : "Appearance not saved"}>{saveError}</Alert>}
        {legacyPreference && preferences.data?.is_persisted === false && <Alert variant="info" title="A device preference is available">This browser has a saved {legacyPreference} appearance, while your account has no saved preference. You can explicitly migrate it to your account.</Alert>}
        {legacyPreference && preferences.data?.is_persisted === false && <Button type="button" variant="outline" disabled={isSaving} onClick={() => void migrateLocalPreference()}>Use this device’s saved appearance</Button>}
        {preferences.data && <Button type="button" variant="neutralSecondary" disabled={isSaving || (preference === "system" && preferences.data.theme_preference === "system")} onClick={() => void resetAppearance()}>Reset appearance to System</Button>}
      </CardContent>
    </Card>
  </div>;
}

export function ResearchPreferencesSettings() {
  const preferences = useUserPreferences();
  const [searchResults, setSearchResults] = useState("10");
  const [perspectiveCount, setPerspectiveCount] = useState("3");
  const [touched, setTouched] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  useEffect(() => {
    if (!preferences.data || touched) return;
    setSearchResults(String(preferences.data.max_search_results));
    setPerspectiveCount(String(preferences.data.max_perspective_count));
  }, [preferences.data, touched]);

  const saved = preferences.data;
  const dirty = Boolean(saved && (searchResults !== String(saved.max_search_results) || perspectiveCount !== String(saved.max_perspective_count)));
  const saving = preferences.isSaving;
  const discard = () => {
    if (!saved) return;
    setSearchResults(String(saved.max_search_results)); setPerspectiveCount(String(saved.max_perspective_count)); setTouched(false); setError(null); setMessage(null);
  };
  const validateInteger = (value: string, min: number, max: number, label: string): number | null => {
    if (!/^\d+$/.test(value)) { setError(`${label} must be a whole number.`); return null; }
    const parsed = Number(value);
    if (parsed < min || parsed > max) { setError(`${label} must be between ${min} and ${max}.`); return null; }
    return parsed;
  };
  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!saved || saving || !dirty) return;
    setError(null); setMessage(null);
    const search = validateInteger(searchResults, 3, 30, "Maximum search results");
    if (search === null) return;
    const perspectives = validateInteger(perspectiveCount, 1, 8, "Maximum perspectives");
    if (perspectives === null) return;
    const changes: { max_search_results?: number; max_perspective_count?: number } = {};
    if (search !== saved.max_search_results) changes.max_search_results = search;
    if (perspectives !== saved.max_perspective_count) changes.max_perspective_count = perspectives;
    try {
      const result = await preferences.update(changes);
      setSearchResults(String(result.max_search_results)); setPerspectiveCount(String(result.max_perspective_count)); setTouched(false); setMessage("Research preferences saved.");
    } catch (reason) {
      const reconciled = await preferences.refetch();
      if (reconciled.data && reconciled.data.max_search_results === search && reconciled.data.max_perspective_count === perspectives) {
        setSearchResults(String(reconciled.data.max_search_results)); setPerspectiveCount(String(reconciled.data.max_perspective_count)); setTouched(false); setError(null); setMessage("Preferences were confirmed from your account after reconnecting.");
      } else setError(preferenceError(reason));
    }
  };
  const reset = async () => {
    if (saving) return;
    setError(null); setMessage(null);
    try {
      const result = await preferences.reset("research");
      setSearchResults(String(result.max_search_results)); setPerspectiveCount(String(result.max_perspective_count)); setTouched(false); setMessage("Research preferences reset to defaults.");
    } catch (reason) {
      const reconciled = await preferences.refetch();
      if (reconciled.data?.is_persisted && reconciled.data.max_search_results === 10 && reconciled.data.max_perspective_count === 3) {
        setSearchResults("10"); setPerspectiveCount("3"); setTouched(false); setError(null); setMessage("Research defaults were confirmed from your account after reconnecting.");
      } else setError(preferenceError(reason));
    }
  };

  if (preferences.isLoading && !saved) return <div role="status" className="flex items-center gap-2 py-8 axiom-text-muted"><Spinner size="sm" />Loading research preferences…</div>;
  if (!saved) return <Alert variant="danger" title="Research preferences unavailable">{preferenceError(preferences.error)} <button type="button" className="ml-2 underline" onClick={() => void preferences.refetch()}>Retry</button></Alert>;

  return <Card>
    <CardHeader><CardTitle>Research preferences</CardTitle><CardDescription>Defaults for new inquiries. You can adjust them for each inquiry before submitting.</CardDescription></CardHeader>
    <CardContent>
      <form className="space-y-5" noValidate onSubmit={save}>
        {preferences.isError && <p role="status" className="text-xs axiom-text-muted">Refresh failed; showing the last successfully loaded values.</p>}
        <div className="rounded-md border axiom-border-soft axiom-bg-secondary p-3"><p className="text-xs font-medium axiom-text-muted">RESEARCH ENGINE</p><p className="mt-1 text-sm font-medium axiom-text-primary">AXIOM Native</p><p className="mt-1 text-xs axiom-text-muted">The supported research engine is fixed.</p></div>
        <Input type="number" inputMode="numeric" label="Maximum search results" min={3} max={30} step={1} value={searchResults} disabled={saving} aria-describedby={`max-search-range${error ? " research-preference-error" : ""}`} aria-invalid={!!error} onChange={(event) => { setSearchResults(event.target.value); setTouched(true); setMessage(null); }} />
        <p id="max-search-range" className="-mt-4 text-xs axiom-text-muted">Whole numbers from 3 to 30.</p>
        <Input type="number" inputMode="numeric" label="Maximum perspectives" min={1} max={8} step={1} value={perspectiveCount} disabled={saving} aria-describedby={`max-perspective-range${error ? " research-preference-error" : ""}`} aria-invalid={!!error} onChange={(event) => { setPerspectiveCount(event.target.value); setTouched(true); setMessage(null); }} />
        <p id="max-perspective-range" className="-mt-4 text-xs axiom-text-muted">Whole numbers from 1 to 8.</p>
        {error && <p id="research-preference-error" role="alert" className="text-sm axiom-text-error">{error}</p>}
        {message && <p role="status" aria-live="polite" className="text-sm axiom-text-success">{message}</p>}
        {saving && <p role="status" aria-live="polite" className="text-sm axiom-text-muted">Saving research preferences…</p>}
        <div className="flex flex-wrap gap-2"><Button type="submit" isLoading={saving} disabled={!dirty || saving}>Save preferences</Button><Button type="button" variant="neutralSecondary" disabled={!dirty || saving} onClick={discard}>Discard changes</Button><Button type="button" variant="outline" disabled={saving} onClick={() => void reset()}>Reset research defaults</Button></div>
      </form>
    </CardContent>
  </Card>;
}
