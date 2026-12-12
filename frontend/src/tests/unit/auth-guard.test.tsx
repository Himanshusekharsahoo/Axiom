import React from "react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { AuthGuard } from "@/components/auth/AuthGuard";
import { useAuthStore } from "@/lib/auth-store";

// Mock next/navigation
const mockReplace = vi.fn();
vi.mock("next/navigation", () => ({
  useRouter: () => ({
    replace: mockReplace,
    push: vi.fn(),
  }),
  usePathname: () => "/workspaces",
}));

describe("AuthGuard Component", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("withholds protected content and renders nothing while isInitializing is true", () => {
    useAuthStore.setState({
      isInitializing: true,
      isAuthenticated: false,
      user: null,
      accessToken: null,
      expiresAt: null,
    });

    const { container } = render(
      <AuthGuard>
        <div data-testid="protected-content">Secret Research Data</div>
      </AuthGuard>
    );

    // Protected children are NOT rendered
    expect(screen.queryByTestId("protected-content")).toBeNull();
    // Container is empty (no visible loader)
    expect(container.firstChild).toBeNull();
  });

  it("renders custom fallback while isInitializing is true if explicitly supplied", () => {
    useAuthStore.setState({
      isInitializing: true,
      isAuthenticated: false,
    });

    render(
      <AuthGuard fallback={<div data-testid="custom-fallback">Custom Loading</div>}>
        <div data-testid="protected-content">Secret Research Data</div>
      </AuthGuard>
    );

    expect(screen.getByTestId("custom-fallback")).toBeDefined();
    expect(screen.queryByTestId("protected-content")).toBeNull();
  });

  it("reveals protected children when authenticated and isInitializing is false", () => {
    useAuthStore.setState({
      isInitializing: false,
      isAuthenticated: true,
      user: {
        id: "user-1",
        email: "test@axiom.dev",
        full_name: "Test User",
        role: "admin",
        is_active: true,
        created_at: new Date().toISOString(),
      },
      accessToken: "mock-token",
      expiresAt: Date.now() + 3600000,
    });

    render(
      <AuthGuard>
        <div data-testid="protected-content">Secret Research Data</div>
      </AuthGuard>
    );

    expect(screen.getByTestId("protected-content")).toBeDefined();
    expect(screen.getByText("Secret Research Data")).toBeDefined();
  });

  it("redirects to /login when unauthenticated and isInitializing is false", async () => {
    useAuthStore.setState({
      isInitializing: false,
      isAuthenticated: false,
      user: null,
      accessToken: null,
      expiresAt: null,
    });

    const { container } = render(
      <AuthGuard>
        <div data-testid="protected-content">Secret Research Data</div>
      </AuthGuard>
    );

    expect(screen.queryByTestId("protected-content")).toBeNull();
    expect(container.firstChild).toBeNull();

    await waitFor(() => {
      expect(mockReplace).toHaveBeenCalledWith("/login?returnTo=%2Fworkspaces");
    });
  });
});
