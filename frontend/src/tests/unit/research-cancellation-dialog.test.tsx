import React from "react";
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { ResearchCancellationDialog } from "@/components/research/ResearchCancellationDialog";
import { ResearchListingActions } from "@/components/research/ResearchListingActions";
import type { ResearchListingItem } from "@/types/research";

const job: ResearchListingItem = {
  id: "job-1", workspace_id: "workspace-1", project_id: "project-1", project_name: "Project One",
  project_available: true, topic_label: "Climate policy review", status: "running", engine_type: "native",
  engine_family: "native", created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-01T00:00:00Z",
  completed_at: null, execution_time_seconds: null, report_available: false,
  has_polished_report: false, has_draft_report: false,
};

describe("ResearchCancellationDialog shared presentation", () => {
  it("shows the approved cancellation disclosure and preserves keep-researching behavior", () => {
    const onClose = vi.fn();
    const onConfirm = vi.fn();
    render(<ResearchCancellationDialog job={job} pending={false} refreshing={false} error={null} onClose={onClose} onConfirm={onConfirm} />);

    expect(screen.getByRole("alertdialog", { name: "Cancel research?" })).toBeDefined();
    expect(screen.getByText("This will request a stop to your ongoing research. Progress already made will not be automatically deleted.")).toBeDefined();
    expect(screen.getByText("Climate policy review")).toBeDefined();
    expect(screen.getByText("Project One")).toBeDefined();
    expect(screen.getByText("Running")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Keep researching" }));
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it("does not allow confirmation after the authoritative status is no longer eligible", () => {
    const onConfirm = vi.fn();
    render(<ResearchCancellationDialog job={{ ...job, status: "cancel_requested" }} pending={false} refreshing={false} error={null} onClose={vi.fn()} onConfirm={onConfirm} />);
    expect(screen.getByText("Cancelling research…")).toBeDefined();
    expect(screen.getByRole("button", { name: "Cancel research" })).toHaveProperty("disabled", true);
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it("bounds the displayed topic without mutating the original listing data", () => {
    const longTopic = "Research question ".repeat(100);
    const longJob = { ...job, topic_label: longTopic };
    render(<ResearchCancellationDialog job={longJob} pending={false} refreshing={false} error={null} onClose={vi.fn()} onConfirm={vi.fn()} />);
    const renderedTopic = screen.getByRole("alertdialog").textContent ?? "";
    expect(renderedTopic).toContain("…");
    expect(renderedTopic.length).toBeLessThan(longTopic.length);
    expect(longJob.topic_label).toBe(longTopic);
  });

  it("exposes cancellation and consolidated edit research only to managers for eligible statuses", () => {
    const onCancel = vi.fn();
    const { rerender } = render(<ResearchListingActions workspaceId="workspace-1" job={job} canManage={false} onCancel={onCancel} />);
    fireEvent.click(screen.getByRole("button", { name: "Actions for Climate policy review" }));
    expect(screen.queryByRole("menuitem", { name: "Cancel research" })).toBeNull();
    expect(screen.queryByRole("menuitem", { name: "Edit research" })).toBeNull();
    expect(screen.queryByRole("menuitem", { name: "Run again" })).toBeNull();
    expect(screen.queryByRole("menuitem", { name: "Research again" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Actions for Climate policy review" }));

    for (const status of ["completed", "failed", "cancelled"] as const) {
      rerender(<ResearchListingActions workspaceId="workspace-1" job={{ ...job, status }} canManage onCancel={onCancel} />);
      fireEvent.click(screen.getByRole("button", { name: "Actions for Climate policy review" }));
      expect(screen.getByRole("menuitem", { name: "Edit research" }).getAttribute("href")).toBe("/w/workspace-1/research/new?prefillJobId=job-1");
      expect(screen.queryByRole("menuitem", { name: "Run again" })).toBeNull();
      expect(screen.queryByRole("menuitem", { name: "Research again" })).toBeNull();
      expect(screen.queryByRole("menuitem", { name: "Cancel research" })).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Actions for Climate policy review" }));
    }

    for (const blockedStatus of ["queued", "dispatching", "running", "cancel_requested", "invented"]) {
      rerender(<ResearchListingActions workspaceId="workspace-1" job={{ ...job, status: blockedStatus }} canManage onCancel={onCancel} />);
      fireEvent.click(screen.getByRole("button", { name: "Actions for Climate policy review" }));
      expect(screen.queryByRole("menuitem", { name: "Edit research" })).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Actions for Climate policy review" }));
    }
    expect(onCancel).not.toHaveBeenCalled();
  });
});
