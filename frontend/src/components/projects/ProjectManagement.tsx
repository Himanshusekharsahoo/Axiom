"use client";

import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import Link from "next/link";
import { MoreHorizontal, Pencil, Trash2, FolderOpen, X } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Input";
import { Alert } from "@/components/ui/Alert";
import { ConfirmationDialog } from "@/components/ui/ConfirmationDialog";
import { usePortalThemeScope } from "@/lib/use-portal-theme-scope";
import type { Project, ProjectCreate, ProjectUpdate } from "@/types/project";

function useDialogFocus(open: boolean, onClose: () => void, busy: boolean) {
  const rootRef = useRef<HTMLDivElement>(null);
  const returnFocusRef = useRef<HTMLElement | null>(null);
  const closeRef = useRef(onClose); closeRef.current = onClose;
  const busyRef = useRef(busy); busyRef.current = busy;
  useEffect(() => {
    if (!open) return;
    returnFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    rootRef.current?.querySelector<HTMLElement>("[data-initial-focus], input, button")?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !busyRef.current) closeRef.current();
      if (event.key !== "Tab" || !rootRef.current) return;
      const items = Array.from(rootRef.current.querySelectorAll<HTMLElement>('button:not([disabled]), input:not([disabled]), textarea:not([disabled]), [href]'));
      if (!items.length) return;
      const first = items[0]; const last = items[items.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      returnFocusRef.current?.focus();
    };
  }, [open]);
  return rootRef;
}

interface ProjectActionMenuProps {
  workspaceId: string;
  project: Project;
  canDelete?: boolean;
  canEdit?: boolean;
  onEdit: (project: Project) => void;
  onDelete: (project: Project) => void;
}

interface FloatingMenuPosition {
  top: number;
  left: number;
  maxHeight?: number;
}

const MENU_GAP = 4;
const VIEWPORT_MARGIN = 8;
const FALLBACK_MENU_WIDTH = 176;
const FALLBACK_MENU_HEIGHT = 124;

