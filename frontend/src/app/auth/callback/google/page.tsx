import React, { Suspense } from "react";
import { GoogleCallbackClient } from "@/components/auth/GoogleCallbackClient";
import { Spinner } from "@/components/ui/Spinner";

export default function GoogleCallbackPage() {
  return (
    <Suspense
      fallback={
        <div className="min-h-[70vh] flex items-center justify-center">
          <Spinner size="lg" className="text-blue-500" />
        </div>
      }
    >
      <GoogleCallbackClient />
    </Suspense>
  );
}
