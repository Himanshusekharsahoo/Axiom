"use client";

import React, { useEffect, useId, useRef, useState } from "react";
import { ChevronDown, Monitor, Moon, Sun, UserRound } from "lucide-react";
import { useAxiomTheme, type AppearancePreference } from "@/components/providers/AxiomThemeProvider";
import type { User } from "@/types/auth";

interface AccountMenuProps {
  collapsed: boolean;
  user: User | null;
  onSignOut: () => void;
}

const appearanceOptions: { value: AppearancePreference; label: string; Icon: typeof Sun }[] = [
  { value: "light", label: "Light", Icon: Sun },
  { value: "dark", label: "Dark", Icon: Moon },
  { value: "system", label: "System", Icon: Monitor },
];

function getInitials(name: string): string {
  const words = name.trim().split(/\s+/).filter(Boolean);
  if (words.length > 1) return `${words[0][0]}${words[words.length - 1][0]}`.toUpperCase();
  return (words[0] || "A").slice(0, 2).toUpperCase();
}

export function AccountMenu({ collapsed, user, onSignOut }: AccountMenuProps) {
  const { preference, setPreference, isSaving, preferencesLoaded, saveError } = useAxiomTheme();
  const [open, setOpen] = useState(false);
  const menuId = useId();
  const triggerRef = useRef<HTMLButtonElement>(null);
  const firstActionRef = useRef<HTMLButtonElement>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const name = user?.full_name?.trim() || user?.email || "Researcher";

  useEffect(() => {
    if (!open) return;
    firstActionRef.current?.focus();

    const onPointerDown = (event: PointerEvent) => {
      if (event.target instanceof Node && !rootRef.current?.contains(event.target)) {
        setOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        setOpen(false);
        triggerRef.current?.focus();
      }
    };

    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  const handleBlur = (event: React.FocusEvent<HTMLDivElement>) => {
    const nextTarget = event.relatedTarget;
    if (!(nextTarget instanceof Node) || !event.currentTarget.contains(nextTarget)) {
      setOpen(false);
    }
  };

  return (
    <div ref={rootRef} className="relative" onBlur={handleBlur}>
      <button
        ref={triggerRef}
        type="button"
        onClick={() => setOpen((current) => !current)}
        className={`flex h-12 w-full items-center gap-2 rounded-lg px-2 text-left axiom-text-primary hover:axiom-bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus ${collapsed ? "justify-center" : ""}`}
        aria-label={`Open account menu for ${name}`}
        aria-expanded={open}
        aria-controls={menuId}
        title={collapsed ? name : undefined}
      >
        <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full border axiom-border axiom-bg-elevated axiom-text-secondary" aria-hidden="true">
          {user?.full_name ? getInitials(user.full_name) : <UserRound className="h-4 w-4" />}
        </span>
        {!collapsed && (
          <span className="min-w-0 flex-1">
            <span className="block truncate text-sm font-medium">{name}</span>
            {user?.email && <span className="block truncate text-xs axiom-text-muted">{user.email}</span>}
          </span>
        )}
        {!collapsed && <ChevronDown className={`h-4 w-4 shrink-0 axiom-text-muted transition-transform motion-reduce:transition-none ${open ? "rotate-180" : ""}`} aria-hidden="true" />}
      </button>

      <div
        id={menuId}
        hidden={!open}
        aria-label="Account options"
        className="absolute bottom-[calc(100%+0.5rem)] left-0 z-[60] w-[min(18rem,calc(100vw-1.5rem))] max-h-[calc(100dvh-5rem)] overflow-y-auto rounded-xl border axiom-border axiom-bg-elevated p-3 shadow-xl"
      >
        <div className="mb-3 border-b axiom-border-soft pb-3">
          <p className="truncate text-sm font-semibold axiom-text-primary">{name}</p>
          {user?.email && <p className="mt-1 truncate text-xs axiom-text-muted">{user.email}</p>}
          {user?.role && <p className="mt-1 truncate text-xs axiom-text-muted">{user.role}</p>}
        </div>

        <div className="space-y-2" role="group" aria-label="Appearance">
          <p className="px-1 text-xs font-medium axiom-text-secondary">Appearance</p>
          {appearanceOptions.map(({ value, label, Icon }, index) => (
            <button
              key={value}
              ref={index === 0 ? firstActionRef : undefined}
              type="button"
              disabled={!preferencesLoaded || isSaving}
              onClick={() => setPreference(value)}
              aria-pressed={preference === value}
              className={`flex h-10 w-full items-center gap-2 rounded-md px-2 text-sm transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus ${preference === value ? "axiom-bg-active axiom-text-primary" : "axiom-text-secondary hover:axiom-bg-hover hover:axiom-text-primary"}`}
            >
              <Icon className="h-4 w-4" aria-hidden="true" />
              <span className="flex-1 text-left">{label}</span>
              {preference === value && <span className="text-xs">Selected</span>}
            </button>
          ))}
          {saveError && <p role="status" aria-live="polite" className="px-1 text-xs axiom-text-error">{saveError}</p>}
        </div>

        <div className="mt-3 border-t axiom-border-soft pt-3">
          <button
            type="button"
            onClick={onSignOut}
            className="flex h-10 w-full items-center rounded-md px-2 text-sm axiom-text-secondary hover:axiom-bg-hover hover:axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"
          >
            Sign out
          </button>
        </div>
      </div>
    </div>
  );
}
