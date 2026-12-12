import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { documentsApi, type DocumentResponse } from "@/lib/api/documents";
import { DocumentUploadDialog } from "@/components/documents/DocumentUploadDialog";
import { ApiError } from "@/types/api";

const project = { id: "project-1", name: "Project One" };
function result(id: string, file: File): DocumentResponse {
  return {
    id, project_id: project.id, workspace_id: "workspace-1", title: file.name,
    original_filename: file.name, file_type: ".pdf", parsing_status: "pending",
    created_at: "2026-12-04T00:00:00Z", updated_at: "2026-12-04T00:00:00Z",
  };
}
function renderUploader() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><DocumentUploadDialog workspaceId="workspace-1" fixedProject={project} open onClose={vi.fn()} /></QueryClientProvider>);
}

describe("DocumentUploadDialog", () => {
  afterEach(() => vi.restoreAllMocks());

  it("submits multiple valid files as sequential individual requests and keeps indexing pending", async () => {
    const order: string[] = [];
    const upload = vi.spyOn(documentsApi, "uploadDocument").mockImplementation(async (_workspace, params) => {
      order.push(`start:${params.file.name}`);
      await Promise.resolve();
      order.push(`end:${params.file.name}`);
      return result(params.file.name, params.file);
    });
    renderUploader();
    const first = new File(["one"], "one.pdf", { type: "application/pdf" });
    const second = new File(["two"], "two.txt", { type: "text/plain" });
    fireEvent.change(screen.getByLabelText("Choose documents to upload"), { target: { files: [first, second] } });
    fireEvent.click(screen.getByRole("button", { name: "Upload selected" }));

    await screen.findByText(/2 uploads accepted; 0 files not accepted/);
    expect(upload).toHaveBeenCalledTimes(2);
    expect(order).toEqual(["start:one.pdf", "end:one.pdf", "start:two.txt", "end:two.txt"]);
    expect(screen.getAllByText(/Accepted · indexing/)).toHaveLength(2);
  });

  it("preserves partial success and continues after an ordinary file failure", async () => {
    const upload = vi.spyOn(documentsApi, "uploadDocument")
      .mockRejectedValueOnce(new Error("rejected"))
      .mockImplementationOnce(async (_workspace, params) => result("accepted", params.file));
    renderUploader();
    fireEvent.change(screen.getByLabelText("Choose documents to upload"), { target: { files: [
      new File(["one"], "one.pdf"), new File(["two"], "two.txt"),
    ] } });
    fireEvent.click(screen.getByRole("button", { name: "Upload selected" }));
    await screen.findByText(/1 upload accepted; 1 file not accepted/);
    expect(upload).toHaveBeenCalledTimes(2);
    expect(screen.getByText("The server rejected this file. Check its format and size, then refresh the library before retrying.")).toBeDefined();
    expect(screen.getByText(/Accepted · indexing/)).toBeDefined();
  });

  it("prevents duplicate submission while the active request is unresolved", async () => {
    let release: ((value: DocumentResponse) => void) | undefined;
    const upload = vi.spyOn(documentsApi, "uploadDocument").mockImplementation((_workspace, params) => new Promise((resolve) => { release = (value) => resolve(value); }));
    renderUploader();
    const file = new File(["one"], "one.pdf", { type: "application/pdf" });
    fireEvent.change(screen.getByLabelText("Choose documents to upload"), { target: { files: [file] } });
    fireEvent.click(screen.getByRole("button", { name: "Upload selected" }));
    fireEvent.click(screen.getByRole("button", { name: "Uploading files…" }));
    await waitFor(() => expect(upload).toHaveBeenCalledTimes(1));
    release?.(result("accepted", file));
    await screen.findByText(/1 upload accepted/);
  });

  it("keeps the supported 20 MiB file boundary and rejects larger files", async () => {
    const upload = vi.spyOn(documentsApi, "uploadDocument")
      .mockImplementation(async (_workspace, params) => result("at-limit", params.file));
    renderUploader();
    const atLimit = new File([new Uint8Array(20 * 1024 * 1024)], "at-limit.pdf", { type: "application/pdf" });
    fireEvent.change(screen.getByLabelText("Choose documents to upload"), { target: { files: [atLimit] } });
    fireEvent.click(screen.getByRole("button", { name: "Upload selected" }));
    await screen.findByText(/1 upload accepted/);
    expect(upload).toHaveBeenCalledTimes(1);

    const oversized = new File([new Uint8Array(20 * 1024 * 1024 + 1)], "over-limit.pdf", { type: "application/pdf" });
    fireEvent.change(screen.getByLabelText("Choose documents to upload"), { target: { files: [oversized] } });
    expect(await screen.findByText("This file exceeds the 20 MiB client-side limit. The server remains authoritative.")).toBeDefined();
    expect(upload).toHaveBeenCalledTimes(1);
  });

  it("does not offer automatic retry after an uncertain network outcome", async () => {
    const upload = vi.spyOn(documentsApi, "uploadDocument").mockRejectedValue(new ApiError(0, "network disconnected"));
    renderUploader();
    fireEvent.change(screen.getByLabelText("Choose documents to upload"), { target: { files: [new File(["one"], "one.pdf")] } });
    fireEvent.click(screen.getByRole("button", { name: "Upload selected" }));
    await screen.findByText(/server did not confirm acceptance/i);
    expect(upload).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: "Upload selected" }).hasAttribute("disabled")).toBe(true);
    expect(screen.getByText(/Refresh the document list before attempting this file again/)).toBeDefined();
  });
});
