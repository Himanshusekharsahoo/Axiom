"use client";

import React, { useEffect, useRef, useState, type KeyboardEvent, type RefObject } from "react";
import { createPortal } from "react-dom";
import Link from "next/link";
import { CheckCheck, RefreshCw, X } from "lucide-react";
import { useAxiomTheme } from "@/components/providers/AxiomThemeProvider";
import { usePortalThemeScope } from "@/lib/use-portal-theme-scope";
import {
  isNotificationAuthError,
  isNotificationContextUnavailableError,
  useNotificationMutations,
  useNotificationPreviewListing,
  useNotificationState,
} from "@/lib/notifications/use-notifications";
import { NotificationItem } from "@/components/notifications/NotificationItem";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import type {
  NotificationItem as NotificationRecord,
  NotificationReadStatusFilter,
} from "@/types/notifications";

interface NotificationPreviewProps {
  id: string;
  open: boolean;
  triggerRef: RefObject<HTMLElement | null>;
  onClose: (restoreFocus?: boolean) => void;
}

export function NotificationPreview({
  id,
  open,
  triggerRef,
  onClose,
}: NotificationPreviewProps) {
  const { resolvedTheme } = useAxiomTheme();
  const themeScope = usePortalThemeScope(open, triggerRef);
  const panelRef = useRef<HTMLDivElement>(null);
  const closeButtonRef = useRef<HTMLButtonElement>(null);
  const [readFilter, setReadFilter] = useState<Extract<NotificationReadStatusFilter, "all" | "unread">>("all");
  const [present, setPresent] = useState(false);
  const [entered, setEntered] = useState(false);

  const { unreadCount, isAuthError: stateAuthError } = useNotificationState();
  const previewQuery = useNotificationPreviewListing(open, readFilter);
  const {
    markRead,
    markAllRead,
    isMarkingOne,
    isMarkingAll,
    mutationFeedback,
    clearFeedback,
  } = useNotificationMutations();

  useEffect(() => {
    if (open) {
      setPresent(true);
      setEntered(false);
      clearFeedback();
      const frame = window.requestAnimationFrame(() => {
        setEntered(true);
        closeButtonRef.current?.focus();
      });
      return () => window.cancelAnimationFrame(frame);
    }
    setEntered(false);
    const timer = window.setTimeout(() => setPresent(false), 220);
    return () => window.clearTimeout(timer);
  }, [open, clearFeedback]);

  useEffect(() => {
    if (!open) return;
    const handleEscape = (event: globalThis.KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      event.preventDefault();
      onClose();
    };
    document.addEventListener("keydown", handleEscape);
    return () => document.removeEventListener("keydown", handleEscape);
  }, [open, onClose]);

  if (!present || typeof document === "undefined") {
    return null;
  }

  const effectiveTheme = themeScope.scoped && themeScope.theme ? themeScope.theme : resolvedTheme;
  const items = previewQuery.data?.items ?? [];
  const isAuthBlocked = stateAuthError || (previewQuery.isError && isNotificationAuthError(previewQuery.error));
  const canMarkAll = unreadCount !== null && unreadCount > 0 && !isMarkingAll && !isAuthBlocked;

  const handleNavigate = (item: NotificationRecord) => {
    if (!item.is_read) {
      void markRead(item.id);
    }
    onClose(false);
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape") {
      event.preventDefault();
      onClose();
      return;
    }
    if (event.key !== "Tab" || !panelRef.current) return;
    const focusable = Array.from(panelRef.current.querySelectorAll<HTMLElement>(
      'a[href], button:not([disabled]), [tabindex]:not([tabindex="-1"])'
    )).filter((element) => !element.hasAttribute("inert"));
    if (focusable.length === 0) {
      event.preventDefault();
      panelRef.current.focus();
      return;
    }
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && (document.activeElement === first || document.activeElement === panelRef.current)) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  };

  const panel = (
    <>
    <div
      aria-hidden="true"
      onClick={() => onClose()}
      className={`fixed inset-0 z-[79] bg-black/55 transition-opacity duration-[220ms] motion-reduce:transition-none ${open ? "opacity-100" : "pointer-events-none opacity-0"}`}
    />
    <div
      id={id}
      ref={panelRef}
      role="dialog"
      aria-modal={open}
      aria-labelledby={`${id}-title`}
      aria-hidden={!open}
      tabIndex={-1}
      onKeyDown={handleKeyDown}
      data-testid="notification-preview"
      data-axiom-theme={effectiveTheme}
      className={`axiom-design-scope fixed inset-y-0 right-0 z-[80] flex h-screen h-[100dvh] w-[min(440px,100vw)] max-w-full flex-col border-l axiom-border axiom-bg-elevated pt-[env(safe-area-inset-top)] pb-[env(safe-area-inset-bottom)] shadow-2xl transition-transform duration-[220ms] ease-out motion-reduce:transition-none ${entered && open ? "translate-x-0" : "translate-x-full"} ${open ? "pointer-events-auto" : "pointer-events-none"}`}
      inert={!open}
    >
      {/* Header */}
      <div className="flex shrink-0 items-center justify-between gap-2 border-b axiom-border-soft px-4 py-3">
        <div className="flex min-w-0 items-center gap-2">
          <h2 id={`${id}-title`} className="text-sm font-semibold axiom-text-primary">Notifications</h2>
          {unreadCount !== null && unreadCount > 0 && (
            <span className="inline-flex items-center rounded-full axiom-bg-accent-soft px-2 py-0.5 text-[11px] font-semibold axiom-text-accent">
              {unreadCount > 99 ? "99+" : unreadCount} unread
            </span>
          )}
        </div>

        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={() => void markAllRead()}
            disabled={!canMarkAll}
            title="Mark all notifications across your accessible workspaces as read."
            aria-label="Mark all notifications across your accessible workspaces as read"
            className="inline-flex h-8 items-center gap-1 rounded-md px-2 text-xs font-medium axiom-text-secondary hover:axiom-bg-hover hover:axiom-text-primary disabled:opacity-45 focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"
          >
            <CheckCheck className="h-3.5 w-3.5" aria-hidden="true" />
            <span className="hidden min-[380px]:inline">Mark all read</span>
          </button>

          <button
            type="button"
            onClick={() => void previewQuery.refetch()}
            disabled={previewQuery.isFetching}
            aria-label="Refresh notifications"
            title="Refresh notifications"
            className="inline-flex h-8 w-8 items-center justify-center rounded-md axiom-text-muted hover:axiom-bg-hover hover:axiom-text-primary disabled:opacity-45 focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${previewQuery.isFetching ? "animate-spin motion-reduce:animate-none" : ""}`} aria-hidden="true" />
          </button>

          <button
            ref={closeButtonRef}
            type="button"
            onClick={() => {
              onClose();
            }}
            aria-label="Close notifications"
            className="inline-flex h-8 w-8 items-center justify-center rounded-md axiom-text-muted hover:axiom-bg-hover hover:axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"
          >
            <X className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>
      </div>

      {/* Filter Bar */}
      <div
        className="flex shrink-0 items-center gap-1 border-b axiom-border-soft px-4 py-2"
        role="group"
        aria-label="Preview notification filter"
      >
        {(["all", "unread"] as const).map((statusValue) => {
          const active = readFilter === statusValue;
          return (
            <button
              key={statusValue}
              type="button"
              aria-pressed={active}
              onClick={() => setReadFilter(statusValue)}
              className={`rounded-md px-3 py-1 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus ${
                active
                  ? "axiom-bg-active axiom-text-primary"
                  : "axiom-text-muted hover:axiom-bg-hover hover:axiom-text-primary"
              }`}
            >
              {statusValue === "all" ? "All" : "Unread"}
            </button>
          );
        })}
      </div>

      {/* Body */}
      <div className="min-h-0 flex-1 overflow-y-auto">
        {mutationFeedback && (
          <div className="p-3 border-b axiom-border-soft">
            <Alert
              variant={mutationFeedback.kind === "info" ? "info" : "warning"}
              className="py-2 px-3 text-xs"
            >
              {mutationFeedback.message}
            </Alert>
          </div>
        )}

        {previewQuery.isLoading ? (
          <div className="space-y-2 p-3" role="status" aria-label="Loading notifications">
            {[0, 1, 2].map((index) => (
              <div key={index} className="flex items-start gap-3 p-2">
                <div className="h-8 w-8 rounded-full axiom-bg-skeleton animate-pulse motion-reduce:animate-none" />
                <div className="flex-1 space-y-2">
                  <div className="h-3.5 w-36 rounded axiom-bg-skeleton animate-pulse motion-reduce:animate-none" />
                  <div className="h-3 w-48 rounded axiom-bg-skeleton animate-pulse motion-reduce:animate-none" />
                </div>
              </div>
            ))}
          </div>
        ) : previewQuery.isError ? (
          <div className="p-4 space-y-3" role="alert">
            {isNotificationContextUnavailableError(previewQuery.error) ? (
              <Alert variant="warning" title="Notifications temporarily unavailable">
                Live notification updates are temporarily unavailable. Your workspace session remains active.
              </Alert>
            ) : (
              <Alert variant="danger" title="Notifications couldn't be loaded">
                Unable to retrieve your recent notifications right now.
              </Alert>
            )}
            <Button
              variant="neutralSecondary"
              size="sm"
              onClick={() => void previewQuery.refetch()}
            >
              Retry
            </Button>
          </div>
        ) : items.length === 0 ? (
          <div className="px-4 py-8 text-center space-y-1">
            <p className="text-sm font-medium axiom-text-primary">
              {readFilter === "unread" ? "No unread notifications" : "You're all caught up"}
            </p>
            <p className="text-xs axiom-text-muted">
              New research and document notifications will appear here.
            </p>
          </div>
        ) : (
          <div className="divide-y axiom-divide">
            {items.map((item) => (
              <NotificationItem
                key={item.id}
                item={item}
                compact
                isMarking={isMarkingOne(item.id)}
                onMarkRead={(id) => void markRead(id)}
                onNavigate={handleNavigate}
              />
            ))}
          </div>
        )}
      </div>

      {/* Footer */}
      <div className="shrink-0 border-t axiom-border-soft px-4 py-2.5">
        <Link
          href="/notifications"
          onClick={() => onClose(false)}
          className="flex w-full items-center justify-center rounded-md py-1.5 text-xs font-semibold axiom-text-accent hover:axiom-bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"
        >
          View all notifications
        </Link>
      </div>
    </div>
    </>
  );

  return createPortal(panel, document.body);
}
