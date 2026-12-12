import { readFileSync } from "node:fs";
import { join } from "node:path";
import { PHASE_PRODUCTION_SERVER } from "next/constants";
import { assertProductionBackendConfig, env } from "./env";

type Rewrite = { source?: unknown; destination?: unknown };
type RoutesManifest = { rewrites?: unknown };

function isRewrite(value: unknown): value is Rewrite {
  return typeof value === "object" && value !== null;
}

export function assertEffectiveBackendRewrite(
  manifest: unknown,
  backendInternalUrl: string
): void {
  if (typeof manifest !== "object" || manifest === null) {
    throw new Error("Production configuration error: routes manifest is invalid.");
  }

  const rewrites = (manifest as RoutesManifest).rewrites;
  const sections =
    Array.isArray(rewrites)
      ? [rewrites]
      : typeof rewrites === "object" && rewrites !== null
        ? Object.values(rewrites)
        : [];
  const rules = sections.filter(Array.isArray).flat() as unknown[];
  const matches = rules.filter(
    (rule): rule is Rewrite => isRewrite(rule) && rule.source === "/api/v1/:path*"
  );
  const expected = `${backendInternalUrl.replace(/\/+$/, "")}/api/v1/:path*`;

  if (matches.length !== 1 || matches[0].destination !== expected) {
    throw new Error(
      "Production configuration error: built backend routing does not match runtime configuration."
    );
  }
}

/**
 * Assert production configuration at server startup.
 *
 * Called only for Next.js's production-server config phase, before requests
 * are served. This is deliberately NOT
 * called at module level in env.ts, because Next.js imports server modules
 * during page-data collection with NODE_ENV=production, which would break
 * local production-mode build verification when using a localhost backend.
 *
 * The AXIOM_LOCAL_VERIFY environment variable (process-scoped, never persisted
 * in .env) permits localhost BACKEND_INTERNAL_URL during local production-mode
 * verification only. It must not be set in actual production deployments.
 */
export function assertStartupConfig(): void {
  assertProductionBackendConfig();
  const manifestPath = join(process.cwd(), ".next", "routes-manifest.json");
  let manifest: unknown;
  try {
    manifest = JSON.parse(readFileSync(manifestPath, "utf8")) as unknown;
  } catch {
    throw new Error(
      "Production configuration error: built backend routing configuration is missing or invalid."
    );
  }
  assertEffectiveBackendRewrite(manifest, env.BACKEND_INTERNAL_URL);
}

export function assertStartupConfigForPhase(
  phase: string,
  validate: () => void = assertStartupConfig
): void {
  if (phase === PHASE_PRODUCTION_SERVER) validate();
}
