"use client";

import React, { useEffect } from "react";
import { useRouter, usePathname } from "next/navigation";
import { useAuthStore } from "@/lib/auth-store";

interface AuthGuardProps {
  children: React.ReactNode;
  fallback?: React.ReactNode;
}

/**
 * Route protection guard for authenticated pages.
 * Handles initial session hydration, loading state, and redirection to /login.
 *
 * Protects routes by withholding protected content until authentication is verified.
 * Renders fallback if supplied, otherwise null (clean, minimal initialization state).
 */
export function AuthGuard({ children, fallback }: AuthGuardProps) {
  const router = useRouter();
  const pathname = usePathname();
  const { isAuthenticated, isInitializing, invalidationNotice } = useAuthStore();

  useEffect(() => {
    if (!isInitializing && !isAuthenticated) {
      const returnTo = encodeURIComponent(pathname);
      const noticeParam = invalidationNotice
        ? `&notice=${encodeURIComponent(invalidationNotice)}`
        : "";
      router.replace(`/login?returnTo=${returnTo}${noticeParam}`);
    }
  }, [isInitializing, isAuthenticated, invalidationNotice, pathname, router]);

  if (isInitializing) {
    return fallback ? <>{fallback}</> : null;
  }

  if (!isAuthenticated) {
    return null;
  }

  return <>{children}</>;
}
