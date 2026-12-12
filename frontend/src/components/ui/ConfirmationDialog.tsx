"use client";

import React, { useEffect, useRef } from "react";
import { AlertTriangle, X } from "lucide-react";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";

interface ConfirmationDialogProps {
  open?: boolean;
  embedded?: boolean;
  embeddedRole?: "alertdialog" | "dialog" | "none";
  title: string;
  description: string;
  cancelLabel?: string;
  confirmLabel: string;
  pendingLabel?: string;
  pending?: boolean;
  confirmDisabled?: boolean;
  error?: string | null;
  errorTitle?: string;
  icon?: React.ReactNode;
  resource?: React.ReactNode;
  warning?: React.ReactNode;
  children?: React.ReactNode;
  confirmVariant?: "mutedDanger" | "neutralPrimary" | "neutralSecondary";
  onCancel: () => void;
  onConfirm: () => void;
  panelRef?: React.Ref<HTMLDivElement>;
  cancelRef?: React.Ref<HTMLButtonElement>;
  fallbackFocusRef?: React.RefObject<HTMLElement | null>;
}

function assignRef<T>(ref: React.Ref<T> | undefined, value: T | null) {
  if (typeof ref === "function") ref(value);
  else if (ref) (ref as React.MutableRefObject<T | null>).current = value;
}

export function ConfirmationDialog({
  open = true, embedded = false, embeddedRole, title, description, cancelLabel = "Cancel", confirmLabel,
  pendingLabel = "Working…", pending = false, confirmDisabled = false, error, errorTitle = "Action could not be confirmed", icon, resource, warning, children,
  confirmVariant = "mutedDanger", onCancel, onConfirm, panelRef, cancelRef, fallbackFocusRef,
}: ConfirmationDialogProps) {
  const rootRef = useRef<HTMLDivElement>(null);
  const cancelButtonRef = useRef<HTMLButtonElement>(null);
  const pendingRef = useRef(pending);
  const cancelHandlerRef = useRef(onCancel);
  pendingRef.current = pending;
  cancelHandlerRef.current = onCancel;

  useEffect(() => {
    if (!open || embedded) return;
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    cancelButtonRef.current?.focus();
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        if (!pendingRef.current) cancelHandlerRef.current();
        return;
      }
      if (event.key !== "Tab" || !rootRef.current) return;
      const controls = Array.from(rootRef.current.querySelectorAll<HTMLElement>(
        'button:not([disabled]), a[href], input:not([disabled]), [tabindex="0"]'
      ));
      if (!controls.length) { event.preventDefault(); rootRef.current.focus(); return; }
      if (event.shiftKey && document.activeElement === controls[0]) {
        event.preventDefault(); controls.at(-1)?.focus();
      } else if (!event.shiftKey && document.activeElement === controls.at(-1)) {
        event.preventDefault(); controls[0].focus();
      }
    };
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
      document.body.style.overflow = previousOverflow;
      window.requestAnimationFrame(() => {
        if (previousFocus?.isConnected) previousFocus.focus();
        else fallbackFocusRef?.current?.focus();
      });
    };
  }, [embedded, fallbackFocusRef, open]);

  if (!open) return null;
  const panel = <div
    ref={(node) => { rootRef.current = node; assignRef(panelRef, node); }}
    role={embedded ? (embeddedRole === "none" ? undefined : embeddedRole) : "alertdialog"}
    aria-modal={embedded ? (embeddedRole === "none" ? undefined : true) : true}
    aria-labelledby="confirmation-dialog-title"
    aria-describedby="confirmation-dialog-description"
    aria-busy={pending}
    tabIndex={-1}
    className="max-h-[90vh] w-full max-w-lg overflow-y-auto rounded-xl border axiom-border axiom-bg-elevated p-5 shadow-2xl motion-reduce:animate-none sm:p-6"
  >
    <div className="flex items-start gap-3">
      <span className="mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border axiom-border-soft axiom-bg-secondary axiom-text-muted" aria-hidden="true">
        {icon ?? <AlertTriangle className="h-4 w-4" />}
      </span>
      <div className="min-w-0 flex-1">
        <h2 id="confirmation-dialog-title" className="text-lg font-semibold axiom-text-primary">{title}</h2>
        <p id="confirmation-dialog-description" className="mt-2 text-sm axiom-text-muted">{description}</p>
      </div>
      {embedded && <Button type="button" variant="ghost" size="sm" aria-label="Close confirmation" disabled={pending} onClick={onCancel} className="shrink-0">
        <X className="h-4 w-4" aria-hidden="true" />
      </Button>}
    </div>
    {resource && <div className="mt-4 min-w-0 rounded-lg border axiom-border-soft axiom-bg-secondary p-3 text-sm">{resource}</div>}
    {warning && <div className="mt-3 text-sm axiom-text-muted">{warning}</div>}
    {children}
    {pending && <p className="mt-3 text-sm axiom-text-muted" role="status" aria-live="polite">{pendingLabel}</p>}
    {error && <Alert variant="danger" title={errorTitle} className="mt-3" role="alert">{error}</Alert>}
    <div className="mt-5 flex flex-col-reverse justify-end gap-2 sm:flex-row">
      <Button ref={(node) => { cancelButtonRef.current = node; assignRef(cancelRef, node); }} data-initial-focus type="button" variant="neutralSecondary" disabled={pending} onClick={onCancel}>{cancelLabel}</Button>
      <Button type="button" variant={confirmVariant} isLoading={pending} disabled={pending || confirmDisabled} onClick={onConfirm}>{pending ? pendingLabel : confirmLabel}</Button>
    </div>
  </div>;

  if (embedded) return panel;
  return <div className="fixed inset-0 z-[80] flex items-center justify-center overflow-y-auto axiom-overlay p-3 sm:p-5" onMouseDown={(event) => { if (event.target === event.currentTarget && !pending) onCancel(); }}>
    {panel}
  </div>;
}