export function ProjectActionMenu({ workspaceId, project, canDelete = true, canEdit = true, onEdit, onDelete }: ProjectActionMenuProps) {
  const [open, setOpen] = useState(false);
  const [menuPosition, setMenuPosition] = useState<FloatingMenuPosition | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const themeScope = usePortalThemeScope(open, triggerRef);

  const updatePosition = useCallback(() => {
    const trigger = triggerRef.current;
    const menu = menuRef.current;
    if (!trigger || !menu) return;
    if (!trigger.isConnected) {
      setOpen(false);
      return;
    }

    const triggerRect = trigger.getBoundingClientRect();
    const viewportWidth = document.documentElement.clientWidth || window.innerWidth;
    const viewportHeight = window.innerHeight;
    const hasLayoutBox = triggerRect.width > 0 || triggerRect.height > 0;

    if (
      hasLayoutBox &&
      (triggerRect.bottom < 0 ||
        triggerRect.top > viewportHeight ||
        triggerRect.right < 0 ||
        triggerRect.left > viewportWidth)
    ) {
      setOpen(false);
      return;
    }

    const overflowContainer = trigger.closest<HTMLElement>(".overflow-x-auto");
    if (hasLayoutBox && overflowContainer) {
      const containerRect = overflowContainer.getBoundingClientRect();
      if (triggerRect.right < containerRect.left || triggerRect.left > containerRect.right) {
        setOpen(false);
        return;
      }
    }

    const menuRect = menu.getBoundingClientRect();
    const menuWidth = menuRect.width > 0 ? menuRect.width : FALLBACK_MENU_WIDTH;
    const menuHeight = menuRect.height > 0 ? menuRect.height : FALLBACK_MENU_HEIGHT;

    const spaceBelow = viewportHeight - triggerRect.bottom - MENU_GAP - VIEWPORT_MARGIN;
    const spaceAbove = triggerRect.top - MENU_GAP - VIEWPORT_MARGIN;

    let top: number;
    let maxHeight: number | undefined;

    if (spaceBelow >= menuHeight) {
      top = triggerRect.bottom + MENU_GAP;
    } else if (spaceAbove >= menuHeight) {
      top = triggerRect.top - MENU_GAP - menuHeight;
    } else if (spaceBelow >= spaceAbove) {
      top = Math.max(VIEWPORT_MARGIN, triggerRect.bottom + MENU_GAP);
      maxHeight = Math.max(48, viewportHeight - top - VIEWPORT_MARGIN);
    } else {
      const availableAbove = Math.max(48, spaceAbove);
      maxHeight = availableAbove;
      top = Math.max(VIEWPORT_MARGIN, triggerRect.top - MENU_GAP - Math.min(menuHeight, availableAbove));
    }

    const maxLeft = Math.max(VIEWPORT_MARGIN, viewportWidth - menuWidth - VIEWPORT_MARGIN);
    const preferredLeft = triggerRect.right - menuWidth;
    const left = Math.min(Math.max(VIEWPORT_MARGIN, preferredLeft), maxLeft);

    setMenuPosition((prev) => {
      if (
        prev &&
        Math.abs(prev.top - top) < 0.5 &&
        Math.abs(prev.left - left) < 0.5 &&
        prev.maxHeight === maxHeight
      ) {
        return prev;
      }
      return { top, left, maxHeight };
    });
  }, []);

  useLayoutEffect(() => {
    if (!open) {
      setMenuPosition(null);
      return;
    }

    updatePosition();
  }, [open, canEdit, canDelete, updatePosition]);

  useEffect(() => {
    if (!open) return;

    let rafId: number | null = null;
    const scheduleReposition = () => {
      if (rafId !== null) cancelAnimationFrame(rafId);
      rafId = requestAnimationFrame(() => {
        rafId = null;
        updatePosition();
      });
    };

    const closeOutside = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (
        target &&
        !rootRef.current?.contains(target) &&
        !menuRef.current?.contains(target)
      ) {
        setOpen(false);
      }
    };

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        setOpen(false);
        triggerRef.current?.focus();
      }
    };

    document.addEventListener("pointerdown", closeOutside);
    document.addEventListener("keydown", handleKeyDown);
    window.addEventListener("scroll", scheduleReposition, true);
    window.addEventListener("resize", scheduleReposition);

    let resizeObserver: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      resizeObserver = new ResizeObserver(scheduleReposition);
      if (triggerRef.current) resizeObserver.observe(triggerRef.current);
      const mainEl = rootRef.current?.closest("main");
      if (mainEl) resizeObserver.observe(mainEl);
      if (menuRef.current) resizeObserver.observe(menuRef.current);
    }

    menuRef.current?.querySelector<HTMLElement>("[role=menuitem]")?.focus();

    return () => {
      if (rafId !== null) cancelAnimationFrame(rafId);
      document.removeEventListener("pointerdown", closeOutside);
      document.removeEventListener("keydown", handleKeyDown);
      window.removeEventListener("scroll", scheduleReposition, true);
      window.removeEventListener("resize", scheduleReposition);
      resizeObserver?.disconnect();
    };
  }, [open, updatePosition]);

  const handleMenuKeyDown = (event: React.KeyboardEvent) => {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    const items = Array.from(menuRef.current?.querySelectorAll<HTMLElement>("[role=menuitem]") ?? []);
    const current = items.indexOf(document.activeElement as HTMLElement);
    if (items.length) {
      event.preventDefault();
      event.stopPropagation();
      items[(current + (event.key === "ArrowDown" ? 1 : items.length - 1)) % items.length].focus();
    }
  };

  const close = (callback: () => void) => {
    setOpen(false);
    triggerRef.current?.focus();
    callback();
  };

  const menuNode = open && typeof document !== "undefined" ? createPortal(
    <div
      className={themeScope.scoped ? "axiom-design-scope contents" : "contents"}
      data-axiom-theme={themeScope.theme}
      onClick={(event) => event.stopPropagation()}
      onMouseDown={(event) => event.stopPropagation()}
      onKeyDown={handleMenuKeyDown}
    >
      <div
        ref={menuRef}
        role="menu"
        aria-label={`Project actions for ${project.name}`}
        style={
          menuPosition
            ? {
                top: `${menuPosition.top}px`,
                left: `${menuPosition.left}px`,
                ...(menuPosition.maxHeight !== undefined
                  ? { maxHeight: `${menuPosition.maxHeight}px`, overflowY: "auto" }
                  : {}),
              }
            : { top: "0px", left: "0px", visibility: "hidden" }
        }
        className="fixed z-[60] w-44 rounded-lg border axiom-border axiom-bg-elevated p-1 shadow-xl"
      >
        <Link
          role="menuitem"
          href={`/w/${workspaceId}/projects/${project.id}`}
          onClick={() => setOpen(false)}
          className="flex w-full items-center gap-2 rounded-md px-3 py-2 text-left text-sm axiom-text-primary hover:axiom-bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"
        >
          <FolderOpen className="h-4 w-4 shrink-0" aria-hidden="true" />
          Open project
        </Link>
        {canEdit && (
          <button
            role="menuitem"
            type="button"
            onClick={() => close(() => onEdit(project))}
            className="flex w-full items-center gap-2 rounded-md px-3 py-2 text-left text-sm axiom-text-primary hover:axiom-bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"
          >
            <Pencil className="h-4 w-4 shrink-0" aria-hidden="true" />
            Edit project
          </button>
        )}
        {canDelete && (
          <button
            role="menuitem"
            type="button"
            onClick={() => close(() => onDelete(project))}
            className="flex w-full items-center gap-2 rounded-md px-3 py-2 text-left text-sm axiom-text-error hover:axiom-bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"
          >
            <Trash2 className="h-4 w-4 shrink-0" aria-hidden="true" />
            Delete project
          </button>
        )}
      </div>
    </div>,
    document.body
  ) : null;

  return (
    <div
      ref={rootRef}
      className="relative inline-flex"
      onClick={(event) => event.stopPropagation()}
      onKeyDown={handleMenuKeyDown}
    >
      <button
        ref={triggerRef}
        type="button"
        aria-label={`Actions for ${project.name}`}
        aria-haspopup="menu"
        aria-expanded={open}
        className="rounded-md p-2 axiom-text-muted hover:axiom-bg-hover hover:axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"
        onClick={(event) => {
          event.stopPropagation();
          setOpen((value) => !value);
        }}
      >
        <MoreHorizontal className="h-4 w-4" aria-hidden="true" />
      </button>
      {menuNode}
    </div>
  );
}

