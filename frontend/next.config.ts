import type { NextConfig } from "next";
import { assertStartupConfigForPhase } from "./src/lib/startup-validation";

const isProduction = process.env.NODE_ENV === "production";

// Production CSP removes 'unsafe-eval' (Next.js production builds are
// pre-compiled and do not require it). 'unsafe-inline' is retained because
// removing it would require nonce-based script sourcing, which is a broader
// architectural change affecting all inline event handlers across client
// components. Production browser traffic uses same-origin BFF routes, so
// backend localhost origins are allowed only during local development.
const cspHeader = `\n  default-src 'self';\n  script-src 'self'${isProduction ? "" : " 'unsafe-eval'"} 'unsafe-inline';\n  style-src 'self' 'unsafe-inline';\n  img-src 'self' blob: data:;\n  font-src 'self';\n  connect-src 'self'${isProduction ? "" : " http://localhost:8000 http://127.0.0.1:8000"};\n  frame-ancestors 'none';\n  object-src 'none';\n  base-uri 'self';\n  form-action 'self';\n`.replace(/\s{2,}/g, " ").trim();

export default function nextConfig(phase: string): NextConfig {
  assertStartupConfigForPhase(phase);

  return {
    reactStrictMode: true,
    poweredByHeader: false,
    async rewrites() {
      const backendUrl = (process.env.BACKEND_INTERNAL_URL || "http://localhost:8000").replace(/\/+$/, "");
      return [
        {
          source: "/api/v1/:path*",
          destination: `${backendUrl}/api/v1/:path*`,
        },
      ];
    },
    async headers() {
      return [
        {
          source: "/:path*",
          headers: [
            ...(isProduction
              ? [{ key: "Strict-Transport-Security", value: "max-age=31536000" }]
              : []),
            { key: "X-Frame-Options", value: "DENY" },
            { key: "X-Content-Type-Options", value: "nosniff" },
            { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
            { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
            { key: "Content-Security-Policy", value: cspHeader },
          ],
        },
        {
          source: "/api/auth/:path*",
          headers: [
            { key: "Cache-Control", value: "no-store, no-cache, must-revalidate" },
          ],
        },
      ];
    },
  };
}
