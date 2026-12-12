export interface WorkspaceNavigationTarget {
  pathname: string;
  hash: string;
  href: string;
  exact?: boolean;
  subtree?: boolean;
  expectedHash?: string;
  excludedPaths?: string[];
}

export function isWorkspaceNavigationItemActive({
  pathname,
  hash,
  href,
  exact = false,
  subtree = false,
  expectedHash,
  excludedPaths = [],
}: WorkspaceNavigationTarget): boolean {
  if (expectedHash) {
    const basePath = href.slice(0, href.indexOf("#"));
    return pathname === basePath && hash === expectedHash;
  }

  if (exact) return pathname === href;

  const matchesPath = pathname === href || (subtree && pathname.startsWith(`${href}/`));
  if (!matchesPath) return false;

  return !excludedPaths.some((excludedPath) =>
    pathname === excludedPath || pathname.startsWith(`${excludedPath}/`)
  );
}
