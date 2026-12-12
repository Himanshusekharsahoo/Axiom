import * as React from "react";
import { clsx } from "clsx";
import { twMerge } from "tailwind-merge";
import { AlertCircle, CheckCircle2, Info, XCircle } from "lucide-react";

export interface AlertProps extends React.HTMLAttributes<HTMLDivElement> {
  variant?: "info" | "success" | "warning" | "danger";
  title?: string;
}

export function Alert({
  className,
  variant = "info",
  title,
  children,
  ...props
}: AlertProps) {
  const variantStyles = {
    info: "border-[color:var(--axiom-execution-active-border,#1e3a8a)] bg-[color:var(--axiom-execution-active-background,#172554)] text-[color:var(--axiom-execution-active-text,#bfdbfe)]",
    success:
      "border-[color:var(--axiom-success-border,#064e3b)] bg-[color:var(--axiom-success-background,#022c22)] text-[color:var(--axiom-success-text,#a7f3d0)]",
    warning:
      "border-[color:var(--axiom-warning-border,#78350f)] bg-[color:var(--axiom-warning-background,#451a03)] text-[color:var(--axiom-warning-text,#fde68a)]",
    danger:
      "border-[color:var(--axiom-error-border,#7f1d1d)] bg-[color:var(--axiom-error-background,#450a0a)] text-[color:var(--axiom-error-text,#fecaca)]",
  };

  const icons = {
    info: <Info className="h-5 w-5 text-[color:var(--axiom-execution-active-text,#60a5fa)] flex-shrink-0" />,
    success: (
      <CheckCircle2 className="h-5 w-5 text-[color:var(--axiom-success-text,#34d399)] flex-shrink-0" />
    ),
    warning: (
      <AlertCircle className="h-5 w-5 text-[color:var(--axiom-warning-text,#fbbf24)] flex-shrink-0" />
    ),
    danger: <XCircle className="h-5 w-5 text-[color:var(--axiom-error-text,#f87171)] flex-shrink-0" />,
  };

  return (
    <div
      className={twMerge(
        clsx(
          "flex gap-3 rounded-lg border p-4 text-sm shadow-sm",
          variantStyles[variant],
          className
        )
      )}
      role="alert"
      {...props}
    >
      {icons[variant]}
      <div className="space-y-1">
        {title && <h5 className="font-semibold tracking-tight">{title}</h5>}
        <div className="text-sm opacity-90">{children}</div>
      </div>
    </div>
  );
}
