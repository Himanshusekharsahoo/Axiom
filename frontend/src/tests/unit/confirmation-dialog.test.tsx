import React from "react";
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { ConfirmationDialog } from "@/components/ui/ConfirmationDialog";

describe("ConfirmationDialog", () => {
  it("renders configured content and focuses the non-destructive action", () => {
    render(<ConfirmationDialog
      title="Delete document?"
      description="This cannot be undone."
      resource={<p>Source.pdf</p>}
      warning="Permanent deletion"
      cancelLabel="Keep document"
      confirmLabel="Delete permanently"
      onCancel={vi.fn()}
      onConfirm={vi.fn()}
    />);

    expect(screen.getByRole("alertdialog", { name: "Delete document?" })).toBeDefined();
    expect(screen.getByText("Source.pdf")).toBeDefined();
    expect(screen.getByRole("button", { name: "Keep document" })).toHaveFocus();
  });

  it("dismisses on Escape and prevents dismissal while pending", () => {
    const onCancel = vi.fn();
    const view = render(<ConfirmationDialog title="Cancel research?" description="The request is cooperative." confirmLabel="Request cancellation" onCancel={onCancel} onConfirm={vi.fn()} />);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onCancel).toHaveBeenCalledTimes(1);

    view.rerender(<ConfirmationDialog title="Cancel research?" description="The request is cooperative." confirmLabel="Request cancellation" pending onCancel={onCancel} onConfirm={vi.fn()} />);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onCancel).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: "Working…" })).toBeDisabled();
  });
});
