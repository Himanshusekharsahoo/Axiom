"use client";

import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { useAuthStore } from "@/lib/auth-store";
import { useUserPreferences } from "@/lib/preferences/use-user-preferences";

export type AppearancePreference = "light" | "dark" | "system";
export type EffectiveTheme = "light" | "dark";
type SaveState = "idle" | "saving" | "saved" | "error" | "uncertain";

interface AxiomThemeContextValue {
  preference: AppearancePreference;
  resolvedTheme: EffectiveTheme;
  setPreference: (preference: AppearancePreference) => Promise<boolean>;
  resetAppearance: () => Promise<boolean>;
  migrateLocalPreference: () => Promise<boolean>;
  legacyPreference: AppearancePreference | null;
  saveState: SaveState;
  saveError: string | null;
  preferencesLoaded: boolean;
  preferencesFailed: boolean;
  isSaving: boolean;
}

const AxiomThemeContext = createContext<AxiomThemeContextValue | null>(null);
export const APPEARANCE_STORAGE_PREFIX = "axiom:appearance:v1:";
const isAppearancePreference = (value: unknown): value is AppearancePreference => value === "light" || value === "dark" || value === "system";
function storageKey(userId: string) { return `${APPEARANCE_STORAGE_PREFIX}${encodeURIComponent(userId)}`; }

function readLocalPreference(userId: string): AppearancePreference {
  try {
    const value = window.localStorage.getItem(storageKey(userId));
    return isAppearancePreference(value) ? value : "system";
  } catch { return "system"; }
}

function writeLocalPreference(userId: string, preference: AppearancePreference) {
  try { window.localStorage.setItem(storageKey(userId), preference); } catch { /* Local cache is optional. */ }
}

function readExplicitLocalPreference(userId: string): AppearancePreference | null {
  try {
    const value = window.localStorage.getItem(storageKey(userId));
    return isAppearancePreference(value) ? value : null;
  } catch { return null; }
}

