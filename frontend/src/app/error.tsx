"use client";

import React, { useEffect } from "react";
import { Button } from "@/components/ui/Button";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "@/components/ui/Card";

export default function GlobalError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  useEffect(() => {
    console.error("Unhandled Application Error:", error);
  }, [error]);

  return (
    <div className="min-h-[70vh] flex items-center justify-center p-4">
      <Card className="max-w-md w-full border-red-900/50 bg-slate-900/90">
        <CardHeader>
          <div className="w-10 h-10 rounded-full bg-red-900/30 text-red-400 flex items-center justify-center font-bold mb-2">
            !
          </div>
          <CardTitle className="text-xl text-red-400">Application Error</CardTitle>
          <CardDescription className="text-slate-400">
            An unexpected error occurred while rendering this page.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="p-3 rounded bg-slate-950 border border-slate-800 text-xs text-red-300 font-mono overflow-auto max-h-32">
            {error.message || "Unknown error occurred"}
          </div>
          <div className="flex justify-end space-x-3">
            <Button
              variant="outline"
              size="sm"
              onClick={() => window.location.reload()}
            >
              Reload Page
            </Button>
            <Button
              variant="primary"
              size="sm"
              onClick={() => reset()}
            >
              Try Again
            </Button>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
