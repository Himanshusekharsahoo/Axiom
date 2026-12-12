"use client";

import React, { useState, useRef, useEffect } from "react";
import { useRouter } from "next/navigation";
import {
  FolderKanban,
  FileText,
  BookOpen,
  Clock,
  MoreHorizontal,
  Edit2,
  Trash2,
  Lock,
  Users,
  ArrowRight,
  FlaskConical,
  Layers,
  Orbit,
  Sparkles,
} from "lucide-react";
import type { Workspace } from "@/types/workspace";
import { useWorkspaceStore } from "@/lib/workspace-store";
import { useWorkspaceTelemetry } from "./useWorkspaceTelemetry";

interface WorkspaceCardProps {
  workspace: Workspace;
  onRename: (workspace: Workspace) => void;
  onDelete: (workspace: Workspace) => void;
}

function formatDate(isoDate?: string | null): string {
  if (!isoDate) return "Recently";
  try {
    const d = new Date(isoDate);
    if (isNaN(d.getTime())) return "Recently";
    return d.toLocaleDateString("en-US", {
      month: "short",
      day: "numeric",
      year: "numeric",
    });
  } catch {
    return "Recently";
  }
}

// Select a consistent icon based on workspace name
function getWorkspaceIcon(name: string) {
  const code = name.charCodeAt(0) % 4;
  switch (code) {
    case 0:
      return FlaskConical;
    case 1:
      return Layers;
    case 2:
      return Orbit;
    default:
      return FolderKanban;
  }
}