export function AxiomThemeProvider({ children }: { children: React.ReactNode }) {
  const userId = useAuthStore((state) => state.user?.id ?? null);
  const preferences = useUserPreferences();
  const [stored, setStored] = useState<{ userId: string | null; preference: AppearancePreference }>({ userId: null, preference: "system" });
  const [systemTheme, setSystemTheme] = useState<EffectiveTheme>("dark");
  const [legacy, setLegacy] = useState<{ userId: string; preference: AppearancePreference } | null>(null);
  const [saveState, setSaveState] = useState<SaveState>("idle");
  const [saveError, setSaveError] = useState<string | null>(null);
  const saving = useRef(false);
  const confirmed = useRef<{ userId: string; preference: AppearancePreference } | null>(null);

  useEffect(() => {
    let media: MediaQueryList | null = null;
    try { if (typeof window.matchMedia === "function") media = window.matchMedia("(prefers-color-scheme: light)"); } catch { /* Keep safe default. */ }
    if (!media) return;
    const update = () => setSystemTheme(media?.matches ? "light" : "dark");
    update();
    if (typeof media.addEventListener === "function") { media.addEventListener("change", update); return () => media?.removeEventListener("change", update); }
    if (typeof media.addListener === "function") { media.addListener(update); return () => media?.removeListener(update); }
  }, []);

  useEffect(() => {
    if (!userId) {
      setStored({ userId: null, preference: "system" }); setLegacy(null); confirmed.current = null; setSaveState("idle"); setSaveError(null);
      return;
    }
    setStored({ userId, preference: readLocalPreference(userId) });
    setLegacy(null); confirmed.current = null; setSaveState("idle"); setSaveError(null);
    const key = storageKey(userId);
    const onStorage = (event: StorageEvent) => {
      if (event.storageArea !== window.localStorage || (event.key !== key && event.key !== null)) return;
      // Local storage is a cache signal only; the account-scoped server value remains authoritative.
      void preferences.refetch();
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, [preferences.refetch, userId]);

  useEffect(() => {
    if (!userId || !preferences.data) return;
    const serverPreference = preferences.data.theme_preference;
    confirmed.current = { userId, preference: serverPreference };
    if (preferences.data.is_persisted) {
      setLegacy(null);
      setStored({ userId, preference: serverPreference });
      writeLocalPreference(userId, serverPreference);
      return;
    }
    const candidate = readExplicitLocalPreference(userId);
    setLegacy(candidate ? { userId, preference: candidate } : null);
    setStored({ userId, preference: serverPreference });
  }, [userId, preferences.data]);

  const preference = stored.userId === userId && userId ? stored.preference : "system";
  const resolvedTheme = preference === "system" ? systemTheme : preference;

  const save = useCallback(async (next: AppearancePreference, reset = false): Promise<boolean> => {
    if (!userId || !preferences.data || saving.current) return false;
    saving.current = true;
    const targetUserId = userId;
    const previous = confirmed.current?.userId === targetUserId ? confirmed.current.preference : preferences.data.theme_preference;
    setSaveState("saving"); setSaveError(null);
    setStored({ userId: targetUserId, preference: next });
    try {
      const response = reset ? await preferences.reset("appearance") : await preferences.update({ theme_preference: next });
      if (useAuthStore.getState().user?.id !== targetUserId) return false;
      confirmed.current = { userId: targetUserId, preference: response.theme_preference };
      setStored({ userId: targetUserId, preference: response.theme_preference });
      writeLocalPreference(targetUserId, response.theme_preference);
      setLegacy(null); setSaveState("saved");
      return true;
    } catch (error) {
      if (useAuthStore.getState().user?.id !== targetUserId) return false;
      const status = (error as { status?: number })?.status;
      const uncertain = status === undefined || status === 0 || status >= 500;
      if (confirmed.current?.userId === targetUserId) setStored({ userId: targetUserId, preference: previous });
      setSaveState(uncertain ? "uncertain" : "error");
      setSaveError(uncertain ? "The save could not be confirmed. This preview is local to this tab; refresh preferences before trying again." : "The appearance preference was not saved.");
      const reconciled = await preferences.refetch();
      if (useAuthStore.getState().user?.id === targetUserId && reconciled.data) {
        confirmed.current = { userId: targetUserId, preference: reconciled.data.theme_preference };
        setStored({ userId: targetUserId, preference: reconciled.data.theme_preference });
        if (reconciled.data.is_persisted) writeLocalPreference(targetUserId, reconciled.data.theme_preference);
        if (reconciled.data.theme_preference === next && (!reset || reconciled.data.is_persisted)) { setSaveState("saved"); setSaveError(null); }
      }
      return false;
    } finally {
      saving.current = false;
    }
  }, [preferences.data, preferences.reset, preferences.update, preferences.refetch, userId]);

  const setPreference = useCallback((next: AppearancePreference) => isAppearancePreference(next) ? save(next) : Promise.resolve(false), [save]);
  const resetAppearance = useCallback(() => save("system", true), [save]);
  const migrateLocalPreference = useCallback(() => {
    if (!legacy || legacy.userId !== userId || preferences.data?.is_persisted) return Promise.resolve(false);
    return save(legacy.preference);
  }, [legacy, preferences.data?.is_persisted, save, userId]);

  const value = useMemo(() => ({
    preference, resolvedTheme, setPreference, resetAppearance, migrateLocalPreference,
    legacyPreference: legacy?.userId === userId ? legacy.preference : null,
    saveState, saveError, preferencesLoaded: Boolean(preferences.data), preferencesFailed: preferences.isError,
    isSaving: saveState === "saving",
  }), [preference, resolvedTheme, setPreference, resetAppearance, migrateLocalPreference, legacy, userId, saveState, saveError, preferences.data, preferences.isError]);
  return <AxiomThemeContext.Provider value={value}>{children}</AxiomThemeContext.Provider>;
}

export function useAxiomTheme() {
  const value = useContext(AxiomThemeContext);
  if (!value) throw new Error("useAxiomTheme must be used within AxiomThemeProvider");
  return value;
}
