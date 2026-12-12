"use client";

import React, { Suspense, useEffect } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { useAuthStore } from "@/lib/auth-store";
import { getSafeRedirectPath } from "@/lib/safe-redirect";
import { AxiomAuth } from "@/components/auth/AxiomAuth";
import { Spinner } from "@/components/ui/Spinner";

function LoginContent() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const { isAuthenticated, isInitializing } = useAuthStore();

  const rawReturnTo = searchParams.get("returnTo");
  const rawMode = searchParams.get("mode");
  const initialMode = rawMode === "signup" ? "signup" : "signin";
  const safeReturnTo = getSafeRedirectPath(rawReturnTo);
  const noticeMessages: Record<string, string> = {
    "password-updated-sign-in-again": "Your password was changed. Sign in again to continue.",
    "security-change-unconfirmed": "The security request outcome could not be confirmed. Sign in and review your account before retrying.",
    "server-revocation-unconfirmed": "This browser was signed out, but server-side session revocation could not be confirmed.",
    "session-expired": "Your session could not be verified. Sign in again to continue.",
  };
  const initialNotice = noticeMessages[searchParams.get("notice") ?? ""];

  useEffect(() => {
    if (!isInitializing && isAuthenticated) {
      router.replace(safeReturnTo);
    }
  }, [isInitializing, isAuthenticated, safeReturnTo, router]);

  if (isInitializing) {
    return (
      <div className="min-h-[70vh] flex items-center justify-center">
        <Spinner size="lg" className="text-blue-500" />
      </div>
    );
  }

  return (
    <AxiomAuth
      initialMode={initialMode}
      returnTo={safeReturnTo}
      initialNotice={initialNotice}
      onSuccess={() => {
        router.push(safeReturnTo);
      }}
    />
  );
}

export default function LoginPage() {
  return (
    <Suspense
      fallback={
        <div className="min-h-[70vh] flex items-center justify-center">
          <Spinner size="lg" className="text-blue-500" />
        </div>
      }
    >
      <LoginContent />
    </Suspense>
  );
}
