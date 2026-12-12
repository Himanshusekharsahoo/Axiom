"use client";

import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { NotificationPreview } from "@/components/notifications/NotificationPreview";

interface NotificationDrawerContextValue {
  open: boolean;
  drawerId: string;
  activeTrigger: HTMLButtonElement | null;
  triggerRef: React.MutableRefObject<HTMLButtonElement | null>;
  toggle: (trigger: HTMLButtonElement) => void;
  close: (restoreFocus?: boolean) => void;
}

const NotificationDrawerContext = createContext<NotificationDrawerContextValue | null>(null);

export function useNotificationDrawer() {
  return useContext(NotificationDrawerContext);
}

export function NotificationDrawerProvider({ children }: { children: React.ReactNode }) {
  const [open, setOpen] = useState(false);
  const [activeTrigger, setActiveTrigger] = useState<HTMLButtonElement | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const restoreFocusRef = useRef(true);
  const appRef = useRef<HTMLDivElement>(null);
  const wasOpenRef = useRef(false);
  const drawerId = "axiom-notification-drawer";

  const toggle = useCallback((trigger: HTMLButtonElement) => {
    if (open && triggerRef.current === trigger) {
      restoreFocusRef.current = true;
      setOpen(false);
      return;
    }
    triggerRef.current = trigger;
    setActiveTrigger(trigger);
    restoreFocusRef.current = true;
    setOpen(true);
  }, [open]);

  const close = useCallback((restoreFocus = true) => {
    restoreFocusRef.current = restoreFocus;
    setOpen(false);
  }, []);

  useEffect(() => {
    const app = appRef.current;
    if (!app) return;

    if (open) {
      app.inert = true;
      app.setAttribute("aria-hidden", "true");
      const previousOverflow = document.body.style.overflow;
      document.body.style.overflow = "hidden";
      return () => {
        app.inert = false;
        app.removeAttribute("aria-hidden");
        document.body.style.overflow = previousOverflow;
      };
    }

    if (wasOpenRef.current && restoreFocusRef.current) {
      triggerRef.current?.focus();
    }
    if (wasOpenRef.current) triggerRef.current = null;
    if (wasOpenRef.current) setActiveTrigger(null);
    wasOpenRef.current = open;
  }, [open]);

  // Record the open edge separately so closing cleanup can restore focus after
  // the application subtree has been made interactive again.
  useEffect(() => {
    if (open) wasOpenRef.current = true;
  }, [open]);

  const value = { open, drawerId, activeTrigger, triggerRef, toggle, close };
  return (
    <NotificationDrawerContext.Provider value={value}>
      <div ref={appRef} className="contents">{children}</div>
      <NotificationPreview
        id={drawerId}
        open={open}
        triggerRef={triggerRef}
        onClose={close}
      />
    </NotificationDrawerContext.Provider>
  );
}