interface ProjectFormDialogProps {
  mode: "create" | "edit";
  project?: Project | null;
  pending?: boolean;
  error?: string | null;
  onClose: () => void;
  onSubmit: (data: ProjectCreate | ProjectUpdate) => Promise<void>;
}

export function ProjectFormDialog({ mode, project, pending = false, error, onClose, onSubmit }: ProjectFormDialogProps) {
  const open = mode === "create" || !!project;
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [validationError, setValidationError] = useState<string | null>(null);
  const closeRef = useRef(onClose); closeRef.current = onClose;
  const rootRef = useDialogFocus(open, () => closeRef.current(), pending);
  useEffect(() => {
    if (open) { setName(mode === "edit" ? project?.name ?? "" : ""); setDescription(mode === "edit" ? project?.description ?? "" : ""); setValidationError(null); }
  }, [open, mode, project?.id]);
  if (!open) return null;
  const submit = async (event: React.FormEvent) => {
    event.preventDefault(); setValidationError(null);
    const cleanName = name.trim();
    if (!cleanName || cleanName.length > 255) { setValidationError("Enter a project name between 1 and 255 characters."); return; }
    const cleanDescription = description.trim();
    const data = mode === "create"
      ? { name: cleanName, description: cleanDescription || undefined }
      : {
          ...(cleanName !== project?.name ? { name: cleanName } : {}),
          ...(cleanDescription !== (project?.description ?? "") ? { description: cleanDescription || null } : {}),
        };
    if (mode === "edit" && Object.keys(data).length === 0) { onClose(); return; }
    try { await onSubmit(data); } catch { /* The caller owns and presents mutation errors. */ }
  };
  return <div className="fixed inset-0 z-[70] flex items-center justify-center axiom-overlay p-4" onMouseDown={(event) => { if (event.target === event.currentTarget && !pending) onClose(); }}>
    <div ref={rootRef} role="dialog" aria-modal="true" aria-labelledby="project-form-title" className="max-h-[90vh] w-full max-w-lg overflow-y-auto rounded-xl border axiom-border axiom-bg-elevated p-5 shadow-2xl sm:p-6">
      <div className="mb-5 flex items-start justify-between gap-4"><div><h2 id="project-form-title" className="text-lg font-semibold axiom-text-primary">{mode === "create" ? "Create project" : "Edit project"}</h2><p className="mt-1 text-sm axiom-text-muted">{mode === "create" ? "Organize related research and documents." : "Update this project’s name or description."}</p></div>
        <button type="button" aria-label="Close dialog" disabled={pending} onClick={onClose} className="rounded-md p-2 axiom-text-muted hover:axiom-bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"><X className="h-4 w-4" /></button></div>
      <form onSubmit={submit} className="space-y-4">
        {(validationError || error) && <Alert variant="danger" title="Project could not be saved">{validationError || error}</Alert>}
        <Input label="Project name" value={name} maxLength={255} required onChange={(event) => setName(event.target.value)} />
        <div className="space-y-1"><label htmlFor="project-description" className="text-xs font-semibold axiom-text-muted">Description (optional)</label><textarea id="project-description" value={description} onChange={(event) => setDescription(event.target.value)} rows={4} className="w-full rounded-md border axiom-border axiom-bg-secondary px-3 py-2 text-sm axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus" /></div>
        <div className="flex justify-end gap-2 pt-2"><Button type="button" variant="neutralSecondary" onClick={onClose} disabled={pending}>Cancel</Button><Button type="submit" variant="neutralPrimary" isLoading={pending}>{mode === "create" ? "Create project" : "Save changes"}</Button></div>
      </form>
    </div>
  </div>;
}

