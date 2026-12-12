"use client";

import React, { useRef, useState } from "react";
import { Bell } from "lucide-react";
import { useNotificationState } from "@/lib/notifications/use-notifications";
import { NotificationPreview } from "@/components/notifications/NotificationPreview";
import { useNotificationDrawer } from "@/components/notifications/NotificationDrawerProvider";

interface NotificationBellProps {
  variant?: "icon" | "sidebar" | "hub";
  collapsed?: boolean;
  className?: string;
}

export function NotificationBell({
  variant = "icon",
  collapsed = false,
  className = "",
}: NotificationBellProps) {
  const drawer = useNotificationDrawer();
  const [fallbackOpen, setFallbackOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const { unreadCount, isError } = useNotificationState();
  const open = drawer ? drawer.open && drawer.activeTrigger === triggerRef.current : fallbackOpen;
  const dialogId = drawer?.drawerId;

  const toggle = () => {
    if (drawer && triggerRef.current) drawer.toggle(triggerRef.current);
    else setFallbackOpen((current) => !current);
  };
  const closeFallback = (restoreFocus = true) => {
    setFallbackOpen(false);
    if (restoreFocus) triggerRef.current?.focus();
  };

  const badgeText =
    unreadCount !== null && unreadCount > 0
      ? unreadCount > 99
        ? "99+"
        : String(unreadCount)
      : null;

  const ariaLabel = isError && unreadCount === null
    ? "Notifications (unavailable)"
    : unreadCount === null
      ? "Notifications"
      : `Notifications (${unreadCount} unread)`;

  const buttonClasses =
    variant === "sidebar"
      ? `group relative flex h-10 w-full items-center gap-3 rounded-lg px-3 text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus ${
          collapsed ? "justify-center" : ""
        } ${
          open
            ? "axiom-bg-active axiom-text-primary"
            : "axiom-text-muted hover:axiom-bg-hover hover:axiom-text-primary"
        }`
      : variant === "hub"
        ? "relative inline-flex h-9 w-9 items-center justify-center rounded-lg bg-white/[0.04] border border-white/[0.08] text-[#9295A3] hover:text-[#F5F5F7] hover:bg-white/[0.08] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#665BFF]/60"
        : "relative inline-flex h-9 w-9 items-center justify-center rounded-lg axiom-bg-elevated border axiom-border axiom-text-muted hover:axiom-text-primary hover:axiom-bg-active transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus";

  const badgeSurfaceClasses =
    variant === "hub"
      ? "bg-[#665BFF] text-white"
      : "axiom-bg-accent axiom-button-foreground";

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        onClick={toggle}
        aria-label={ariaLabel}
        aria-expanded={open}
        aria-haspopup="dialog"
        aria-controls={open ? dialogId : undefined}
        data-testid="notification-bell"
        title={collapsed || variant !== "sidebar" ? ariaLabel : undefined}
        className={`${buttonClasses} ${className}`.trim()}
      >
        <Bell className="h-4 w-4 shrink-0" aria-hidden="true" />
        {variant === "sidebar" && (
          <span className={collapsed ? "sr-only" : "flex-1 text-left"}>Notifications</span>
        )}
        {variant === "sidebar" && !collapsed && badgeText && (
          <span
            data-testid="notification-badge"
            className="shrink-0 rounded-full axiom-bg-accent axiom-button-foreground px-1.5 py-0.5 text-[10px] font-bold leading-none tabular-nums"
          >
            {badgeText}
          </span>
        )}
        {(variant !== "sidebar" || collapsed) && badgeText && (
          <span
            data-testid="notification-badge"
            className={`absolute -top-1 -right-1 inline-flex min-w-[1.125rem] h-[1.125rem] items-center justify-center rounded-full px-1 text-[10px] font-bold leading-none tabular-nums ${badgeSurfaceClasses}`}
          >
            {badgeText}
          </span>
        )}
        {isError && unreadCount === null && (
          <span
            data-testid="notification-error-dot"
            className="absolute top-1.5 right-1.5 h-2 w-2 rounded-full axiom-bg-error border axiom-border-error"
            aria-hidden="true"
          />
        )}
      </button>

      {!drawer && <NotificationPreview
        id="axiom-notification-drawer-fallback"
        open={fallbackOpen}
        triggerRef={triggerRef}
        onClose={closeFallback}
      />}
    </>
  );
}
