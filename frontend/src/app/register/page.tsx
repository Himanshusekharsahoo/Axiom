"use client";

import React, { Suspense, useEffect } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { useAuthStore } from "@/lib/auth-store";
import { getSafeRedirectPath } from "@/lib/safe-redirect";
import { AxiomAuth } from "@/components/auth/AxiomAuth";
import { Spinner } from "@/components/ui/Spinner";

function RegisterContent() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const { isAuthenticated, isInitializing } = useAuthStore();

  const rawReturnTo = searchParams.get("returnTo");
  const safeReturnTo = getSafeRedirectPath(rawReturnTo);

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
      initialMode="signup"
      returnTo={safeReturnTo}
      onSuccess={() => {
        router.push(safeReturnTo);
      }}
    />
  );
}

export default function RegisterPage() {
  return (
    <Suspense
      fallback={
        <div className="min-h-[70vh] flex items-center justify-center">
          <Spinner size="lg" className="text-blue-500" />
        </div>
      }
    >
      <RegisterContent />
    </Suspense>
  );
}
