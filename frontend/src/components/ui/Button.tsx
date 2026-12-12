import * as React from "react";
import { clsx } from "clsx";
import { twMerge } from "tailwind-merge";

export interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: "primary" | "secondary" | "danger" | "ghost" | "outline" | "neutralPrimary" | "neutralSecondary" | "mutedDanger";
  size?: "sm" | "md" | "lg";
  isLoading?: boolean;
}

export const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  (
    {
      className,
      variant = "primary",
      size = "md",
      isLoading = false,
      disabled,
      children,
      ...props
    },
    ref
  ) => {
    const baseStyles =
      "inline-flex items-center justify-center font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-offset-2 disabled:opacity-50 disabled:pointer-events-none rounded-md";

    const variantStyles = {
      primary:
        "bg-axiom-600 text-white hover:bg-axiom-700 focus-visible:ring-axiom-500 shadow-sm",
      secondary:
        "bg-[color:var(--axiom-surface-secondary,#1e293b)] text-[color:var(--axiom-text-primary,#f1f5f9)] hover:bg-[color:var(--axiom-hover-background,#334155)] focus-visible:ring-[color:var(--axiom-focus-ring,#94a3b8)]",
      danger:
        "bg-red-600 text-white hover:bg-red-700 focus-visible:ring-red-500 shadow-sm",
      neutralPrimary:
        "border border-[color:var(--axiom-neutral-btn-border,transparent)] bg-[color:var(--axiom-neutral-btn-bg,#e4e4e7)] text-[color:var(--axiom-neutral-btn-fg,#18181b)] hover:bg-[color:var(--axiom-neutral-btn-hover,#f4f4f5)] active:bg-[color:var(--axiom-neutral-btn-active,#d4d4d8)] focus-visible:ring-[color:var(--axiom-focus-ring,#d4d4d8)] shadow-none disabled:bg-[color:var(--axiom-neutral-btn-disabled-bg,#27272a)] disabled:text-[color:var(--axiom-neutral-btn-disabled-fg,#71717a)]",
      neutralSecondary:
        "border border-[color:var(--axiom-border-interactive,#3f3f46)] bg-[color:var(--axiom-surface-secondary,#18181b)] text-[color:var(--axiom-text-primary,#d4d4d8)] hover:bg-[color:var(--axiom-hover-background,#27272a)] hover:text-[color:var(--axiom-text-primary,#f4f4f5)] active:bg-[color:var(--axiom-active-background,#09090b)] focus-visible:ring-[color:var(--axiom-focus-ring,#71717a)] disabled:border-[color:var(--axiom-border-structural,#27272a)] disabled:bg-[color:var(--axiom-disabled-background,#09090b)] disabled:text-[color:var(--axiom-disabled-foreground,#52525b)]",
      mutedDanger:
        "border border-[color:var(--axiom-error-border,rgb(127_29_29/0.6))] bg-[color:var(--axiom-error-background,rgb(69_10_10/0.4))] text-[color:var(--axiom-error-text,#fca5a5)] hover:opacity-90 active:opacity-80 focus-visible:ring-[color:var(--axiom-error-border,#7f1d1d)] shadow-none disabled:opacity-45",
      ghost:
        "text-[color:var(--axiom-text-secondary,#cbd5e1)] hover:bg-[color:var(--axiom-hover-background,#1e293b)] hover:text-[color:var(--axiom-text-primary,#f1f5f9)]",
      outline:
        "border border-[color:var(--axiom-border-interactive,#334155)] bg-transparent text-[color:var(--axiom-text-primary,#e2e8f0)] hover:bg-[color:var(--axiom-hover-background,#1e293b)] focus-visible:ring-[color:var(--axiom-focus-ring,#64748b)]",
    };

    const sizeStyles = {
      sm: "h-8 px-3 text-xs",
      md: "h-10 px-4 py-2 text-sm",
      lg: "h-12 px-6 text-base",
    };

    return (
      <button
        ref={ref}
        disabled={disabled || isLoading}
        className={twMerge(
          clsx(baseStyles, variantStyles[variant], sizeStyles[size], className)
        )}
        {...props}
      >
        {isLoading && (
          <svg
            className="animate-spin -ml-1 mr-2 h-4 w-4 text-current"
            xmlns="http://www.w3.org/2000/svg"
            fill="none"
            viewBox="0 0 24 24"
          >
            <circle
              className="opacity-25"
              cx="12"
              cy="12"
              r="10"
              stroke="currentColor"
              strokeWidth="4"
            />
            <path
              className="opacity-75"
              fill="currentColor"
              d="M4 12a8 8 0 018-8v8H4z"
            />
          </svg>
        )}
        {children}
      </button>
    );
  }
);

Button.displayName = "Button";
