"use client";

import React, { useEffect } from "react";
import { X, AlertCircle } from "lucide-react";

export interface ToastMessage {
  id: string;
  type: "success" | "error" | "info";
  text: string;
}

interface WorkspaceToastProps {
  toast: ToastMessage | null;
  onDismiss: () => void;
}

export function WorkspaceToast({ toast, onDismiss }: WorkspaceToastProps) {
  useEffect(() => {
    if (!toast) return;
    const timer = setTimeout(() => {
      onDismiss();
    }, 4000);
    return () => clearTimeout(timer);
  }, [toast, onDismiss]);

  if (!toast) return null;

  const isError = toast.type === "error";

  return (
    <div
      role="status"
      aria-live="polite"
      className="fixed bottom-6 left-1/2 -translate-x-1/2 z-50 flex items-center gap-3 px-4 py-2.5 rounded-2xl bg-[#10121A]/95 border border-white/10 shadow-2xl backdrop-blur-md text-xs text-[#F5F5F7] axiom-modal-animate max-w-[90vw] sm:max-w-lg"
    >
      {isError ? (
        <AlertCircle className="w-3.5 h-3.5 text-red-400 shrink-0" aria-hidden="true" />
      ) : (
        <span
          className="w-2 h-2 rounded-full bg-[#665BFF] shadow-[0_0_8px_#665BFF] shrink-0"
          aria-hidden="true"
        />
      )}
      <span className="leading-snug">{toast.text}</span>
      <button
        type="button"
        onClick={onDismiss}
        className="text-[#9295A3] hover:text-[#F5F5F7] p-0.5 rounded transition-colors ml-1"
        aria-label="Dismiss notification"
      >
        <X className="w-3.5 h-3.5" />
      </button>
    </div>
  );
}
