"use client";

import React, { useEffect, useRef } from "react";
import { ConfirmationDialog } from "@/components/ui/ConfirmationDialog";
import { ResearchStatusBadge } from "@/components/research/ResearchStatusBadge";
import type { ResearchJobResponse, ResearchListingItem } from "@/types/research";

interface ResearchCancellationDialogProps {
  job: ResearchListingItem | ResearchJobResponse;
  pending: boolean;
  refreshing: boolean;
  canConfirm?: boolean;
  error: string | null;
  onClose: () => void;
  onConfirm: () => void;
  fallbackFocusRef?: React.RefObject<HTMLElement | null>;
}

export function ResearchCancellationDialog({ job, pending, refreshing, canConfirm = true, error, onClose, onConfirm, fallbackFocusRef }: ResearchCancellationDialogProps) {
  const dialogRef = useRef<HTMLDivElement>(null);
  const keepRunningRef = useRef<HTMLButtonElement>(null);
  const busyRef = useRef(false);
  const onCloseRef = useRef(onClose);
  busyRef.current = pending || refreshing;
  onCloseRef.current = onClose;

  useEffect(() => {
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    keepRunningRef.current?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        if (!busyRef.current) onCloseRef.current();
        return;
      }
      if (event.key !== "Tab" || !dialogRef.current) return;
      const controls = Array.from(dialogRef.current.querySelectorAll<HTMLElement>("button:not([disabled])"));
      if (!controls.length) { event.preventDefault(); dialogRef.current.focus(); return; }
      if (event.shiftKey && document.activeElement === controls[0]) { event.preventDefault(); controls.at(-1)?.focus(); }
      else if (!event.shiftKey && document.activeElement === controls.at(-1)) { event.preventDefault(); controls[0].focus(); }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.body.style.overflow = previousOverflow;
      window.requestAnimationFrame(() => {
        if (previousFocus?.isConnected) previousFocus.focus();
        else fallbackFocusRef?.current?.focus();
      });
    };
  }, [fallbackFocusRef]);

  const topic = "topic" in job ? job.topic : job.topic_label;
  const displayTopic = topic.length > 320 ? `${topic.slice(0, 317)}…` : topic;
  const projectName = "project_available" in job
    ? (job.project_available ? job.project_name : "Project unavailable")
    : "Project information will be refreshed before submission";
  const eligible = ["queued", "dispatching", "running"].includes(job.status);

  return <div className="fixed inset-0 z-[80] flex items-center justify-center axiom-overlay p-4" onMouseDown={(event) => { if (event.target === event.currentTarget && !pending && !refreshing) onClose(); }}>
    <ConfirmationDialog
      embedded
      embeddedRole="alertdialog"
      title="Cancel research?"
      description="This will request a stop to your ongoing research. Progress already made will not be automatically deleted."
      cancelLabel="Keep researching"
      confirmLabel="Cancel research"
      pendingLabel={pending ? "Requesting cancellation…" : "Refreshing the authoritative research status…"}
      pending={pending || refreshing}
      error={error}
      errorTitle="Cancellation was not confirmed"
      confirmDisabled={!eligible || refreshing || !canConfirm}
      resource={<><p className="break-words text-sm font-medium axiom-text-primary">{displayTopic}</p><div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs axiom-text-muted"><span>{projectName}</span><ResearchStatusBadge status={job.status} themeScope /></div></>}
      onCancel={onClose}
      onConfirm={onConfirm}
      panelRef={dialogRef}
      cancelRef={keepRunningRef}
    />
  </div>;
}
