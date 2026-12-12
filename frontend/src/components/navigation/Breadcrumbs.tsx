import Link from "next/link";

export interface BreadcrumbItem {
  label: string;
  href?: string;
}

interface BreadcrumbsProps {
  items: BreadcrumbItem[];
  className?: string;
}

export function Breadcrumbs({ items, className = "" }: BreadcrumbsProps) {
  return (
    <nav aria-label="Breadcrumb" className={`min-w-0 overflow-x-auto ${className}`}>
      <ol className="flex min-w-0 items-center gap-2 whitespace-nowrap text-xs axiom-text-muted">
        {items.map((item, index) => {
          const isCurrent = index === items.length - 1;
          return (
            <li key={`${item.label}-${index}`} className="flex min-w-0 shrink-0 items-center gap-2">
              {index > 0 && <span aria-hidden="true" className="axiom-text-muted-40">/</span>}
              {item.href && !isCurrent ? (
                <Link href={item.href} className="max-w-[12rem] truncate hover:axiom-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus" title={item.label}>
                  {item.label}
                </Link>
              ) : (
                <span aria-current={isCurrent ? "page" : undefined} className={`max-w-[16rem] truncate ${isCurrent ? "font-medium axiom-text-primary" : ""}`} title={item.label}>
                  {item.label}
                </span>
              )}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
