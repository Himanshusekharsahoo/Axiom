import React from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import AllResearchPage from "@/app/w/[workspaceId]/research/page";

const mocks = vi.hoisted(() => ({
  routerReplace: vi.fn(),
  queryClient: { invalidateQueries: vi.fn(), refetchQueries: vi.fn() },
  queryCalls: [] as any[],
  role: "researcher",
  mutate: vi.fn(),
  listing: {
    items: [{
      id: "job-1", workspace_id: "ws-1", project_id: "project-1", project_name: "Climate Policy", project_available: true,
      topic_label: "Climate transition policy", status: "completed", engine_type: "native", engine_family: "native",
      created_at: "2026-12-01T10:00:00Z", updated_at: "2026-12-01T10:10:00Z", completed_at: "2026-12-01T10:09:00Z",
      execution_time_seconds: 540, report_available: true, has_polished_report: true, has_draft_report: false,
    }],
    total: 1, skip: 0, limit: 50, has_more: false,
    summary: { inquiries: 12, completed: 8, active: 2, failed_or_cancelled: 2 },
  },
}));

vi.mock("next/navigation", () => ({
  useParams: () => ({ workspaceId: "ws-1" }),
  useRouter: () => ({ replace: mocks.routerReplace }),
  useSearchParams: () => new URLSearchParams(""),
}));

vi.mock("@tanstack/react-query", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@tanstack/react-query")>();
  return {
    ...actual,
    useQuery: (options: any) => {
      mocks.queryCalls.push(options);
      const key = options.queryKey as unknown[];
      if (key.includes("management-listing")) return { data: mocks.listing, isLoading: false, isError: false, isFetching: false, refetch: vi.fn() };
      if (key.includes("members")) return { data: [{ user_id: "user-1", role: mocks.role }], isLoading: false, isError: false };
      if (key.includes("projects")) return { data: [{ id: "project-1", name: "Climate Policy" }], isLoading: false, isError: false };
      return { data: undefined, isLoading: false, isError: false };
    },
    useMutation: (options: any) => ({ mutate: mocks.mutate, isPending: false, options }),
    useQueryClient: () => mocks.queryClient,
  };
});

vi.mock("@/lib/auth-store", () => ({ useAuthStore: (selector: (state: any) => unknown) => selector({ user: { id: "user-1" } }) }));

describe("All Research management listing", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.queryCalls.length = 0;
    mocks.role = "researcher";
    mocks.listing.items[0].status = "completed";
  });

  it("renders the approved name, server-derived summary, and table as the default view", () => {
    render(<AllResearchPage />);
    expect(screen.getByRole("heading", { name: "All Research" })).toBeTruthy();
    expect(screen.getByText("Manage and explore your research inquiries.")).toBeTruthy();
    expect(screen.getByText("12")).toBeTruthy();
    expect(screen.getByText("Climate transition policy")).toBeTruthy();
    expect(screen.getByRole("link", { name: "View report" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Table view" }).getAttribute("aria-pressed")).toBe("true");
  });

  it("keeps research search text out of browser URL state", () => {
    render(<AllResearchPage />);
    const query = mocks.queryCalls.find((call) => call.queryKey.includes("management-listing"));
    expect(query.queryKey.at(-1)).toMatchObject({ limit: 50, sort: "newest", skip: 0 });
    expect(mocks.routerReplace).not.toHaveBeenCalledWith(expect.stringContaining("search"), expect.anything());
    fireEvent.change(screen.getByRole("textbox", { name: /search research topics/i }), { target: { value: "climate" } });
    expect(mocks.routerReplace).toHaveBeenCalledWith("/w/ws-1/research", { scroll: false });
    expect(mocks.routerReplace.mock.calls.flat().join(" ")).not.toContain("climate");
  });

  it("offers a cards presentation without changing the listing contract", () => {
    render(<AllResearchPage />);
    fireEvent.click(screen.getByRole("button", { name: "Cards view" }));
    expect(mocks.routerReplace).toHaveBeenCalledWith("?view=cards", { scroll: false });
  });

  it("hides creation, edit, and cancellation actions from viewers", () => {
    mocks.role = "viewer";
    mocks.listing.items[0].status = "running";
    render(<AllResearchPage />);
    expect(screen.queryByRole("link", { name: "New Research" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Actions for Climate transition policy" }));
    expect(screen.queryByRole("menuitem", { name: /cancel research/i })).toBeNull();
    expect(screen.queryByRole("menuitem", { name: /edit research/i })).toBeNull();
  });

  it("exposes Edit research in table and card views only for eligible terminal jobs when authorized", () => {
    for (const status of ["completed", "failed", "cancelled"] as const) {
      mocks.listing.items[0].status = status;
      const view = render(<AllResearchPage />);
      fireEvent.click(screen.getByRole("button", { name: "Actions for Climate transition policy" }));
      expect(screen.getByRole("menuitem", { name: "Edit research" }).getAttribute("href")).toBe("/w/ws-1/research/new?prefillJobId=job-1");
      expect(screen.queryByRole("menuitem", { name: "Run again" })).toBeNull();
      expect(screen.queryByRole("menuitem", { name: "Research again" })).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Cards view" }));
      fireEvent.click(screen.getByRole("button", { name: "Actions for Climate transition policy" }));
      expect(screen.getByRole("menuitem", { name: "Edit research" }).getAttribute("href")).toBe("/w/ws-1/research/new?prefillJobId=job-1");
      view.unmount();
    }

    mocks.listing.items[0].status = "cancel_requested";
    const activeView = render(<AllResearchPage />);
    fireEvent.click(screen.getByRole("button", { name: "Actions for Climate transition policy" }));
    expect(screen.queryByRole("menuitem", { name: "Edit research" })).toBeNull();
    activeView.unmount();
  });

  it("uses a custom cancellation dialog and prevents duplicate confirmation", () => {
    mocks.listing.items[0].status = "running";
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(false);
    render(<AllResearchPage />);
    fireEvent.click(screen.getByRole("button", { name: "Actions for Climate transition policy" }));
    fireEvent.click(screen.getByRole("menuitem", { name: /cancel research/i }));
    expect(screen.getByRole("alertdialog", { name: "Cancel research?" })).toBeTruthy();
    expect(screen.getByText("This will request a stop to your ongoing research. Progress already made will not be automatically deleted.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Cancel research" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel research" }));
    expect(mocks.mutate).toHaveBeenCalledTimes(1);
    expect(mocks.mutate).toHaveBeenCalledWith({ targetWorkspaceId: "ws-1", jobId: "job-1", targetUserId: "user-1" });
    expect(confirmSpy).not.toHaveBeenCalled();
    confirmSpy.mockRestore();
  });
});
