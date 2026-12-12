"use client";

import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import Link from "next/link";
import { FolderOpen, MoreHorizontal, Pencil, X } from "lucide-react";
import { usePortalThemeScope } from "@/lib/use-portal-theme-scope";
import { isTerminalEditableResearchJobStatus, type ResearchListingItem } from "@/types/research";

interface ResearchListingActionsProps {
  workspaceId: string;
  job: ResearchListingItem;
  canManage: boolean;
  onCancel: (job: ResearchListingItem) => void;
}

interface MenuPosition { top: number; left: number; maxHeight?: number }

export function ResearchListingActions({ workspaceId, job, canManage, onCancel }: ResearchListingActionsProps) {
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState<MenuPosition | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const themeScope = usePortalThemeScope(open, triggerRef);
  const detailUrl = `/w/${workspaceId}/research/${job.id}`;
  const reportUrl = `${detailUrl}/report`;
  const canEditResearch = canManage && isTerminalEditableResearchJobStatus(job.status);
  const canCancel = canManage && ["queued", "dispatching", "running"].includes(job.status);

  const updatePosition = useCallback(() => {
    const trigger = triggerRef.current;
    const menu = menuRef.current;
    if (!trigger || !menu || !trigger.isConnected) { setOpen(false); return; }
    const rect = trigger.getBoundingClientRect();
    const width = document.documentElement.clientWidth || window.innerWidth;
    const height = window.innerHeight;
    if ((rect.width || rect.height) && (rect.bottom < 0 || rect.top > height || rect.right < 0 || rect.left > width)) {
      setOpen(false); return;
    }
    const menuRect = menu.getBoundingClientRect();
    const menuHeight = menuRect.height || 220;
    const menuWidth = menuRect.width || 192;
    const below = height - rect.bottom - 12;
    const above = rect.top - 12;
    let top: number;
    let maxHeight: number | undefined;
    if (below >= menuHeight) top = rect.bottom + 4;
    else if (above >= menuHeight) top = rect.top - menuHeight - 4;
    else if (below >= above) { top = Math.max(8, rect.bottom + 4); maxHeight = Math.max(48, height - top - 8); }
    else { maxHeight = Math.max(48, above); top = Math.max(8, rect.top - Math.min(menuHeight, maxHeight) - 4); }
    const left = Math.min(Math.max(8, rect.right - menuWidth), Math.max(8, width - menuWidth - 8));
    setPosition({ top, left, maxHeight });
  }, []);

  useLayoutEffect(() => {
    if (!open) { setPosition(null); return; }
    updatePosition();
  }, [open, updatePosition]);

  useEffect(() => {
    if (!open) return;
    let raf: number | null = null;
    const reposition = () => {
      if (raf !== null) cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => { raf = null; updatePosition(); });
    };
    const outside = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (target && !rootRef.current?.contains(target) && !menuRef.current?.contains(target)) setOpen(false);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); setOpen(false); triggerRef.current?.focus(); }
    };
    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", escape);
    window.addEventListener("scroll", reposition, true);
    window.addEventListener("resize", reposition);
    const observer = typeof ResizeObserver !== "undefined" ? new ResizeObserver(reposition) : null;
    if (triggerRef.current) observer?.observe(triggerRef.current);
    if (menuRef.current) observer?.observe(menuRef.current);
    menuRef.current?.querySelector<HTMLElement>("[role=menuitem]")?.focus();
    return () => {
      if (raf !== null) cancelAnimationFrame(raf);
      observer?.disconnect();
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("keydown", escape);
      window.removeEventListener("scroll", reposition, true);
      window.removeEventListener("resize", reposition);
    };
  }, [open, updatePosition]);

  const onMenuKeyDown = (event: React.KeyboardEvent) => {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    const items = Array.from(menuRef.current?.querySelectorAll<HTMLElement>("[role=menuitem]") ?? []);
    const current = items.indexOf(document.activeElement as HTMLElement);
    if (!items.length) return;
    event.preventDefault();
    const next = (current + (event.key === "ArrowDown" ? 1 : items.length - 1)) % items.length;
    items[next].focus();
  };
  const close = (action: () => void) => { setOpen(false); triggerRef.current?.focus(); action(); };

  const menu = open && typeof document !== "undefined" ? createPortal(
    <div className={themeScope.scoped ? "axiom-design-scope contents" : "contents"} data-axiom-theme={themeScope.theme} onClick={(event) => event.stopPropagation()} onMouseDown={(event) => event.stopPropagation()} onKeyDown={onMenuKeyDown}>
      <div ref={menuRef} role="menu" aria-label={`Research actions for ${job.topic_label}`} style={position ? { top: position.top, left: position.left, ...(position.maxHeight ? { maxHeight: position.maxHeight, overflowY: "auto" as const } : {}) } : { top: 0, left: 0, visibility: "hidden" }} className="fixed z-[70] w-48 rounded-lg border axiom-border axiom-bg-elevated p-1 shadow-xl">
        {job.report_available && <Link role="menuitem" href={detailUrl} onClick={() => setOpen(false)} className="flex w-full items-center gap-2 rounded-md px-3 py-2 text-left text-sm axiom-text-primary hover:axiom-bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus">View details</Link>}
        {job.project_available && <Link role="menuitem" href={`/w/${workspaceId}/projects/${job.project_id}`} onClick={() => setOpen(false)} className="flex w-full items-center gap-2 rounded-md px-3 py-2 text-left text-sm axiom-text-primary hover:axiom-bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"><FolderOpen className="h-4 w-4" aria-hidden="true" />Open project</Link>}
        {canEditResearch && <Link role="menuitem" href={`/w/${workspaceId}/research/new?prefillJobId=${encodeURIComponent(job.id)}`} onClick={() => setOpen(false)} className="flex w-full items-center gap-2 rounded-md px-3 py-2 text-left text-sm axiom-text-primary hover:axiom-bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"><Pencil className="h-4 w-4" aria-hidden="true" />Edit research</Link>}
        {canCancel && <button role="menuitem" type="button" onClick={() => close(() => onCancel(job))} className="flex w-full items-center gap-2 rounded-md px-3 py-2 text-left text-sm axiom-text-error hover:axiom-bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"><X className="h-4 w-4" aria-hidden="true" />Cancel research</button>}
      </div>
    </div>, document.body
  ) : null;

  return <div ref={rootRef} className="inline-flex items-center gap-2" onClick={(event) => event.stopPropagation()}>
    <Link href={job.report_available ? reportUrl : detailUrl} className="inline-flex h-9 items-center justify-center whitespace-nowrap rounded-md border axiom-border px-3 text-sm font-medium axiom-text-primary hover:axiom-bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus">{job.report_available ? "View report" : "View details"}</Link>
    <button ref={triggerRef} type="button" aria-label={`Actions for ${job.topic_label}`} aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen((value) => !value)} className="rounded-md p-2 axiom-text-muted hover:axiom-bg-hover hover:axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus">
      <MoreHorizontal className="h-4 w-4" aria-hidden="true" />
    </button>
    {menu}
  </div>;
}
