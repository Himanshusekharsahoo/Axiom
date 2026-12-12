import React from "react";
import { Spinner } from "@/components/ui/Spinner";

export default function GlobalLoading() {
  return (
    <div className="min-h-[70vh] flex flex-col items-center justify-center space-y-4">
      <Spinner size="lg" className="text-blue-500" />
      <p className="text-sm text-slate-400 font-medium">Loading AXIOM...</p>
    </div>
  );
}
