"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import {
  Activity,
  BarChart3,
  ChevronLeft,
  ChevronRight,
  Database,
  FlaskConical,
  FolderKanban,
  LayoutDashboard,
  Menu,
  Plus,
  Settings,
  X,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { AccountMenu } from "@/components/layout/AccountMenu";
import { NotificationBell } from "@/components/notifications/NotificationBell";
import { WorkspaceNav } from "@/components/layout/WorkspaceNav";
import { useAuthStore } from "@/lib/auth-store";
import { authApi } from "@/lib/api/auth";
import { broadcastAuthSync } from "@/lib/auth-sync";
import { clearAccountClientState, queryClient, workspaceKeys } from "@/lib/query-client";
import { projectsApi } from "@/lib/api/projects";
import { isWorkspaceNavigationItemActive } from "@/lib/workspace-navigation";
import type { EffectiveTheme } from "@/components/providers/AxiomThemeProvider";

interface SidebarProps {
  workspaceId: string;
  collapsed: boolean;
  onCollapsedChange: (collapsed: boolean) => void;
  mobileOpen: boolean;
  onMobileOpenChange: (open: boolean) => void;
  resolvedTheme: EffectiveTheme;
}

interface SidebarItem {
  label: string;
  href: string;
  icon: LucideIcon;
  exact?: boolean;
  subtree?: boolean;
  badge?: string;
  hash?: string;
  exclude?: string[];
}

