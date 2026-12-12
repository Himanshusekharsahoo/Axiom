import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { documentsApi } from "@/lib/api/documents";
import { ProjectDocumentManager } from "@/components/documents/ProjectDocumentManager";

const attachedDocument = {
  id: "document-1",
  project_id: "project-1",
  workspace_id: "workspace-1",
  title: "Climate policy review",
  original_filename: "climate-policy.pdf",
  file_type: ".pdf",
  sha256_checksum: null,
  file_size_bytes: 100,
  parsing_status: "completed",
  chunk_count: 2,
  created_at: "2026-12-01T00:00:00Z",
  updated_at: "2026-12-01T00:00:00Z",
};

function renderManager(projectId = "project-1") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ProjectDocumentManager workspaceId="workspace-1" projectId={projectId} projectName="Project One" />
    </QueryClientProvider>
  );
}

describe("Project document detach confirmation dialog", () => {
  afterEach(() => vi.restoreAllMocks());

  const mockDocumentLists = () => {
    vi.spyOn(documentsApi, "listProjectDocuments").mockResolvedValue({
      items: [attachedDocument], total: 1, skip: 0, limit: 100,
    });
    vi.spyOn(documentsApi, "listDocuments").mockResolvedValue({ items: [], total: 0, skip: 0, limit: 100 });
  };

  it("shows the selected document and cancel or Escape dismisses without mutation", async () => {
    mockDocumentLists();
    const nativeConfirm = vi.spyOn(window, "confirm").mockReturnValue(true);
    const detach = vi.spyOn(documentsApi, "detachDocument");
    renderManager();

    const remove = await screen.findByRole("button", { name: "Remove from project" });
    fireEvent.click(remove);
    const dialog = await screen.findByRole("alertdialog", { name: "Remove from project?" });
    expect(screen.getByText("Title: Climate policy review")).toBeDefined();
    expect(screen.getByText("Filename: climate-policy.pdf")).toBeDefined();
    expect(screen.getByText(/remain in your workspace Knowledge Base/i)).toBeDefined();
    expect(screen.getByRole("button", { name: "Cancel" })).toHaveFocus();

    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    await waitFor(() => expect(remove).toHaveFocus());

    fireEvent.click(remove);
    await screen.findByRole("alertdialog", { name: "Remove from project?" });
    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(detach).not.toHaveBeenCalled();
    expect(nativeConfirm).not.toHaveBeenCalled();
  });

  it("runs the existing detach mutation once, shows pending state, and closes on success", async () => {
    mockDocumentLists();
    let finishDetach!: (result: { message: string; document_id: string; project_id: string; detached: boolean }) => void;
    const detach = vi.spyOn(documentsApi, "detachDocument").mockImplementation(() => new Promise((resolve) => { finishDetach = resolve; }));
    renderManager();

    fireEvent.click(await screen.findByRole("button", { name: "Remove from project" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Remove from project?" });
    const confirmButton = within(dialog).getByRole("button", { name: "Remove from project" });
    fireEvent.click(confirmButton);
    await waitFor(() => expect(detach).toHaveBeenCalledTimes(1));
    expect(detach).toHaveBeenCalledWith("workspace-1", "project-1", "document-1");
    expect(within(dialog).getByRole("status")).toHaveTextContent("Removing…");
    expect(confirmButton).toBeDisabled();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.getByRole("alertdialog", { name: "Remove from project?" })).toBeDefined();
    finishDetach({ message: "Detached", document_id: "document-1", project_id: "project-1", detached: true });
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(await screen.findByRole("status")).toHaveTextContent(/Document detached from this project/i);
  });

  it("keeps the dialog open with an error when detach fails", async () => {
    mockDocumentLists();
    vi.spyOn(documentsApi, "detachDocument").mockRejectedValue(new Error("Request failed"));
    renderManager();

    fireEvent.click(await screen.findByRole("button", { name: "Remove from project" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Remove from project?" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove from project" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(/Could not remove the project association/i);
    expect(screen.getByRole("alertdialog", { name: "Remove from project?" })).toBeDefined();
  });

  it("dismisses a confirmation when the project scope changes before confirmation", async () => {
    mockDocumentLists();
    const detach = vi.spyOn(documentsApi, "detachDocument");
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view = render(
      <QueryClientProvider client={client}>
        <ProjectDocumentManager workspaceId="workspace-1" projectId="project-1" projectName="Project One" />
      </QueryClientProvider>
    );
    fireEvent.click(await screen.findByRole("button", { name: "Remove from project" }));
    await screen.findByRole("alertdialog", { name: "Remove from project?" });
    view.rerender(
      <QueryClientProvider client={client}>
        <ProjectDocumentManager workspaceId="workspace-1" projectId="project-2" projectName="Project Two" />
      </QueryClientProvider>
    );
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(detach).not.toHaveBeenCalled();
  });

  it("dismisses a confirmation when the workspace changes before confirmation", async () => {
    mockDocumentLists();
    const detach = vi.spyOn(documentsApi, "detachDocument");
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view = render(
      <QueryClientProvider client={client}>
        <ProjectDocumentManager workspaceId="workspace-1" projectId="project-1" projectName="Project One" />
      </QueryClientProvider>
    );
    fireEvent.click(await screen.findByRole("button", { name: "Remove from project" }));
    await screen.findByRole("alertdialog", { name: "Remove from project?" });
    view.rerender(
      <QueryClientProvider client={client}>
        <ProjectDocumentManager workspaceId="workspace-2" projectId="project-1" projectName="Other Workspace Project" />
      </QueryClientProvider>
    );
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(detach).not.toHaveBeenCalled();
  });
});
