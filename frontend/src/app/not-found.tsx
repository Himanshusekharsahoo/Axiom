import React from "react";
import Link from "next/link";
import { Button } from "@/components/ui/Button";

export default function NotFound() {
  return (
    <div className="min-h-[70vh] flex flex-col items-center justify-center text-center px-4">
      <div className="w-16 h-16 rounded-2xl bg-slate-800 border border-slate-700 flex items-center justify-center text-2xl font-black text-slate-400 mb-6">
        404
      </div>
      <h2 className="text-2xl font-bold tracking-tight text-slate-100 mb-2">
        Page Not Found
      </h2>
      <p className="text-sm text-slate-400 max-w-sm mb-6">
        The requested resource or workspace does not exist or you may not have authorization to view it.
      </p>
      <Link href="/">
        <Button variant="outline" size="sm">
          Return to AXIOM Home
        </Button>
      </Link>
    </div>
  );
}
