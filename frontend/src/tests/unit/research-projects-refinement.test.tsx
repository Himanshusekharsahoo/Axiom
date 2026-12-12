import React from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { ProjectsSection } from "@/components/dashboard/ProjectsSection";
import { ProjectActionMenu } from "@/components/projects/ProjectManagement";
import type { Project } from "@/types/project";

const mockPush = vi.fn();

vi.mock("next/navigation", () => ({
  useRouter: () => ({
    push: mockPush,
    replace: vi.fn(),
  }),
}));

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

describe("Research Projects Toolbar & Floating Overlay Refinement (J-04C.1)", () => {
  beforeEach(() => {
    mockPush.mockClear();
  });

  it("renders aligned single-line management toolbar without visible search label and preserves Overview branch", () => {
    const onCreateProject = vi.fn().mockResolvedValue(undefined);
    const { container } = render(
      <ProjectsSection
        workspaceId="ws-1"
        projects={mockProjects}
        managementEnabled
        canCreateProjects
        canEditProjects
        canDeleteProjects
        onCreateProject={onCreateProject}
      />
    );

    const searchInput = screen.getByPlaceholderText("Search projects...");
    const hiddenLabel = container.querySelector('label[for="research-project-search"]');
    const sortSelect = screen.getByLabelText("Sort projects");
    const gridBtn = screen.getByLabelText("Grid view");
    const tableBtn = screen.getByLabelText("Table view");
    const newProjectBtn = screen.getByRole("button", { name: /New Project/i });

    expect(hiddenLabel).not.toBeNull();
    expect(hiddenLabel?.className).toContain("sr-only");
    expect(screen.getByLabelText("Search projects")).toBe(searchInput);

    // Order check: Search -> Sort -> Presentation toggle -> New Project
    const toolbarOrder = [
      searchInput.compareDocumentPosition(sortSelect) & Node.DOCUMENT_POSITION_FOLLOWING,
      sortSelect.compareDocumentPosition(gridBtn) & Node.DOCUMENT_POSITION_FOLLOWING,
      tableBtn.compareDocumentPosition(newProjectBtn) & Node.DOCUMENT_POSITION_FOLLOWING,
    ];
    expect(toolbarOrder.every(Boolean)).toBe(true);

    // New Project button keeps single-line non-shrinking utilities
    expect(newProjectBtn.className).toContain("shrink-0");
    expect(newProjectBtn.className).toContain("whitespace-nowrap");

    // Existing search filtering still works
    fireEvent.change(searchInput, { target: { value: "Alignment" } });
    expect(screen.getByText("Model Alignment")).toBeDefined();
    expect(screen.queryByText("Distributed Training")).toBeNull();

    // Clear search and verify Create dialog opens
    fireEvent.change(searchInput, { target: { value: "" } });
    fireEvent.click(newProjectBtn);
    expect(screen.getByRole("dialog", { name: /Create project/i })).toBeDefined();

    // Default Overview branch remains unchanged (no management search input)
    render(<ProjectsSection workspaceId="ws-1" projects={mockProjects} />);
    expect(screen.getByText("Your Projects")).toBeDefined();
    expect(screen.getAllByPlaceholderText("Search projects...").length).toBe(1);
  });

  it("renders Table view ProjectActionMenu via fixed body portal without modifying table scroll container", () => {
    const onUpdateProject = vi.fn().mockResolvedValue(undefined);
    const onDeleteProject = vi.fn().mockResolvedValue(undefined);
    const { container } = render(
      <ProjectsSection
        workspaceId="ws-1"
        projects={mockProjects}
        managementEnabled
        canEditProjects
        canDeleteProjects
        onUpdateProject={onUpdateProject}
        onDeleteProject={onDeleteProject}
      />
    );

    fireEvent.click(screen.getByLabelText("Table view"));
    const tableWrapper = container.querySelector(".overflow-x-auto");
    expect(tableWrapper).not.toBeNull();

    const trigger = screen.getByLabelText("Actions for Distributed Training");
    fireEvent.click(trigger);

    const menu = screen.getByRole("menu", { name: "Project actions for Distributed Training" });
    expect(tableWrapper?.contains(menu)).toBe(false);
    expect(document.body.contains(menu)).toBe(true);
    expect(menu.className).toContain("fixed");
    expect(menu.className).toContain("z-[60]");
    expect(within(menu).getByRole("menuitem", { name: "Open project" })).toBeDefined();
    expect(within(menu).getByRole("menuitem", { name: "Edit project" })).toBeDefined();
    expect(within(menu).getByRole("menuitem", { name: "Delete project" })).toBeDefined();

    // Clicking Edit project opens modal without navigating table row
    fireEvent.click(within(menu).getByRole("menuitem", { name: "Edit project" }));
    expect(mockPush).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog", { name: /Edit project/i })).toBeDefined();
  });

  it("flips floating menu upward when bottom viewport space is insufficient and handles keyboard/outside click", () => {
    const originalInnerHeight = window.innerHeight;
    const originalInnerWidth = window.innerWidth;
    Object.defineProperty(window, "innerHeight", { value: 400, configurable: true });
    Object.defineProperty(window, "innerWidth", { value: 1024, configurable: true });

    try {
      const { container } = render(
        <div className="axiom-design-scope" data-axiom-theme="light">
          <ProjectActionMenu
            workspaceId="ws-1"
            project={mockProjects[1]}
            canEdit
            canDelete
            onEdit={vi.fn()}
            onDelete={vi.fn()}
          />
        </div>
      );

      const trigger = screen.getByLabelText("Actions for Model Alignment");
      trigger.getBoundingClientRect = () =>
        ({
          top: 340,
          bottom: 376,
          left: 940,
          right: 976,
          width: 36,
          height: 36,
          x: 940,
          y: 340,
          toJSON: () => ({}),
        }) as DOMRect;

      fireEvent.click(trigger);

      const menu = screen.getByRole("menu", { name: "Project actions for Model Alignment" });
      const scopedWrapper = menu.parentElement;
      expect(scopedWrapper?.className).toContain("axiom-design-scope");
      expect(scopedWrapper?.getAttribute("data-axiom-theme")).toBe("light");

      // With bottom=376 in 400px height viewport, fallback menu (~124px) flips above trigger
      expect(parseFloat(menu.style.top)).toBeLessThan(340);

      // Inside pointerdown does not close the menu
      fireEvent.pointerDown(menu);
      expect(screen.getByRole("menu")).toBeDefined();

      // ArrowDown cycles focus across menuitems
      fireEvent.keyDown(menu, { key: "ArrowDown" });
      expect(document.activeElement?.textContent).toContain("Edit project");

      // Escape closes menu and restores trigger focus
      fireEvent.keyDown(document, { key: "Escape" });
      expect(screen.queryByRole("menu")).toBeNull();
      expect(document.activeElement).toBe(trigger);

      // Re-open and verify outside pointerdown dismisses menu cleanly
      fireEvent.click(trigger);
      expect(screen.getByRole("menu")).toBeDefined();
      fireEvent.pointerDown(document.body);
      expect(screen.queryByRole("menu")).toBeNull();
    } finally {
      Object.defineProperty(window, "innerHeight", { value: originalInnerHeight, configurable: true });
      Object.defineProperty(window, "innerWidth", { value: originalInnerWidth, configurable: true });
    }
  });
});
