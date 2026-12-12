"use client";

import { useLayoutEffect, useState, type RefObject } from "react";

export interface PortalThemeScope {
  scoped: boolean;
  theme?: string;
}

function readScope(trigger: HTMLElement | null): { element: HTMLElement | null; state: PortalThemeScope } {
  const scope = trigger?.closest<HTMLElement>(".axiom-design-scope, [data-axiom-theme]") ?? null;
  return {
    element: scope,
    state: {
      scoped: Boolean(scope?.classList.contains("axiom-design-scope")),
      theme: scope?.getAttribute("data-axiom-theme") ?? undefined,
    },
  };
}

/**
 * Resolves and tracks the closest `.axiom-design-scope` / `[data-axiom-theme]`
 * ancestor for portalled menus rendered into `document.body`.
 */
export function usePortalThemeScope(open: boolean, triggerRef: RefObject<HTMLElement | null>): PortalThemeScope {
  const [themeScope, setThemeScope] = useState<PortalThemeScope>({ scoped: false });

  useLayoutEffect(() => {
    if (!open) return;

    const { element, state } = readScope(triggerRef.current);
    setThemeScope(state);

    if (!element || typeof MutationObserver === "undefined") return;
    const observer = new MutationObserver(() => {
      setThemeScope(readScope(triggerRef.current).state);
    });
    observer.observe(element, { attributes: true, attributeFilter: ["data-axiom-theme", "class"] });
    return () => observer.disconnect();
  }, [open, triggerRef]);

  return themeScope;
}