export function Sidebar({
  workspaceId,
  collapsed,
  onCollapsedChange,
  mobileOpen,
  onMobileOpenChange,
  resolvedTheme,
}: SidebarProps) {
  const router = useRouter();
  const pathname = usePathname();
  const [hash, setHash] = useState("");
  const user = useAuthStore((s) => s.user);
  const clearSession = useAuthStore((s) => s.clearSession);
  const mobileTriggerRef = useRef<HTMLButtonElement>(null);
  const drawerRef = useRef<HTMLDivElement>(null);
  const closeButtonRef = useRef<HTMLButtonElement>(null);
  const compact = collapsed && !mobileOpen;

  const { data: projects } = useQuery({
    queryKey: workspaceKeys.projects(workspaceId),
    queryFn: () => projectsApi.listProjects(workspaceId),
    enabled: !!workspaceId,
  });

  useEffect(() => {
    const updateHash = () => setHash(window.location.hash);
    updateHash();
    window.addEventListener("hashchange", updateHash);
    window.addEventListener("popstate", updateHash);
    return () => {
      window.removeEventListener("hashchange", updateHash);
      window.removeEventListener("popstate", updateHash);
    };
  }, [pathname]);

  useEffect(() => {
    onMobileOpenChange(false);
  }, [pathname, onMobileOpenChange]);

  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const desktop = window.matchMedia("(min-width: 768px)");
    const closeOnDesktop = (event: MediaQueryListEvent) => {
      if (event.matches) onMobileOpenChange(false);
    };
    desktop.addEventListener("change", closeOnDesktop);
    return () => desktop.removeEventListener("change", closeOnDesktop);
  }, [onMobileOpenChange]);

  useEffect(() => {
    if (!mobileOpen) return;

    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    closeButtonRef.current?.focus();

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onMobileOpenChange(false);
        return;
      }
      if (event.key !== "Tab" || !drawerRef.current) return;

      const focusable = Array.from(
        drawerRef.current.querySelectorAll<HTMLElement>(
          'a[href], button:not(:disabled), select:not(:disabled), [tabindex]:not([tabindex="-1"])'
        )
      ).filter((element) => !element.closest('[hidden], [inert], [aria-hidden="true"]'));
      if (focusable.length === 0) return;

      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.body.style.overflow = previousOverflow;
      const isMobileViewport = typeof window.matchMedia !== "function" || window.matchMedia("(max-width: 767px)").matches;
      if (
        pathname === window.location.pathname &&
        isMobileViewport &&
        mobileTriggerRef.current?.isConnected
      ) {
        mobileTriggerRef.current.focus();
      }
    };
  }, [mobileOpen, onMobileOpenChange, pathname]);

  const handleLogout = useCallback(async () => {
    try {
      await authApi.logout();
    } catch {
      // Local sign-out still completes; the BFF may report server revocation as uncertain.
    } finally {
      clearSession();
      clearAccountClientState(queryClient);
      broadcastAuthSync("LOGOUT_REQUESTED");
      router.push("/login");
    }
  }, [clearSession, router]);

  const basePath = `/w/${workspaceId}`;
  const isOverviewRoute = pathname === basePath || pathname === `${basePath}/`;
  const navGroups: { label: string; items: SidebarItem[] }[] = [
    {
      label: "Workspace",
      items: [
        { label: "Overview", href: basePath, icon: LayoutDashboard, exact: true },
        {
          label: "Research Projects",
          href: `${basePath}/projects`,
          icon: FolderKanban,
          subtree: true,
          badge: Array.isArray(projects) ? String(projects.length) : undefined,
        },
        {
          label: "All Research",
          href: `${basePath}/research`,
          icon: FlaskConical,
          subtree: true,
          exclude: [`${basePath}/research/new`],
        },
        {
          label: "Knowledge Base",
          href: `${basePath}/knowledge`,
          icon: Database,
          subtree: true,
          badge: "Beta",
        },
      ],
    },
    {
      label: "Insights",
      items: [
        { label: "Activity", href: `${basePath}/activity`, icon: Activity, subtree: true },
        { label: "Analytics", href: `${basePath}/analytics`, icon: BarChart3, subtree: true },
      ],
    },
  ];

  const NavContent = (
    <div className="flex h-full flex-col justify-between axiom-bg-sidebar axiom-text-muted select-none">
      <div className="space-y-3 p-3">
        <div className="flex h-10 items-center justify-between border-b axiom-border-soft pb-2">
          <Link
            href={basePath}
            aria-label="AXIOM Overview"
            title={compact ? "AXIOM Overview" : undefined}
            className="flex min-w-0 items-center gap-2.5 group transition-colors"
          >
            <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md axiom-bg-elevated border axiom-border axiom-text-primary group-hover:axiom-border-interactive transition-colors">
              <svg
                width="16"
                height="16"
                viewBox="0 0 24 24"
                fill="none"
                xmlns="http://www.w3.org/2000/svg"
                className="stroke-current"
                strokeWidth="2.2"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                <path d="M12 3L3 20h4.5l2-4h5l2 4H21L12 3z" />
                <path d="M10 14h4" />
              </svg>
            </div>
            {!compact && (
              <span className="min-w-0">
                <span className="block text-xs font-bold tracking-widest axiom-text-primary leading-none font-mono">AXIOM</span>
                <span className="mt-0.5 block truncate text-[9px] font-mono axiom-text-muted tracking-widest uppercase">Intelligence</span>
              </span>
            )}
          </Link>

          <button
            ref={closeButtonRef}
            type="button"
            onClick={() => onMobileOpenChange(false)}
            className="md:hidden inline-flex h-10 w-10 items-center justify-center rounded-md axiom-text-muted hover:axiom-text-primary hover:axiom-bg-active focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"
            aria-label="Close navigation menu"
          >
            <X className="h-5 w-5" aria-hidden="true" />
          </button>
          <button
            type="button"
            onClick={() => onCollapsedChange(!collapsed)}
            className="hidden md:inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-md axiom-text-muted hover:axiom-text-primary hover:axiom-bg-active focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          >
            {collapsed ? <ChevronRight className="h-4 w-4" /> : <ChevronLeft className="h-4 w-4" />}
          </button>
        </div>

        <div className="space-y-2">
          <div className={`text-[10px] font-medium uppercase tracking-wider axiom-text-muted ${compact ? "sr-only" : "px-1"}`}>
            Active Workspace
          </div>
          <WorkspaceNav collapsed={compact} />
        </div>

        <Link
          href={`${basePath}/research/new`}
          aria-label="New Research"
          title={compact ? "New Research" : undefined}
          className={`flex h-10 items-center justify-center gap-2 rounded-lg axiom-bg-accent axiom-button-foreground hover:axiom-bg-button-hover active:axiom-bg-button-pressed text-sm font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus ${compact ? "w-10" : "w-full px-3"}`}
        >
          <Plus className="h-4 w-4 shrink-0" aria-hidden="true" />
          {!compact && <span>New Research</span>}
        </Link>

        <nav className="space-y-3 pt-1" aria-label="Workspace navigation">
          {navGroups.map((group) => (
            <section key={group.label} className="space-y-1">
              <h2 className={`px-1 text-[10px] font-medium uppercase tracking-wider axiom-text-muted ${compact ? "sr-only" : ""}`}>
                {group.label}
              </h2>
              {group.items.map((item) => {
                const Icon = item.icon;
                const isActive = isWorkspaceNavigationItemActive({
                  pathname,
                  hash,
                  href: item.href,
                  exact: "exact" in item ? item.exact : false,
                  subtree: "subtree" in item ? item.subtree : false,
                  expectedHash: item.hash,
                  excludedPaths: item.exclude,
                });

                return (
                  <Link
                    key={item.label}
                    href={item.href}
                    onClick={() => onMobileOpenChange(false)}
                    aria-label={item.label}
                    aria-current={isActive ? "page" : undefined}
                  title={compact ? item.label : undefined}
                    className={`group relative flex h-10 items-center gap-3 rounded-lg px-3 text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus ${compact ? "justify-center" : ""} ${
                      isActive
                        ? "axiom-bg-active axiom-text-primary"
                        : "axiom-text-muted hover:axiom-bg-hover hover:axiom-text-primary"
                    }`}
                  >
                    <Icon className={`h-4 w-4 shrink-0 ${isActive ? "axiom-text-primary" : "axiom-text-muted group-hover:axiom-text-primary"}`} aria-hidden="true" />
                    <span className={compact ? "sr-only" : "min-w-0 flex-1 truncate"}>{item.label}</span>
                    {!compact && item.badge && (
                      <span className="shrink-0 rounded border axiom-border-soft axiom-bg-secondary px-1.5 py-0.5 text-[10px] font-mono axiom-text-muted">
                        {item.badge}
                      </span>
                    )}
                    {isActive && <span className="sr-only">Current page</span>}
                  </Link>
                );
              })}
            </section>
          ))}
        </nav>

        <section className="space-y-1">
          <h2 className={`px-1 text-[10px] font-medium uppercase tracking-wider axiom-text-muted ${compact ? "sr-only" : ""}`}>
            Account
          </h2>
          {!isOverviewRoute && (
            <NotificationBell variant="sidebar" collapsed={compact} />
          )}
          {(() => {
            const settingsActive = isWorkspaceNavigationItemActive({
              pathname,
              hash,
              href: `${basePath}/settings`,
              subtree: true,
            });
            return (
              <Link
                href={`${basePath}/settings`}
                onClick={() => onMobileOpenChange(false)}
                aria-label="Settings"
                aria-current={settingsActive ? "page" : undefined}
                title={compact ? "Settings" : undefined}
                className={`group flex h-10 w-full items-center gap-3 rounded-lg px-3 text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus ${compact ? "justify-center" : ""} ${settingsActive ? "axiom-bg-active axiom-text-primary" : "axiom-text-muted hover:axiom-bg-hover hover:axiom-text-primary"}`}
              >
                <Settings className={`h-4 w-4 shrink-0 ${settingsActive ? "axiom-text-primary" : "axiom-text-muted group-hover:axiom-text-primary"}`} aria-hidden="true" />
                <span className={compact ? "sr-only" : "flex-1 text-left"}>Settings</span>
              </Link>
            );
          })()}
        </section>
      </div>

      <div className="min-h-16 border-t axiom-border-soft axiom-bg-sidebar p-2">
        <AccountMenu collapsed={compact} user={user} onSignOut={handleLogout} />
      </div>
    </div>
  );

  return (
    <div className="contents axiom-design-scope" data-axiom-theme={resolvedTheme}>
      <header
        className="fixed left-0 right-0 top-0 z-30 flex h-16 items-center justify-between border-b axiom-border-soft axiom-bg-header px-4 md:hidden"
        aria-label="Workspace header"
        aria-hidden={mobileOpen || undefined}
        inert={mobileOpen}
      >
        <div className="flex items-center gap-2.5">
          <button
            ref={mobileTriggerRef}
            type="button"
            onClick={() => onMobileOpenChange(true)}
            className="inline-flex h-11 w-11 items-center justify-center rounded-lg border axiom-border axiom-bg-elevated axiom-text-muted hover:axiom-text-primary hover:axiom-bg-active focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"
            aria-label="Open navigation menu"
            aria-expanded={mobileOpen}
            aria-controls="workspace-mobile-navigation"
          >
            <Menu className="h-5 w-5" aria-hidden="true" />
          </button>
          <span className="font-mono text-xs font-bold tracking-wider axiom-text-primary">AXIOM</span>
        </div>
        <div className="flex items-center gap-2">
          <div className="w-[min(11.5rem,46vw)]">
            <WorkspaceNav />
          </div>
          <NotificationBell />
        </div>
      </header>

      {mobileOpen && (
        <button
          type="button"
          className="fixed inset-0 z-40 axiom-overlay md:hidden"
          onClick={() => onMobileOpenChange(false)}
          aria-label="Close navigation menu"
          tabIndex={-1}
        />
      )}

      <div
        id="workspace-mobile-navigation"
        ref={drawerRef}
        role="dialog"
        aria-modal={mobileOpen ? "true" : undefined}
        aria-label="Workspace navigation"
        aria-hidden={!mobileOpen || undefined}
        hidden={!mobileOpen}
        className={`fixed inset-y-0 left-0 z-50 w-[min(18rem,calc(100vw-2rem))] transform axiom-bg-sidebar md:hidden motion-reduce:transition-none ${mobileOpen ? "translate-x-0 transition-transform duration-200 ease-out" : "-translate-x-full"}`}
      >
        {NavContent}
      </div>

      <aside
        className="fixed inset-y-0 left-0 z-20 hidden flex-col border-r axiom-border-soft axiom-bg-sidebar transition-[width] duration-200 ease-out md:flex motion-reduce:transition-none"
        style={{ width: "var(--workspace-sidebar-width)" }}
        aria-label="Workspace sidebar"
      >
        {NavContent}
      </aside>
    </div>
  );
}
