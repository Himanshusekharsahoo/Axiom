import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";

const envModulePath = "@/lib/env";

type EnvModule = {
  env: {
    NODE_ENV: string;
    BACKEND_INTERNAL_URL: string;
    AXIOM_LOCAL_VERIFY: boolean;
  };
  assertProductionBackendConfig: () => void;
};

// Helper to load env module with specific environment variables.
// Returns the module's exports after resetting the module cache.
async function loadEnvModule(envOverrides: Record<string, string | undefined>) {
  // Save original values
  const originals: Record<string, string | undefined> = {};
  for (const key of Object.keys(envOverrides)) {
    originals[key] = process.env[key];
    if (envOverrides[key] === undefined) {
      delete process.env[key];
    } else {
      process.env[key] = envOverrides[key];
    }
  }

  // Reset the module cache so env.ts re-evaluates with new env vars
  vi.resetModules();

  const mod = (await vi.importActual(
    envModulePath
  )) as unknown as EnvModule;

  // Restore original values
  for (const key of Object.keys(originals)) {
    if (originals[key] === undefined) {
      delete process.env[key];
    } else {
      process.env[key] = originals[key];
    }
  }
  vi.resetModules();

  return mod;
}

describe("Environment validation (env.ts)", () => {
  beforeEach(() => {
    vi.resetModules();
  });

  afterEach(() => {
    vi.resetModules();
  });

  describe("assertProductionBackendConfig", () => {
    it("allows localhost backend in non-production environments", async () => {
      const mod = await loadEnvModule({
        NODE_ENV: "development",
        BACKEND_INTERNAL_URL: "http://localhost:8000",
        AXIOM_LOCAL_VERIFY: "false",
      });
      expect(() => mod.assertProductionBackendConfig()).not.toThrow();
    });

    it("allows localhost backend in test environment", async () => {
      const mod = await loadEnvModule({
        NODE_ENV: "test",
        BACKEND_INTERNAL_URL: "http://localhost:8000",
        AXIOM_LOCAL_VERIFY: "false",
      });
      expect(() => mod.assertProductionBackendConfig()).not.toThrow();
    });

    it("allows non-localhost backend in production", async () => {
      const mod = await loadEnvModule({
        NODE_ENV: "production",
        BACKEND_INTERNAL_URL: "https://api.example.com",
        AXIOM_LOCAL_VERIFY: "false",
      });
      expect(() => mod.assertProductionBackendConfig()).not.toThrow();
    });

    it("allows localhost backend in production when AXIOM_LOCAL_VERIFY=true", async () => {
      const mod = await loadEnvModule({
        NODE_ENV: "production",
        BACKEND_INTERNAL_URL: "http://localhost:8000",
        AXIOM_LOCAL_VERIFY: "true",
      });
      expect(() => mod.assertProductionBackendConfig()).not.toThrow();
    });

    it("rejects localhost backend in production without AXIOM_LOCAL_VERIFY", async () => {
      const mod = await loadEnvModule({
        NODE_ENV: "production",
        BACKEND_INTERNAL_URL: "http://localhost:8000",
        AXIOM_LOCAL_VERIFY: "false",
      });
      expect(() => mod.assertProductionBackendConfig()).toThrow(
        "Production configuration error"
      );
    });

    it("rejects 127.0.0.1 backend in production without AXIOM_LOCAL_VERIFY", async () => {
      const mod = await loadEnvModule({
        NODE_ENV: "production",
        BACKEND_INTERNAL_URL: "http://127.0.0.1:8000",
        AXIOM_LOCAL_VERIFY: "false",
      });
      expect(() => mod.assertProductionBackendConfig()).toThrow(
        "Production configuration error"
      );
    });

    it("rejects 0.0.0.0 backend in production without AXIOM_LOCAL_VERIFY", async () => {
      const mod = await loadEnvModule({
        NODE_ENV: "production",
        BACKEND_INTERNAL_URL: "http://0.0.0.0:8000",
        AXIOM_LOCAL_VERIFY: "false",
      });
      expect(() => mod.assertProductionBackendConfig()).toThrow(
        "Production configuration error"
      );
    });

    it("rejects unset backend URL in production", async () => {
      const mod = await loadEnvModule({
        NODE_ENV: "production",
        BACKEND_INTERNAL_URL: undefined,
        AXIOM_LOCAL_VERIFY: "false",
      });
      expect(() => mod.assertProductionBackendConfig()).toThrow(
        "Production configuration error"
      );
    });

    it("does not implicitly activate local verification when AXIOM_LOCAL_VERIFY is absent", async () => {
      const mod = await loadEnvModule({
        NODE_ENV: "production",
        BACKEND_INTERNAL_URL: "http://localhost:8000",
        AXIOM_LOCAL_VERIFY: undefined,
      });
      expect(() => mod.assertProductionBackendConfig()).toThrow(
        "Production configuration error"
      );
    });

    it("rejects malformed backend URL via schema validation", async () => {
      // validateEnv throws during module import for invalid URL
      await expect(
        loadEnvModule({
          NODE_ENV: "production",
          BACKEND_INTERNAL_URL: "not-a-url",
          AXIOM_LOCAL_VERIFY: "false",
        })
      ).rejects.toThrow();
    });
  });

  describe("env exports", () => {
    it("exposes env object with expected shape", async () => {
      const mod = await loadEnvModule({
        NODE_ENV: "development",
        BACKEND_INTERNAL_URL: "http://localhost:8000",
        NEXT_PUBLIC_API_URL: "http://localhost:8000",
        NEXT_PUBLIC_APP_URL: "http://localhost:3000",
        NEXT_PUBLIC_ENABLE_COSTORM_LAB: "false",
        AXIOM_LOCAL_VERIFY: "false",
      });
      expect(mod.env.NODE_ENV).toBe("development");
      expect(mod.env.BACKEND_INTERNAL_URL).toBe("http://localhost:8000");
      expect(mod.env.AXIOM_LOCAL_VERIFY).toBe("false");
    });

    it("defaults AXIOM_LOCAL_VERIFY to false", async () => {
      const mod = await loadEnvModule({
        NODE_ENV: "production",
        BACKEND_INTERNAL_URL: "https://api.example.com",
        AXIOM_LOCAL_VERIFY: undefined,
      });
      expect(mod.env.AXIOM_LOCAL_VERIFY).toBe("false");
    });

    it("invalid AXIOM_LOCAL_VERIFY value is safely inactive", async () => {
      // Invalid enum value causes schema validation to throw at module load
      const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
      await expect(
        loadEnvModule({
          NODE_ENV: "production",
          BACKEND_INTERNAL_URL: "http://localhost:8000",
          AXIOM_LOCAL_VERIFY: "invalid-value",
        })
      ).rejects.toThrow("Invalid environment configuration");
      expect(JSON.stringify(errorSpy.mock.calls)).not.toContain("invalid-value");
      errorSpy.mockRestore();
    });
  });
});