export function WorkspaceCard({
  workspace,
  onRename,
  onDelete,
}: WorkspaceCardProps) {
  const router = useRouter();
  const setCurrentWorkspaceId = useWorkspaceStore((s) => s.setCurrentWorkspaceId);
  const { sourceCount, reportCount } = useWorkspaceTelemetry(workspace.id);

  const cardRef = useRef<HTMLDivElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const [isMenuOpen, setIsMenuOpen] = useState(false);

  // Close three-dot menu on outside click or Escape
  useEffect(() => {
    if (!isMenuOpen) return;

    const handleOutsideClick = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        setIsMenuOpen(false);
      }
    };

    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setIsMenuOpen(false);
      }
    };

    document.addEventListener("mousedown", handleOutsideClick);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handleOutsideClick);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [isMenuOpen]);

  // Cursor-tracking spotlight on desktop hover
  const handleMouseMove = (e: React.MouseEvent<HTMLDivElement>) => {
    if (!cardRef.current) return;
    const rect = cardRef.current.getBoundingClientRect();
    const x = e.clientX - rect.left;
    const y = e.clientY - rect.top;
    cardRef.current.style.setProperty("--mouse-x", `${x}px`);
    cardRef.current.style.setProperty("--mouse-y", `${y}px`);
  };

  const handleCardClick = () => {
    setCurrentWorkspaceId(workspace.id);
    router.push(`/w/${workspace.id}`);
  };

  const isShared = Boolean(workspace.organization_id);
  const IconComponent = getWorkspaceIcon(workspace.name);
  const objectiveText =
    workspace.description && workspace.description.trim()
      ? workspace.description
      : "Research workspace for autonomous investigations and evidence synthesis.";

  return (
    <div
      ref={cardRef}
      onMouseMove={handleMouseMove}
      onClick={handleCardClick}
      role="button"
      tabIndex={0}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          handleCardClick();
        }
      }}
      className="workspace-card p-5 sm:p-6 flex flex-col justify-between group cursor-pointer focus:outline-none focus:ring-1 focus:ring-[#665BFF]/50"
      aria-label={`Open workspace ${workspace.name}`}
    >
      {/* Top Row: Topic Icon, Visibility Badge, and Three-Dot Menu */}
      <div>
        <div className="flex items-center justify-between gap-2 mb-4">
          <div className="flex items-center gap-2.5">
            <div className="w-8 h-8 rounded-lg bg-white/[0.04] border border-white/[0.08] flex items-center justify-center text-[#665BFF] group-hover:scale-105 transition-transform">
              <IconComponent className="w-4 h-4" aria-hidden="true" />
            </div>

            {isShared ? (
              <span
                className="bg-[#4938F5]/15 border border-[#4938F5]/30 text-[#665BFF] font-mono text-[11px] px-2.5 py-0.5 rounded-full inline-flex items-center gap-1.5"
                title="Shared team workspace"
              >
                <Users className="w-3 h-3" aria-hidden="true" />
                <span>Shared</span>
              </span>
            ) : (
              <span
                className="bg-white/[0.05] border border-white/[0.1] text-slate-300 font-mono text-[11px] px-2.5 py-0.5 rounded-full inline-flex items-center gap-1.5"
                title="Private personal workspace"
              >
                <Lock className="w-3 h-3 text-slate-400" aria-hidden="true" />
                <span>Private</span>
              </span>
            )}
          </div>

          {/* Three-Dot Action Menu */}
          <div className="relative" ref={menuRef}>
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                setIsMenuOpen((prev) => !prev);
              }}
              className="p-1.5 rounded-lg text-[#9295A3] hover:text-[#F5F5F7] hover:bg-white/[0.06] transition-colors focus:outline-none focus:ring-1 focus:ring-[#665BFF]/40"
              aria-label={`Workspace options for ${workspace.name}`}
              aria-expanded={isMenuOpen}
              aria-haspopup="true"
            >
              <MoreHorizontal className="w-4 h-4" />
            </button>

            {isMenuOpen && (
              <div
                role="menu"
                className="absolute right-0 top-full mt-1.5 w-36 rounded-xl bg-[#14161F] border border-white/[0.08] shadow-2xl backdrop-blur-xl p-1 z-20 axiom-modal-animate"
                onClick={(e) => e.stopPropagation()}
              >
                <button
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    setIsMenuOpen(false);
                    onRename(workspace);
                  }}
                  className="w-full text-left px-2.5 py-1.5 rounded-lg text-xs text-[#F5F5F7] hover:bg-white/[0.06] flex items-center gap-2 transition-colors"
                >
                  <Edit2 className="w-3.5 h-3.5 text-[#9295A3]" />
                  <span>Rename</span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    setIsMenuOpen(false);
                    onDelete(workspace);
                  }}
                  className="w-full text-left px-2.5 py-1.5 rounded-lg text-xs text-red-400 hover:bg-red-500/10 flex items-center gap-2 transition-colors"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                  <span>Delete</span>
                </button>
              </div>
            )}
          </div>
        </div>

        {/* Middle: Title & Objective Description */}
        <div className="space-y-1.5 mb-6">
          <h2 className="text-base sm:text-lg font-bold text-[#F5F5F7] group-hover:text-[#665BFF] transition-colors line-clamp-1">
            {workspace.name}
          </h2>
          <p className="text-xs text-[#9295A3] line-clamp-2 leading-relaxed min-h-[36px]">
            {objectiveText}
          </p>
        </div>
      </div>

      {/* Footer: Telemetry & Open Action */}
      <div className="border-t border-white/[0.06] pt-3.5 flex items-center justify-between gap-2 text-xs">
        <div className="flex items-center gap-3 font-mono text-[11px] text-[#9295A3]">
          <span
            className="inline-flex items-center gap-1"
            title={`${sourceCount} Ingested knowledge sources`}
          >
            <FileText className="w-3 h-3 text-[#9295A3]/70" aria-hidden="true" />
            <span>{sourceCount}</span>
          </span>

          <span
            className="inline-flex items-center gap-1"
            title={`${reportCount} Research reports`}
          >
            <BookOpen className="w-3 h-3 text-[#9295A3]/70" aria-hidden="true" />
            <span>{reportCount}</span>
          </span>

          <span
            className="hidden sm:inline-flex items-center gap-1 text-[#9295A3]/60"
            title={`Created ${formatDate(workspace.created_at)}`}
          >
            <Clock className="w-3 h-3 text-[#9295A3]/50" aria-hidden="true" />
            <span>{formatDate(workspace.created_at)}</span>
          </span>
        </div>

        <span className="text-xs font-semibold text-[#665BFF] group-hover:text-[#5145FF] group-hover:translate-x-0.5 transition-all inline-flex items-center gap-1 shrink-0">
          <span>Open Workspace</span>
          <ArrowRight className="w-3 h-3" aria-hidden="true" />
        </span>
      </div>
    </div>
  );
}
