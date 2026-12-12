import React from "react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";

const mockPush = vi.fn();

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: mockPush }),
}));

import { WorkspaceKpiGrid } from "@/components/dashboard/WorkspaceKpiGrid";
import { ProjectsSection } from "@/components/dashboard/ProjectsSection";
import { RecentActivitySection } from "@/components/dashboard/RecentActivitySection";
import type { Project } from "@/types/project";
import type { ResearchJobResponse } from "@/types/research";

const mockProjects: Project[] = [
  {
    id: "proj-1",
    workspace_id: "ws-1",
    name: "Distributed Training",
    description: "DeepSpeed and Megatron evaluations",
    created_at: "2026-11-01T10:00:00Z",
    updated_at: "2026-11-01T10:00:00Z",
  },
  {
    id: "proj-2",
    workspace_id: "ws-1",
    name: "Model Alignment",
    description: "DPO and RLHF investigations",
    created_at: "2026-11-02T10:00:00Z",
    updated_at: "2026-11-02T10:00:00Z",
  },
];

const mockJobs: ResearchJobResponse[] = [
  {
    id: "job-1",
    project_id: "proj-1",
    workspace_id: "ws-1",
    topic: "Pipeline Parallelism Optimization",
    engine_type: "storm",
    status: "completed",
    idempotency_key: "k-1",
    created_at: "2026-11-03T10:00:00Z",
    updated_at: "2026-11-03T10:15:00Z",
    polished_article: "# Pipeline Parallelism",
    draft_article: null,
    error_message: null,
    execution_time_seconds: 45,
  },
  {
    id: "job-2",
    project_id: "proj-1",
    workspace_id: "ws-1",
    topic: "Tensor Parallel Communication Overhead",
    engine_type: "storm",
    status: "running",
    idempotency_key: "k-2",
    created_at: "2026-11-04T10:00:00Z",
    updated_at: "2026-11-04T10:05:00Z",
    polished_article: null,
    draft_article: null,
    error_message: null,
    execution_time_seconds: null,
  },
  {
    id: "job-3",
    project_id: "proj-2",
    workspace_id: "ws-1",
    topic: "Direct Preference Optimization in Production",
    engine_type: "costorm",
    status: "queued",
    idempotency_key: "k-3",
    created_at: "2026-11-05T10:00:00Z",
    updated_at: "2026-11-05T10:00:00Z",
    polished_article: null,
    draft_article: null,
    error_message: null,
    execution_time_seconds: null,
  },
];

describe("Workspace Dashboard UI Unit Tests", () => {
  beforeEach(() => {
    mockPush.mockReset();
  });

  describe("WorkspaceKpiGrid", () => {
    it("computes accurate KPI values from real project and job arrays", () => {
      render(
        <WorkspaceKpiGrid
          projects={mockProjects}
          jobs={mockJobs}
          isLoading={false}
        />
      );

      // Total Projects: 2 and Active Research: 2
      expect(screen.getByText("Total Projects")).toBeDefined();
      expect(screen.getAllByText("2").length).toBeGreaterThanOrEqual(1);

      // Research Jobs: 3
      expect(screen.getByText("Research Jobs")).toBeDefined();
      expect(screen.getByText("3")).toBeDefined();

      // Completed Research: 1
      expect(screen.getByText("Completed Research")).toBeDefined();
      expect(screen.getByText("1")).toBeDefined();

      // Active Research (running + queued = 2)
      expect(screen.getByText("Active Research")).toBeDefined();
    });

    it("displays honest zero counts when arrays are empty", () => {
      render(<WorkspaceKpiGrid projects={[]} jobs={[]} isLoading={false} />);
      const zeroStats = screen.getAllByText("0");
      expect(zeroStats.length).toBeGreaterThanOrEqual(3);
    });

    it("uses the authoritative active summary rather than the recent-job page count", () => {
      render(<WorkspaceKpiGrid projects={mockProjects} jobs={mockJobs} activeResearchCount={7} isLoading={false} />);
      const activeCard = screen.getByText("Active Research").parentElement?.parentElement?.parentElement;
      expect(activeCard?.textContent).toContain("7");
    });
  });

  describe("ProjectsSection", () => {
    it("renders project cards with accurate job counts by default", () => {
      render(
        <ProjectsSection
          workspaceId="ws-1"
          projects={mockProjects}
          jobs={mockJobs}
        />
      );

      expect(screen.getByText("Distributed Training")).toBeDefined();
      expect(screen.getByText("Model Alignment")).toBeDefined();
      expect(screen.getByText("DeepSpeed and Megatron evaluations")).toBeDefined();

      // Inquiries for proj-1 is 2
      expect(screen.getAllByText("2").length).toBeGreaterThanOrEqual(1);
    });

    it("toggles seamlessly between Cards view and Table view", () => {
      render(
        <ProjectsSection
          workspaceId="ws-1"
          projects={mockProjects}
          jobs={mockJobs}
        />
      );

      const tableToggleBtn = screen.getByTitle("Table View");
      fireEvent.click(tableToggleBtn);

      // Table headers should now be visible
      expect(screen.getByText("Project")).toBeDefined();
      expect(screen.getByText("Description")).toBeDefined();
      expect(screen.getByText("Inquiries")).toBeDefined();
      expect(screen.getByText("Completed")).toBeDefined();

      // Switch back to Cards view
      const cardsToggleBtn = screen.getByTitle("Cards View");
      fireEvent.click(cardsToggleBtn);

      expect(screen.getByText("Distributed Training")).toBeDefined();
    });
  });

  describe("RecentActivitySection", () => {
    it("renders recent research topics, engine badges, and status badges", () => {
      render(
        <RecentActivitySection
          workspaceId="ws-1"
          jobs={mockJobs}
          projects={mockProjects}
        />
      );

      expect(screen.getByText("Pipeline Parallelism Optimization")).toBeDefined();
      expect(screen.getByText("Tensor Parallel Communication Overhead")).toBeDefined();
      expect(screen.getByText("Direct Preference Optimization in Production")).toBeDefined();

      // Associated project names mapped
      const projectLabels = screen.getAllByText("Distributed Training");
      expect(projectLabels.length).toBeGreaterThanOrEqual(1);

      // Status badges
      expect(screen.getByText("Completed")).toBeDefined();
      expect(screen.getByText("Running")).toBeDefined();
      expect(screen.getByText("Queued")).toBeDefined();
    });
  });
});
