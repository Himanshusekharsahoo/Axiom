"use client";

import React, { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useAuthStore } from "@/lib/auth-store";
import { AxiomLanding } from "@/components/landing/AxiomLanding";

export default function HomePage() {
  const router = useRouter();
  const { isAuthenticated, isInitializing } = useAuthStore();

  useEffect(() => {
    if (!isInitializing && isAuthenticated) {
      router.replace("/workspaces");
    }
  }, [isInitializing, isAuthenticated, router]);

  return <AxiomLanding />;
}
