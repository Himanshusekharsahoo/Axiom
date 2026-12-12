import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { documentsApi } from "@/lib/api/documents";
import { ProjectDocumentManager } from "@/components/documents/ProjectDocumentManager";

describe("Project Details document upload integration", () => {
  afterEach(() => vi.restoreAllMocks());

  it("opens the shared uploader directly for the current project while preserving the reuse choice", async () => {
    const emptyPage = { items: [], total: 0, skip: 0, limit: 100 };
    vi.spyOn(documentsApi, "listProjectDocuments").mockResolvedValue(emptyPage);
    vi.spyOn(documentsApi, "listDocuments").mockResolvedValue(emptyPage);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={client}><ProjectDocumentManager workspaceId="workspace-1" projectId="project-1" projectName="Project One" /></QueryClientProvider>);

    fireEvent.click(await screen.findByRole("button", { name: "Add Documents" }));
    expect(screen.getByRole("button", { name: /Upload new documents/ })).toBeDefined();
    expect(screen.getByRole("button", { name: /Use existing documents/ })).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: /Upload new documents/ }));

    expect(await screen.findByRole("dialog", { name: "Upload Documents" })).toBeDefined();
    expect(screen.getByText("Project One")).toBeDefined();
    expect(screen.getByRole("heading", { name: "Project Documents" })).toBeDefined();
  });
});
