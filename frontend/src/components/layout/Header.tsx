"use client";

import React from "react";
import Link from "next/link";
import { useRouter, usePathname } from "next/navigation";
import { useAuthStore } from "@/lib/auth-store";
import { authApi } from "@/lib/api/auth";
import { broadcastAuthSync } from "@/lib/auth-sync";
import { clearAccountClientState, queryClient } from "@/lib/query-client";
import { WorkspaceNav } from "./WorkspaceNav";
import { Button } from "@/components/ui/Button";

export function Header() {
  const router = useRouter();
  const pathname = usePathname();
  const { user, isAuthenticated, clearSession } = useAuthStore();

  // Dedicated workspace routes (/w/*) use the full-height fixed left sidebar navigation
  // Public pages (/, /login, /register) and workspace hub (/workspaces) provide their own bespoke navigation
  if (
    pathname === "/" ||
    pathname === "/login" ||
    pathname === "/register" ||
    pathname.startsWith("/auth/") ||
    pathname === "/workspaces" ||
    pathname === "/notifications" ||
    pathname.startsWith("/notifications/") ||
    pathname.startsWith("/w/")
  ) {
    return null;
  }

  const handleLogout = async () => {
    try {
      await authApi.logout();
    } catch (err) {
      console.warn("Logout request error:", err);
    } finally {
      clearSession();
      clearAccountClientState(queryClient);
      broadcastAuthSync("LOGOUT_REQUESTED");
      router.push("/login");
    }
  };

  return (
    <header className="sticky top-0 z-40 w-full border-b border-slate-800 bg-slate-900/95 backdrop-blur supports-[backdrop-filter]:bg-slate-900/80">
      <div className="max-w-7xl mx-auto flex h-14 items-center justify-between px-4 sm:px-6 lg:px-8">
        <div className="flex items-center space-x-4">
          <Link href="/" className="flex items-center space-x-2 font-bold text-slate-100 hover:text-white transition-colors">
            <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-blue-600 text-white font-black text-xs tracking-wider">
              A
            </span>
            <span className="text-base tracking-tight font-semibold">AXIOM</span>
          </Link>

          {isAuthenticated && (
            <div className="hidden sm:flex items-center space-x-2 border-l border-slate-800 pl-4">
              <WorkspaceNav />
            </div>
          )}
        </div>

        <div className="flex items-center space-x-3">
          {isAuthenticated ? (
            <>
              <div className="hidden md:flex flex-col items-end text-xs">
                <span className="font-medium text-slate-200">
                  {user?.full_name || user?.email}
                </span>
                <span className="text-[11px] text-slate-400 capitalize">
                  {user?.role || "user"}
                </span>
              </div>
              <Button
                variant="outline"
                size="sm"
                onClick={handleLogout}
                className="text-xs border-slate-700 hover:bg-slate-800 text-slate-300"
              >
                Sign out
              </Button>
            </>
          ) : (
            <Link href="/login">
              <Button size="sm" className="text-xs">
                Sign in
              </Button>
            </Link>
          )}
        </div>
      </div>
    </header>
  );
}
