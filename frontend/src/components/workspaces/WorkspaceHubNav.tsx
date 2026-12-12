"use client";

import React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Search, X, LogOut, ChevronRight } from "lucide-react";
import { useAuthStore } from "@/lib/auth-store";
import { authApi } from "@/lib/api/auth";
import { broadcastAuthSync } from "@/lib/auth-sync";
import { clearAccountClientState, queryClient } from "@/lib/query-client";
import { NotificationBell } from "@/components/notifications/NotificationBell";

export type FilterCategory = "all" | "personal" | "shared";

interface WorkspaceHubNavProps {
  searchQuery: string;
  onSearchChange: (query: string) => void;
  activeFilter: FilterCategory;
  onFilterChange: (filter: FilterCategory) => void;
  onToast: (text: string, type?: "success" | "error" | "info") => void;
}

function getUserInitials(name?: string | null, email?: string | null): string {
  if (name && name.trim()) {
    const parts = name.trim().split(/\s+/);
    if (parts.length >= 2) {
      return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
    }
    return parts[0].substring(0, 2).toUpperCase();
  }
  if (email && email.trim()) {
    const username = email.split("@")[0];
    return username.substring(0, 2).toUpperCase();
  }
  return "AX";
}

export function WorkspaceHubNav({
  searchQuery,
  onSearchChange,
  activeFilter,
  onFilterChange,
  onToast,
}: WorkspaceHubNavProps) {
  const router = useRouter();
  const user = useAuthStore((s) => s.user);
  const clearSession = useAuthStore((s) => s.clearSession);

  const handleSignOut = async () => {
    try {
      await authApi.logout();
    } catch (err) {
      console.warn("Logout error:", err);
    } finally {
      clearSession();
      clearAccountClientState(queryClient);
      broadcastAuthSync("LOGOUT_REQUESTED");
      onToast("Signed out successfully.", "info");
      router.push("/login");
    }
  };

  const userInitials = getUserInitials(user?.full_name, user?.email);
  const displayName = user?.full_name || (user?.email ? user.email.split("@")[0] : "Researcher");

  return (
    <header className="sticky top-0 z-30 w-full bg-[#07080C]/80 backdrop-blur-md border-b border-white/[0.06]">
      <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
        <div className="flex h-16 items-center justify-between gap-4">
          {/* Left Zone: Brand Mark, Wordmark, and Breadcrumbs */}
          <div className="flex items-center space-x-3 shrink-0">
            <Link
              href="/workspaces"
              className="flex items-center space-x-2.5 group"
              aria-label="AXIOM Home"
            >
              <div className="w-8 h-8 rounded-lg bg-white/[0.04] border border-white/[0.08] flex items-center justify-center backdrop-blur-sm shadow-sm group-hover:border-[#665BFF]/40 transition-colors">
                <svg viewBox="0 0 36 36" fill="none" className="w-4 h-4 text-[#F5F5F7]">
                  <path d="M18 4 32 30H4L18 4Z" stroke="currentColor" strokeWidth="1.4" />
                  <path d="m18 13 9 17H9l9-17Z" stroke="currentColor" strokeWidth="1.1" />
                  <path d="M18 13v17" stroke="currentColor" strokeWidth="1" opacity=".55" />
                </svg>
              </div>
              <span className="font-extrabold tracking-wider text-sm text-[#F5F5F7] group-hover:text-white transition-colors">
                AXIOM
              </span>
            </Link>

            <ChevronRight className="w-3.5 h-3.5 text-white/20 shrink-0" aria-hidden="true" />

            <nav aria-label="Breadcrumb">
              <span className="text-xs text-[#9295A3] font-medium tracking-wide">
                Workspaces
              </span>
            </nav>
          </div>

          {/* Center Zone (Desktop): Search & Segmented Filter */}
          <div className="hidden md:flex items-center gap-3 flex-1 max-w-xl mx-4">
            <div className="relative flex-1">
              <Search
                className="absolute left-3 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-[#9295A3]"
                aria-hidden="true"
              />
              <input
                type="text"
                value={searchQuery}
                onChange={(e) => onSearchChange(e.target.value)}
                placeholder="Search workspaces or research topics..."
                className="w-full bg-[#14161F] border border-white/[0.08] rounded-xl pl-9 pr-8 py-1.5 text-xs text-[#F5F5F7] placeholder:text-[#9295A3] focus:outline-none focus:border-[#665BFF]/60 focus:ring-1 focus:ring-[#665BFF]/30 transition-all"
                aria-label="Search workspaces or research topics"
              />
              {searchQuery && (
                <button
                  type="button"
                  onClick={() => onSearchChange("")}
                  className="absolute right-2.5 top-1/2 -translate-y-1/2 text-[#9295A3] hover:text-[#F5F5F7] p-0.5 rounded transition-colors"
                  aria-label="Clear search input"
                >
                  <X className="w-3 h-3" />
                </button>
              )}
            </div>

            <div
              className="bg-[#0B0D14] border border-white/[0.08] p-1 rounded-xl flex items-center gap-1 shrink-0"
              role="radiogroup"
              aria-label="Workspace visibility filter"
            >
              {(["all", "personal", "shared"] as const).map((filter) => {
                const isActive = activeFilter === filter;
                const label = filter.charAt(0).toUpperCase() + filter.slice(1);
                return (
                  <button
                    key={filter}
                    type="button"
                    role="radio"
                    aria-checked={isActive}
                    onClick={() => onFilterChange(filter)}
                    className={`px-3 py-1 rounded-lg text-xs font-medium transition-all ${
                      isActive
                        ? "bg-[#14161F] text-[#F5F5F7] shadow-sm border border-white/[0.06]"
                        : "text-[#9295A3] hover:text-[#F5F5F7] border border-transparent"
                    }`}
                  >
                    {label}
                  </button>
                );
              })}
            </div>
          </div>

          {/* Right Zone: Notifications Bell, User Avatar, Display Name, and Sign Out */}
          <div className="flex items-center space-x-3 shrink-0">
            <NotificationBell variant="hub" />
            <div className="flex items-center space-x-2.5">
              <div
                className="w-8 h-8 rounded-full bg-white/[0.06] border border-white/[0.1] flex items-center justify-center font-mono text-xs font-semibold text-[#F5F5F7] shadow-inner"
                title={user?.email || "Authenticated User"}
                aria-label={`User avatar for ${displayName}`}
              >
                {userInitials}
              </div>
              <span className="hidden lg:inline-block text-xs font-medium text-[#F5F5F7] max-w-[120px] truncate">
                {displayName}
              </span>
            </div>

            <button
              type="button"
              onClick={handleSignOut}
              className="px-2.5 py-1.5 rounded-lg bg-white/[0.04] border border-white/[0.08] text-xs text-[#9295A3] hover:text-[#F5F5F7] hover:bg-white/[0.08] transition-all flex items-center gap-1.5 focus:outline-none focus:ring-1 focus:ring-[#665BFF]/40"
              aria-label="Sign out of AXIOM"
            >
              <LogOut className="w-3.5 h-3.5" aria-hidden="true" />
              <span className="hidden sm:inline">Sign out</span>
            </button>
          </div>
        </div>

        {/* Responsive Secondary Toolbar (Mobile / Tablet < md) */}
        <div className="md:hidden pb-3 pt-1 border-t border-white/[0.04] flex flex-col sm:flex-row gap-2">
          <div className="relative flex-1">
            <Search
              className="absolute left-3 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-[#9295A3]"
              aria-hidden="true"
            />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => onSearchChange(e.target.value)}
              placeholder="Search workspaces or topics..."
              className="w-full bg-[#14161F] border border-white/[0.08] rounded-xl pl-9 pr-8 py-1.5 text-xs text-[#F5F5F7] placeholder:text-[#9295A3] focus:outline-none focus:border-[#665BFF]/60 focus:ring-1 focus:ring-[#665BFF]/30 transition-all"
              aria-label="Search workspaces or research topics"
            />
            {searchQuery && (
              <button
                type="button"
                onClick={() => onSearchChange("")}
                className="absolute right-2.5 top-1/2 -translate-y-1/2 text-[#9295A3] hover:text-[#F5F5F7] p-0.5 rounded transition-colors"
                aria-label="Clear search input"
              >
                <X className="w-3 h-3" />
              </button>
            )}
          </div>

          <div
            className="bg-[#0B0D14] border border-white/[0.08] p-1 rounded-xl flex items-center justify-between sm:justify-start gap-1"
            role="radiogroup"
            aria-label="Workspace visibility filter"
          >
            {(["all", "personal", "shared"] as const).map((filter) => {
              const isActive = activeFilter === filter;
              const label = filter.charAt(0).toUpperCase() + filter.slice(1);
              return (
                <button
                  key={filter}
                  type="button"
                  role="radio"
                  aria-checked={isActive}
                  onClick={() => onFilterChange(filter)}
                  className={`flex-1 sm:flex-none px-3 py-1 rounded-lg text-xs font-medium transition-all text-center ${
                    isActive
                      ? "bg-[#14161F] text-[#F5F5F7] shadow-sm border border-white/[0.06]"
                      : "text-[#9295A3] hover:text-[#F5F5F7] border border-transparent"
                  }`}
                >
                  {label}
                </button>
              );
            })}
          </div>
        </div>
      </div>
    </header>
  );
}
