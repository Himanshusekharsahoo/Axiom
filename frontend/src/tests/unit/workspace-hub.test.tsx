import React from "react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import WorkspacesPage from "@/app/workspaces/page";
import { AxiomThemeProvider } from "@/components/providers/AxiomThemeProvider";
import { workspacesApi } from "@/lib/api/workspaces";
import { authApi } from "@/lib/api/auth";
import { useAuthStore } from "@/lib/auth-store";
import { useWorkspaceStore } from "@/lib/workspace-store";
import type { Workspace } from "@/types/workspace";

// Mock next/navigation
const mockPush = vi.fn();
vi.mock("next/navigation", () => ({
  useRouter: () => ({
    push: mockPush,
    replace: vi.fn(),
    prefetch: vi.fn(),
  }),
  usePathname: () => "/workspaces",
  useParams: () => ({}),
  useSearchParams: () => new URLSearchParams(),
}));

// Mock AuthGuard to render children directly
vi.mock("@/components/auth/AuthGuard", () => ({
  AuthGuard: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

// Mock telemetry hook to avoid unmocked sub-queries
vi.mock("@/components/workspaces/useWorkspaceTelemetry", () => ({
  useWorkspaceTelemetry: (workspaceId: string) => ({
    sourceCount: workspaceId === "ws-1" ? 12 : 5,
    reportCount: workspaceId === "ws-1" ? 3 : 1,
    isLoading: false,
  }),
}));

const mockWorkspaces: Workspace[] = [
  {
    id: "ws-1",
    name: "Solid-State Battery Supply Chain",
    slug: "solid-state-battery-supply-chain",
    description: "Lithium supply, electrolyte safety, and cell performance modeling.",
    organization_id: null, // Personal / Private
    owner_id: "user-1",
    created_at: "2026-11-10T12:00:00Z",
  },
  {
    id: "ws-2",
    name: "Neuro-Symbolic Reasoning",
    slug: "neuro-symbolic-reasoning",
    description: "Benchmark evaluations combining LLMs with automated theorem provers.",
    organization_id: "org-axiom-rd", // Shared
    owner_id: "user-2",
    created_at: "2026-11-12T15:30:00Z",
  },
  {
    id: "ws-3",
    name: "CRISPR Delivery Vectors",
    slug: "crispr-delivery-vectors",
    description: "Viral vs non-viral nanoparticle delivery efficiencies for gene editing.",
    organization_id: null, // Personal / Private
    owner_id: "user-1",
    created_at: "2026-11-15T09:00:00Z",
  },
];

describe("AXIOM Research Workspaces Hub", () => {
  let queryClient: QueryClient;

  beforeEach(() => {
    vi.clearAllMocks();
    queryClient = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
        mutations: { retry: false },
      },
    });

    useAuthStore.setState({
      user: {
        id: "user-1",
        email: "researcher@axiom.ai",
        full_name: "Elena Vance",
        is_active: true,
        created_at: "2026-11-01T00:00:00Z",
      },
      accessToken: "mock-valid-token",
      isAuthenticated: true,
      isInitializing: false,
    });

    useWorkspaceStore.getState().clear();
    vi.spyOn(authApi, "getPreferences").mockResolvedValue({
      theme_preference: "system",
      max_search_results: 10,
      max_perspective_count: 3,
      is_persisted: true,
      created_at: null,
      updated_at: null,
    });
  });

  const renderComponent = () =>
    render(
      <QueryClientProvider client={queryClient}>
        <AxiomThemeProvider>
          <WorkspacesPage />
        </AxiomThemeProvider>
      </QueryClientProvider>
    );

  it("renders page header, dynamic workspace badge count, and user identity", async () => {
    vi.spyOn(workspacesApi, "listWorkspaces").mockResolvedValue(mockWorkspaces);

    renderComponent();

    // Verify Title & Subtitle
    expect(screen.getByText("Research Workspaces")).toBeDefined();
    expect(
      screen.getByText("Organize your investigations, documents, and reports by research topic.")
    ).toBeDefined();

    // Verify user avatar initials and name
    await waitFor(() => {
      expect(screen.getByText("EV")).toBeDefined(); // Elena Vance initials
      expect(screen.getByText("Elena Vance")).toBeDefined();
    });

    // Verify dynamic count badge
    await waitFor(() => {
      expect(screen.getByText("3 Workspaces")).toBeDefined();
    });

    // Verify all 3 workspace cards render
    expect(screen.getByText("Solid-State Battery Supply Chain")).toBeDefined();
    expect(screen.getByText("Neuro-Symbolic Reasoning")).toBeDefined();
    expect(screen.getByText("CRISPR Delivery Vectors")).toBeDefined();
  });

  it("renders Private and Shared visibility badges correctly based on organization_id", async () => {
    vi.spyOn(workspacesApi, "listWorkspaces").mockResolvedValue(mockWorkspaces);

    renderComponent();

    await waitFor(() => {
      // ws-1 and ws-3 are Private (organization_id == null)
      const privateBadges = screen.getAllByTitle("Private personal workspace");
      expect(privateBadges.length).toBe(2);

      // ws-2 is Shared (organization_id != null)
      const sharedBadges = screen.getAllByTitle("Shared team workspace");
      expect(sharedBadges.length).toBe(1);
    });
  });

  it("filters workspaces by search query in real time", async () => {
    vi.spyOn(workspacesApi, "listWorkspaces").mockResolvedValue(mockWorkspaces);

    renderComponent();

    await waitFor(() => {
      expect(screen.getByText("Solid-State Battery Supply Chain")).toBeDefined();
    });

    // Enter search query targeting ws-2
    const searchInputs = screen.getAllByPlaceholderText(/Search workspaces/i);
    fireEvent.change(searchInputs[0], { target: { value: "Theorem" } }); // in ws-2 description

    // Only ws-2 should be visible
    expect(screen.getByText("Neuro-Symbolic Reasoning")).toBeDefined();
    expect(screen.queryByText("Solid-State Battery Supply Chain")).toBeNull();
    expect(screen.queryByText("CRISPR Delivery Vectors")).toBeNull();
    expect(screen.getByText("1 Workspace")).toBeDefined();
  });

  it("filters workspaces by segmented filter (All, Personal, Shared)", async () => {
    vi.spyOn(workspacesApi, "listWorkspaces").mockResolvedValue(mockWorkspaces);

    renderComponent();

    await waitFor(() => {
      expect(screen.getByText("Solid-State Battery Supply Chain")).toBeDefined();
    });

    // Click 'Personal' filter
    const personalButtons = screen.getAllByRole("radio", { name: "Personal" });
    fireEvent.click(personalButtons[0]);

    // Should only show ws-1 and ws-3 (Private/Personal)
    expect(screen.getByText("Solid-State Battery Supply Chain")).toBeDefined();
    expect(screen.getByText("CRISPR Delivery Vectors")).toBeDefined();
    expect(screen.queryByText("Neuro-Symbolic Reasoning")).toBeNull();
    expect(screen.getByText("2 Workspaces")).toBeDefined();

    // Click 'Shared' filter
    const sharedButtons = screen.getAllByRole("radio", { name: "Shared" });
    fireEvent.click(sharedButtons[0]);

    // Should only show ws-2 (Shared)
    expect(screen.getByText("Neuro-Symbolic Reasoning")).toBeDefined();
    expect(screen.queryByText("Solid-State Battery Supply Chain")).toBeNull();
    expect(screen.queryByText("CRISPR Delivery Vectors")).toBeNull();
    expect(screen.getByText("1 Workspace")).toBeDefined();
  });

  it("displays empty state when zero workspaces exist", async () => {
    vi.spyOn(workspacesApi, "listWorkspaces").mockResolvedValue([]);

    renderComponent();

    await waitFor(() => {
      expect(screen.getByText("No Research Workspaces Yet")).toBeDefined();
      expect(screen.getByText("Create Your First Workspace")).toBeDefined();
    });
  });

  it("displays no results state with clear button when search matches nothing", async () => {
    vi.spyOn(workspacesApi, "listWorkspaces").mockResolvedValue(mockWorkspaces);

    renderComponent();

    await waitFor(() => {
      expect(screen.getByText("Solid-State Battery Supply Chain")).toBeDefined();
    });

    const searchInputs = screen.getAllByPlaceholderText(/Search workspaces/i);
    fireEvent.change(searchInputs[0], { target: { value: "NonExistentTopicXYZ" } });

    expect(screen.getByText("No workspaces found")).toBeDefined();
    expect(screen.getByText("Clear Search & Filters")).toBeDefined();

    // Click clear
    fireEvent.click(screen.getByText("Clear Search & Filters"));

    // All workspaces should be restored
    expect(screen.getByText("Solid-State Battery Supply Chain")).toBeDefined();
    expect(screen.getByText("Neuro-Symbolic Reasoning")).toBeDefined();
  });

  it("opens Create Workspace modal, validates input, and creates workspace successfully", async () => {
    vi.spyOn(workspacesApi, "listWorkspaces").mockResolvedValue(mockWorkspaces);
    const createSpy = vi.spyOn(workspacesApi, "createWorkspace").mockResolvedValue({
      id: "ws-new",
      name: "Quantum Error Correction",
      slug: "quantum-error-correction",
      description: "Surface codes and topological qubits.",
      organization_id: null,
      owner_id: "user-1",
      created_at: new Date().toISOString(),
    });

    renderComponent();

    await waitFor(() => {
      expect(screen.getByText("Solid-State Battery Supply Chain")).toBeDefined();
    });

    // Click "+ New Workspace" CTA button
    fireEvent.click(screen.getByRole("button", { name: "Create new research workspace" }));

    // Modal opens
    expect(screen.getByText("Create Topic Workspace")).toBeDefined();
    const nameInput = screen.getByPlaceholderText(/Neuro-Symbolic Reasoning Benchmarks/i);

    // Try submitting empty
    const submitButton = screen.getByRole("button", { name: "Create Workspace" });
    fireEvent.click(submitButton);

    // Validation error
    expect(screen.getByText("Please enter a research workspace or topic name.")).toBeDefined();

    // Enter valid details
    fireEvent.change(nameInput, { target: { value: "Quantum Error Correction" } });
    fireEvent.click(submitButton);

    await waitFor(() => {
      expect(createSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          name: "Quantum Error Correction",
          organization_id: null,
        })
      );
    });
  });

  it("navigates to existing workspace detail route on card click", async () => {
    vi.spyOn(workspacesApi, "listWorkspaces").mockResolvedValue(mockWorkspaces);

    renderComponent();

    await waitFor(() => {
      expect(screen.getByText("Solid-State Battery Supply Chain")).toBeDefined();
    });

    // Click on the first workspace card
    const card = screen.getByLabelText("Open workspace Solid-State Battery Supply Chain");
    fireEvent.click(card);

    expect(mockPush).toHaveBeenCalledWith("/w/ws-1");
  });

  it("calls authApi.logout and routes to /login on sign out click", async () => {
    vi.spyOn(workspacesApi, "listWorkspaces").mockResolvedValue(mockWorkspaces);
    const logoutSpy = vi.spyOn(authApi, "logout").mockResolvedValue({ message: "Logged out", server_revocation: "confirmed" });

    renderComponent();

    await waitFor(() => {
      expect(screen.getByText("Solid-State Battery Supply Chain")).toBeDefined();
    });

    const signOutButton = screen.getByRole("button", { name: "Sign out of AXIOM" });
    fireEvent.click(signOutButton);

    await waitFor(() => {
      expect(logoutSpy).toHaveBeenCalled();
      expect(mockPush).toHaveBeenCalledWith("/login");
    });
  });
});
