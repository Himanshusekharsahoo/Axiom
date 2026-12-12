import React from "react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { AxiomAuth } from "@/components/auth/AxiomAuth";
import { authApi } from "@/lib/api/auth";
import { useAuthStore } from "@/lib/auth-store";

const pushMock = vi.fn();
const replaceMock = vi.fn();

vi.mock("next/navigation", () => ({
  useRouter: () => ({
    push: pushMock,
    replace: replaceMock,
  }),
  useSearchParams: () => new URLSearchParams(),
}));

vi.mock("@/lib/api/auth", () => ({
  authApi: {
    login: vi.fn(),
    register: vi.fn(),
    startGoogleAuth: vi.fn(),
  },
}));

describe("AxiomAuth Component", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useAuthStore.getState().clearSession();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("renders sign-in form by default", () => {
    render(<AxiomAuth initialMode="signin" />);

    expect(screen.getByRole("heading", { name: /Sign in to AXIOM/i })).toBeDefined();
    expect(screen.getByPlaceholderText(/name@domain.com/i)).toBeDefined();
    expect(screen.getByPlaceholderText(/^Enter your password$/i)).toBeDefined();
    expect(screen.queryByPlaceholderText(/Re-enter your password/i)).toBeNull();
    expect(screen.getByRole("button", { name: /Sign in/i })).toBeDefined();
  });

  it("renders a safe security outcome notice using the existing authentication message style", () => {
    render(<AxiomAuth initialMode="signin" initialNotice="This browser was signed out, but server-side session revocation could not be confirmed." />);
    expect(screen.getByRole("status").textContent).toContain("server-side session revocation could not be confirmed");
  });

  it("toggles to sign-up mode and reveals confirm password field", () => {
    render(<AxiomAuth initialMode="signin" />);

    const toggleBtn = screen.getByRole("button", { name: /Create Account/i });
    fireEvent.click(toggleBtn);

    expect(screen.getByRole("heading", { name: /Create your AXIOM account/i })).toBeDefined();
    expect(screen.getByPlaceholderText(/Re-enter your password/i)).toBeDefined();
    expect(screen.getByRole("button", { name: /Create account/i })).toBeDefined();
  });

  it("validates password matching in sign-up mode", async () => {
    render(<AxiomAuth initialMode="signup" />);

    const emailInput = screen.getByPlaceholderText(/name@domain.com/i);
    const passwordInput = screen.getByPlaceholderText(/^Enter your password$/i);
    const confirmPasswordInput = screen.getByPlaceholderText(/Re-enter your password/i);

    fireEvent.change(emailInput, { target: { value: "test@example.com" } });
    fireEvent.change(passwordInput, { target: { value: "password123" } });
    fireEvent.change(confirmPasswordInput, { target: { value: "different123" } });

    expect(screen.getByText(/Passwords don't match/i)).toBeDefined();

    const submitBtn = screen.getByRole("button", { name: /Create account/i });
    fireEvent.click(submitBtn);

    await waitFor(() => {
      expect(screen.getByText(/Passwords do not match/i)).toBeDefined();
    });

    expect(authApi.register).not.toHaveBeenCalled();
  });

  it("enforces minimum 8 character password in sign-up mode", async () => {
    render(<AxiomAuth initialMode="signup" />);

    const emailInput = screen.getByPlaceholderText(/name@domain.com/i);
    const passwordInput = screen.getByPlaceholderText(/^Enter your password$/i);
    const confirmPasswordInput = screen.getByPlaceholderText(/Re-enter your password/i);

    fireEvent.change(emailInput, { target: { value: "test@example.com" } });
    fireEvent.change(passwordInput, { target: { value: "short" } });
    fireEvent.change(confirmPasswordInput, { target: { value: "short" } });

    const submitBtn = screen.getByRole("button", { name: /Create account/i });
    fireEvent.click(submitBtn);

    await waitFor(() => {
      expect(screen.getByText(/Password must be at least 8 characters long/i)).toBeDefined();
    });

    expect(authApi.register).not.toHaveBeenCalled();
  });

  it("submits login credentials to BFF and updates auth store on success", async () => {
    const mockUser = {
      id: "u-123",
      email: "user@axiom.ai",
      full_name: "Research Lead",
      role: "admin",
      is_active: true,
      created_at: new Date().toISOString(),
    };

    vi.mocked(authApi.login).mockResolvedValueOnce({
      access_token: "jwt-test-token",
      expires_in: 900,
      user: mockUser,
    });

    const onSuccessMock = vi.fn();
    render(<AxiomAuth initialMode="signin" onSuccess={onSuccessMock} returnTo="/workspaces" />);

    const emailInput = screen.getByPlaceholderText(/name@domain.com/i);
    const passwordInput = screen.getByPlaceholderText(/^Enter your password$/i);

    fireEvent.change(emailInput, { target: { value: "user@axiom.ai" } });
    fireEvent.change(passwordInput, { target: { value: "SecurePass123!" } });

    const submitBtn = screen.getByRole("button", { name: /Sign in/i });
    fireEvent.click(submitBtn);

    await waitFor(() => {
      expect(authApi.login).toHaveBeenCalledWith({
        email: "user@axiom.ai",
        password: "SecurePass123!",
      });
      expect(onSuccessMock).toHaveBeenCalled();
    });

    const storeState = useAuthStore.getState();
    expect(storeState.isAuthenticated).toBe(true);
    expect(storeState.accessToken).toBe("jwt-test-token");
    expect(storeState.user?.email).toBe("user@axiom.ai");
  });

  it("displays server error message on login failure", async () => {
    vi.mocked(authApi.login).mockRejectedValueOnce(new Error("Invalid email or password"));

    render(<AxiomAuth initialMode="signin" />);

    const emailInput = screen.getByPlaceholderText(/name@domain.com/i);
    const passwordInput = screen.getByPlaceholderText(/^Enter your password$/i);

    fireEvent.change(emailInput, { target: { value: "wrong@example.com" } });
    fireEvent.change(passwordInput, { target: { value: "wrongpass" } });

    const submitBtn = screen.getByRole("button", { name: /Sign in/i });
    fireEvent.click(submitBtn);

    await waitFor(() => {
      expect(screen.getByRole("alert")).toBeDefined();
      expect(screen.getByText(/Invalid email or password/i)).toBeDefined();
    });

    expect(useAuthStore.getState().isAuthenticated).toBe(false);
  });

  it("executes registration and subsequent automatic login", async () => {
    const mockUser = {
      id: "u-new",
      email: "newuser@axiom.ai",
      full_name: null,
      is_active: true,
      created_at: new Date().toISOString(),
    };

    vi.mocked(authApi.register).mockResolvedValueOnce(mockUser);
    vi.mocked(authApi.login).mockResolvedValueOnce({
      access_token: "jwt-auto-login-token",
      expires_in: 900,
      user: mockUser,
    });

    const onSuccessMock = vi.fn();
    render(<AxiomAuth initialMode="signup" onSuccess={onSuccessMock} />);

    const emailInput = screen.getByPlaceholderText(/name@domain.com/i);
    const passwordInput = screen.getByPlaceholderText(/^Enter your password$/i);
    const confirmPasswordInput = screen.getByPlaceholderText(/Re-enter your password/i);

    fireEvent.change(emailInput, { target: { value: "newuser@axiom.ai" } });
    fireEvent.change(passwordInput, { target: { value: "NewSecurePass123!" } });
    fireEvent.change(confirmPasswordInput, { target: { value: "NewSecurePass123!" } });

    const submitBtn = screen.getByRole("button", { name: /Create account/i });
    fireEvent.click(submitBtn);

    await waitFor(() => {
      expect(authApi.register).toHaveBeenCalledWith({
        email: "newuser@axiom.ai",
        password: "NewSecurePass123!",
      });
      expect(authApi.login).toHaveBeenCalledWith({
        email: "newuser@axiom.ai",
        password: "NewSecurePass123!",
      });
      expect(onSuccessMock).toHaveBeenCalled();
    });

    expect(useAuthStore.getState().isAuthenticated).toBe(true);
    expect(useAuthStore.getState().accessToken).toBe("jwt-auto-login-token");
  });

  it("initiates Google OAuth login, shows loading state, prevents repeated clicks, and redirects", async () => {
    const assignMock = vi.fn();
    Object.defineProperty(window, "location", {
      value: { ...window.location, assign: assignMock },
      writable: true,
    });

    let resolveStart!: (value: { authorization_url: string }) => void;
    vi.mocked(authApi.startGoogleAuth).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveStart = resolve;
        })
    );

    render(<AxiomAuth initialMode="signin" returnTo="/workspaces" />);

    const googleBtn = screen.getByRole("button", { name: /Continue with Google/i });
    fireEvent.click(googleBtn);
    fireEvent.click(googleBtn);

    expect(authApi.startGoogleAuth).toHaveBeenCalledTimes(1);
    expect(authApi.startGoogleAuth).toHaveBeenCalledWith({
      mode: "signin",
      returnTo: "/workspaces",
    });
    expect((googleBtn as HTMLButtonElement).disabled).toBe(true);

    resolveStart({ authorization_url: "https://accounts.google.com/o/oauth2/v2/auth?state=abc" });

    await waitFor(() => {
      expect(assignMock).toHaveBeenCalledWith(
        "https://accounts.google.com/o/oauth2/v2/auth?state=abc"
      );
    });
  });

  it("initiates Google OAuth signup from Create Account mode", async () => {
    const assignMock = vi.fn();
    Object.defineProperty(window, "location", {
      value: { ...window.location, assign: assignMock },
      writable: true,
    });

    vi.mocked(authApi.startGoogleAuth).mockResolvedValueOnce({
      authorization_url: "https://accounts.google.com/o/oauth2/v2/auth?state=signup-state",
    });

    render(<AxiomAuth initialMode="signup" returnTo="/workspaces" />);

    const googleSignupBtn = screen.getByRole("button", { name: /Sign up with Google/i });
    fireEvent.click(googleSignupBtn);

    await waitFor(() => {
      expect(authApi.startGoogleAuth).toHaveBeenCalledWith({
        mode: "signup",
        returnTo: "/workspaces",
      });
      expect(assignMock).toHaveBeenCalledWith(
        "https://accounts.google.com/o/oauth2/v2/auth?state=signup-state"
      );
    });
  });

  it("offers only supported authentication options in Login and Register modes", () => {
    const { rerender } = render(<AxiomAuth initialMode="signin" />);

    expect(screen.getByRole("button", { name: /Continue with Google/i })).toBeDefined();
    expect(screen.queryByText(/SSO|Workspace authentication/i)).toBeNull();
    expect(screen.queryByText(/shared research workspace/i)).toBeNull();

    rerender(<AxiomAuth initialMode="signup" />);

    expect(screen.getByRole("button", { name: /Sign up with Google/i })).toBeDefined();
    expect(screen.queryByText(/SSO|Workspace authentication/i)).toBeNull();
    expect(screen.queryByText(/shared research workspace/i)).toBeNull();
  });
});
