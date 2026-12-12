import * as React from "react";
import { clsx } from "clsx";
import { twMerge } from "tailwind-merge";

export interface BadgeProps extends React.HTMLAttributes<HTMLSpanElement> {
  variant?: "default" | "success" | "warning" | "danger" | "info";
}

export function Badge({
  className,
  variant = "default",
  children,
  ...props
}: BadgeProps) {
  const variantStyles = {
    default: "bg-[color:var(--axiom-neutral-background,#1e293b)] text-[color:var(--axiom-neutral-text,#e2e8f0)]",
    success: "bg-[color:var(--axiom-success-background,rgb(6_78_59/0.4))] text-[color:var(--axiom-success-text,#6ee7b7)]",
    warning: "bg-[color:var(--axiom-warning-background,rgb(120_53_15/0.4))] text-[color:var(--axiom-warning-text,#fcd34d)]",
    danger: "bg-[color:var(--axiom-error-background,rgb(127_29_29/0.4))] text-[color:var(--axiom-error-text,#fca5a5)]",
    info: "bg-[color:var(--axiom-execution-active-background,rgb(30_58_138/0.4))] text-[color:var(--axiom-execution-active-text,#93c5fd)]",
  };

  return (
    <span
      className={twMerge(
        clsx(
          "inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium",
          variantStyles[variant],
          className
        )
      )}
      {...props}
    >
      {children}
    </span>
  );
}
