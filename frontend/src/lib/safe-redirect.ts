/**
 * Validates and normalizes an internal redirect target to prevent open redirects.
 *
 * Browser-safe: no server-only environment dependencies. Safe for import by
 * client components without pulling in server environment configuration.
 */
export function getSafeRedirectPath(target: string | null | undefined): string {
  if (!target) return "/workspaces";
  const trimmed = target.trim();
  let decoded: string;
  try {
    decoded = decodeURIComponent(trimmed);
  } catch {
    decoded = trimmed;
  }
  if (
    !decoded.startsWith("/") ||
    decoded.startsWith("//") ||
    decoded.startsWith("/\\") ||
    /^[a-zA-Z][a-zA-Z\d+-.]*:/.test(decoded)
  ) {
    return "/workspaces";
  }
  return decoded;
}