interface DeleteProjectDialogProps {
  project: Project | null;
  pending?: boolean;
  error?: string | null;
  onClose: () => void;
  onConfirm: () => Promise<void>;
}

export function DeleteProjectDialog({ project, pending = false, error, onClose, onConfirm }: DeleteProjectDialogProps) {
  const closeRef = useRef(onClose); closeRef.current = onClose;
  const rootRef = useDialogFocus(!!project, () => closeRef.current(), pending);
  if (!project) return null;
  return <div className="fixed inset-0 z-[70] flex items-center justify-center axiom-overlay p-4" onMouseDown={(event) => { if (event.target === event.currentTarget && !pending) onClose(); }}>
    <ConfirmationDialog
      embedded
      embeddedRole="alertdialog"
      title="Delete project?"
      description={`“${project.name}” will be removed from active project listings. Its document associations will be removed, but original workspace documents and existing research records, reports, citations, and artifacts are retained. Historical access follows existing application behavior. Deletion can be rejected while research is active or documents are processing.`}
      confirmLabel="Delete project"
      pendingLabel="Deleting…"
      pending={pending}
      error={error}
      errorTitle="Project could not be deleted"
      icon={<Trash2 className="h-4 w-4" />}
      onCancel={onClose}
      onConfirm={() => { void onConfirm().catch(() => undefined); }}
      panelRef={rootRef}
    />
  </div>;
}
