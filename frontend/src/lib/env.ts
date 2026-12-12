import { z } from "zod";

const envSchema = z.object({
  // Server-side internal backend URL for Next.js BFF handlers
  BACKEND_INTERNAL_URL: z
    .string()
    .url()
    .default("http://localhost:8000"),

  // Client-accessible URLs
  NEXT_PUBLIC_API_URL: z
    .string()
    .url()
    .default("http://localhost:8000"),

  NEXT_PUBLIC_APP_URL: z
    .string()
    .url()
    .default("http://localhost:3000"),

  // Feature Flag: Co-STORM lab visibility
  NEXT_PUBLIC_ENABLE_COSTORM_LAB: z
    .enum(["true", "false"])
    .default("false")
    .transform((val) => val === "true"),

  NODE_ENV: z
    .enum(["development", "test", "production"])
    .default("development"),

  // Explicit local-production verification opt-in.
  // When "true", permits localhost BACKEND_INTERNAL_URL during production-mode
  // builds and local production-server verification. Must not be set in actual
  // production deployments. Process-scoped only; never persisted in .env.
  AXIOM_LOCAL_VERIFY: z.enum(["true", "false"]).default("false"),
});

export type Env = z.infer<typeof envSchema>;

function validateEnv(): Env {
  const result = envSchema.safeParse({
    BACKEND_INTERNAL_URL: process.env.BACKEND_INTERNAL_URL,
    NEXT_PUBLIC_API_URL: process.env.NEXT_PUBLIC_API_URL,
    NEXT_PUBLIC_APP_URL: process.env.NEXT_PUBLIC_APP_URL,
    NEXT_PUBLIC_ENABLE_COSTORM_LAB: process.env.NEXT_PUBLIC_ENABLE_COSTORM_LAB,
    NODE_ENV: process.env.NODE_ENV,
    AXIOM_LOCAL_VERIFY: process.env.AXIOM_LOCAL_VERIFY,
  });

  if (!result.success) {
    console.error(
      "Invalid environment configuration:",
      result.error.issues.map((issue) => issue.path.join("."))
    );
    throw new Error("Invalid environment configuration");
  }

  return result.data;
}

export const env = validateEnv();

// Production safety: reject localhost/default backend URL in production.
// The BFF proxy routes use BACKEND_INTERNAL_URL server-side to connect to the
// FastAPI backend. Silently falling back to localhost in production would cause
// all API and SSE requests to fail with connection refused.
//
// This check is intentionally NOT executed at module level. Executing it here
// would break Next.js production builds when verifying locally with a localhost
// backend, because Next.js imports server modules during page-data collection
// with NODE_ENV=production. Call assertProductionBackendConfig() only from
// the production-server startup boundary.
export function assertProductionBackendConfig(): void {
  if (env.NODE_ENV !== "production") {
    return;
  }

  // Explicit local verification opt-in for local production-mode verification.
  // Never set this in actual production deployments.
  if (env.AXIOM_LOCAL_VERIFY === "true") {
    return;
  }

  const backendUrl = env.BACKEND_INTERNAL_URL;
  const hostname = backendUrl ? new URL(backendUrl).hostname.toLowerCase() : "";
  const isLocalhost =
    !hostname ||
    hostname === "localhost" ||
    hostname.endsWith(".localhost") ||
    hostname === "127.0.0.1" ||
    hostname.startsWith("127.") ||
    hostname === "0.0.0.0" ||
    hostname === "[::1]";
  if (isLocalhost) {
    throw new Error(
      "Production configuration error: BACKEND_INTERNAL_URL must resolve to a non-localhost backend URL."
    );
  }
}
