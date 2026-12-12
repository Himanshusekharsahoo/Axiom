import * as React from "react";
import { clsx } from "clsx";
import { twMerge } from "tailwind-merge";

export interface InputProps extends React.InputHTMLAttributes<HTMLInputElement> {
  label?: string;
  error?: string;
}

export const Input = React.forwardRef<HTMLInputElement, InputProps>(
  ({ className, type = "text", label, error, id, ...props }, ref) => {
    const generatedId = React.useId();
    const inputId = id || generatedId;

    return (
      <div className="w-full space-y-1">
        {label && (
          <label
            htmlFor={inputId}
            className="block text-xs font-semibold uppercase tracking-wider text-[color:var(--axiom-text-secondary,#cbd5e1)]"
          >
            {label}
          </label>
        )}
        <input
          id={inputId}
          type={type}
          ref={ref}
          className={twMerge(
            clsx(
              "flex h-10 w-full rounded-md border border-[color:var(--axiom-border-interactive,#334155)] bg-[color:var(--axiom-input-background,#0f172a)] px-3 py-2 text-sm text-[color:var(--axiom-text-primary,#f1f5f9)] placeholder:text-[color:var(--axiom-text-muted,#94a3b8)] focus:outline-none focus:ring-2 focus:ring-[color:var(--axiom-focus-ring,#0c87eb)] focus:border-transparent disabled:cursor-not-allowed disabled:opacity-50",
              error && "border-red-500 focus:ring-red-500",
              className
            )
          )}
          {...props}
        />
        {error && <p className="text-xs text-red-500 font-medium">{error}</p>}
      </div>
    );
  }
);

Input.displayName = "Input";
