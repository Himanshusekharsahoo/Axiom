import React from "react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { GoogleCallbackClient } from "@/components/auth/GoogleCallbackClient";
import { AuthApiError, authApi } from "@/lib/api/auth";
import { useAuthStore } from "@/lib/auth-store";

const replaceMock = vi.fn();
let currentSearchParams = new URLSearchParams();

vi.mock("next/navigation", () => ({
  useRouter: () => ({
    replace: replaceMock,
  }),
  useSearchParams: () => currentSearchParams,
}));

vi.mock("@/lib/api/auth", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api/auth")>("@/lib/api/auth");
  return {
    ...actual,
    authApi: {
      completeGoogleAuth: vi.fn(),
      linkGoogleAccount: vi.fn(),
    },
  };
});

describe("GoogleCallbackClient", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useAuthStore.getState().clearSession();
    currentSearchParams = new URLSearchParams();
  });

  it("exchanges callback code/state, updates auth store, and redirects on success", async () => {
    currentSearchParams = new URLSearchParams("code=auth-code-1&state=oauth-state-1");
    const mockUser = {
      id: "u-google-1",
      email: "google@example.com",
      full_name: "Google Researcher",
      is_active: true,
      is_verified: true,
      created_at: new Date().toISOString(),
    };

    vi.mocked(authApi.completeGoogleAuth).mockResolvedValueOnce({
      user: mockUser,
      access_token: "jwt-google-access",
      expires_in: 900,
      return_to: "/workspaces",
    });

    render(<GoogleCallbackClient />);
    expect(screen.getByText(/Completing Google Sign-In/i)).toBeDefined();

    await waitFor(() => {
      expect(authApi.completeGoogleAuth).toHaveBeenCalledWith({
        code: "auth-code-1",
        state: "oauth-state-1",
      });
      expect(replaceMock).toHaveBeenCalledWith("/workspaces");
    });

    expect(useAuthStore.getState().isAuthenticated).toBe(true);
    expect(useAuthStore.getState().accessToken).toBe("jwt-google-access");
  });

  it("displays clear cancellation message when user cancels Google auth", async () => {
    currentSearchParams = new URLSearchParams("error=access_denied");

    render(<GoogleCallbackClient />);

    await waitFor(() => {
      expect(screen.getByRole("alert").textContent).toContain("Google sign-in was cancelled");
    });
    expect(authApi.completeGoogleAuth).not.toHaveBeenCalled();
  });

  it("displays callback error when state/code validation fails", async () => {
    currentSearchParams = new URLSearchParams("code=bad&state=bad");
    vi.mocked(authApi.completeGoogleAuth).mockRejectedValueOnce(
      new AuthApiError("Invalid or expired OAuth state", {
        code: "INVALID_OAUTH_STATE",
        status: 401,
      })
    );

    render(<GoogleCallbackClient />);

    await waitFor(() => {
      expect(screen.getByRole("alert").textContent).toContain(
        "This Google sign-in attempt expired or could not be validated. Start a new sign-in attempt."
      );
    });
    expect(useAuthStore.getState().isAuthenticated).toBe(false);
  });

  it("requires password confirmation when ACCOUNT_LINK_REQUIRED is returned", async () => {
    currentSearchParams = new URLSearchParams("code=code-link&state=state-link");
    vi.mocked(authApi.completeGoogleAuth).mockRejectedValueOnce(
      new AuthApiError("Account exists", {
        code: "ACCOUNT_LINK_REQUIRED",
        status: 409,
        email: "existing@example.com",
      })
    );

    const mockUser = {
      id: "u-linked-1",
      email: "existing@example.com",
      full_name: "Existing User",
      is_active: true,
      is_verified: true,
      created_at: new Date().toISOString(),
    };

    vi.mocked(authApi.linkGoogleAccount).mockResolvedValueOnce({
      user: mockUser,
      access_token: "jwt-linked-token",
      expires_in: 900,
      return_to: "/workspaces",
    });

    render(<GoogleCallbackClient />);

    await waitFor(() => {
      expect(screen.getByText(/Confirm your AXIOM account/i)).toBeDefined();
      expect(screen.getByText(/existing@example.com/i)).toBeDefined();
    });

    const passwordInput = screen.getByLabelText(/Existing AXIOM Password/i);
    fireEvent.change(passwordInput, { target: { value: "ExistingPass123!" } });
    fireEvent.click(screen.getByRole("button", { name: /Confirm & Link Google Account/i }));

    await waitFor(() => {
      expect(authApi.linkGoogleAccount).toHaveBeenCalledWith({ password: "ExistingPass123!" });
      expect(replaceMock).toHaveBeenCalledWith("/workspaces");
    });
    expect(useAuthStore.getState().isAuthenticated).toBe(true);
  });
});
