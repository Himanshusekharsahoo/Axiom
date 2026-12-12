import { describe, it, expect } from "vitest";
import { getSafeRedirectPath } from "@/lib/safe-redirect";

describe("getSafeRedirectPath (F02)", () => {
  describe("valid internal redirects", () => {
    it("accepts root path", () => {
      expect(getSafeRedirectPath("/")).toBe("/");
    });

    it("accepts internal relative path", () => {
      expect(getSafeRedirectPath("/workspaces")).toBe("/workspaces");
    });

    it("accepts path with query parameters", () => {
      expect(getSafeRedirectPath("/workspaces?tab=docs")).toBe("/workspaces?tab=docs");
    });

    it("accepts path with fragment", () => {
      expect(getSafeRedirectPath("/workspaces#section")).toBe("/workspaces#section");
    });

    it("accepts path with query and fragment", () => {
      expect(getSafeRedirectPath("/workspaces?tab=docs#section")).toBe("/workspaces?tab=docs#section");
    });

    it("preserves path exactly", () => {
      expect(getSafeRedirectPath("/a/b/c")).toBe("/a/b/c");
    });
  });

  describe("rejects external URLs", () => {
    it("rejects http external URL", () => {
      expect(getSafeRedirectPath("http://evil.com/")).toBe("/workspaces");
    });

    it("rejects https external URL", () => {
      expect(getSafeRedirectPath("https://evil.com/")).toBe("/workspaces");
    });

    it("rejects ftp external URL", () => {
      expect(getSafeRedirectPath("ftp://evil.com/")).toBe("/workspaces");
    });

    it("rejects javascript: URL", () => {
      expect(getSafeRedirectPath("javascript:alert(1)")).toBe("/workspaces");
    });

    it("rejects data: URL", () => {
      expect(getSafeRedirectPath("data:text/html,<script>alert(1)</script>")).toBe("/workspaces");
    });
  });

  describe("rejects protocol-relative and malformed URLs", () => {
    it("rejects protocol-relative URL", () => {
      expect(getSafeRedirectPath("//evil.com/")).toBe("/workspaces");
    });

    it("rejects double-slash path", () => {
      expect(getSafeRedirectPath("//evil.com")).toBe("/workspaces");
    });

    it("rejects backslash path", () => {
      expect(getSafeRedirectPath("\\\\evil.com")).toBe("/workspaces");
    });

    it("rejects single backslash path", () => {
      expect(getSafeRedirectPath("\\evil.com")).toBe("/workspaces");
    });
  });

  describe("rejects encoded bypass attempts", () => {
    it("rejects URL-encoded external URL", () => {
      expect(getSafeRedirectPath("/%2F%2Fevil.com")).toBe("/workspaces");
    });

    it("rejects encoded protocol", () => {
      expect(getSafeRedirectPath("http:%2F%2Fevil.com")).toBe("/workspaces");
    });
  });

  describe("handles missing or empty values", () => {
    it("returns fallback for null", () => {
      expect(getSafeRedirectPath(null)).toBe("/workspaces");
    });

    it("returns fallback for undefined", () => {
      expect(getSafeRedirectPath(undefined)).toBe("/workspaces");
    });

    it("returns fallback for empty string", () => {
      expect(getSafeRedirectPath("")).toBe("/workspaces");
    });

    it("returns fallback for whitespace-only string", () => {
      expect(getSafeRedirectPath("   ")).toBe("/workspaces");
    });
  });

  describe("handles control characters", () => {
    it("rejects path with newline", () => {
      expect(getSafeRedirectPath("/workspaces\n")).toBe("/workspaces");
    });

    it("rejects path with carriage return", () => {
      expect(getSafeRedirectPath("/workspaces\r")).toBe("/workspaces");
    });

    it("rejects path with tab", () => {
      expect(getSafeRedirectPath("/workspaces\t")).toBe("/workspaces");
    });
  });
});