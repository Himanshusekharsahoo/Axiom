import React from "react";
import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";

describe("setup.ts custom DOM matchers", () => {
  it("supports direct disabled controls and ancestor disabled fieldsets while exempting first legend descendants", () => {
    render(
      <form>
        <button type="button" disabled>Direct Disabled</button>
        <button type="button">Enabled Outside</button>
        <fieldset disabled>
          <legend>
            <button type="button">First Legend Control</button>
          </legend>
          <legend>
            <button type="button">Second Legend Control</button>
          </legend>
          <input aria-label="Grouped input" type="text" />
          <select aria-label="Grouped select" defaultValue="a">
            <option value="a">A</option>
          </select>
          <textarea aria-label="Grouped notes" />
          <div data-testid="plain-box">Not a form control</div>
        </fieldset>
      </form>
    );

    expect(screen.getByRole("button", { name: "Direct Disabled" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Enabled Outside" })).not.toBeDisabled();
    expect(screen.getByRole("button", { name: "First Legend Control" })).not.toBeDisabled();
    expect(screen.getByRole("button", { name: "Second Legend Control" })).toBeDisabled();
    expect(screen.getByLabelText("Grouped input")).toBeDisabled();
    expect(screen.getByLabelText("Grouped select")).toBeDisabled();
    expect(screen.getByLabelText("Grouped notes")).toBeDisabled();
    expect(screen.getByTestId("plain-box")).not.toBeDisabled();
  });

  it("normalizes whitespace and keeps global and sticky RegExp assertions stateless in toHaveTextContent", () => {
    render(
      <div>
        <p data-testid="multi">
          First   line
          <span>  second   word </span>
        </p>
        <p data-testid="other">Completely unrelated copy</p>
      </div>
    );

    const multi = screen.getByTestId("multi");
    const other = screen.getByTestId("other");
    const globalPattern = /first line second/gi;
    const stickyPattern = /First line/y;

    expect(multi).toHaveTextContent("First line second word");
    expect(multi).toHaveTextContent("line\n  second   word");
    expect(other).not.toHaveTextContent("First line");

    expect(multi).toHaveTextContent(globalPattern);
    expect(multi).toHaveTextContent(globalPattern);
    expect(globalPattern.lastIndex).toBe(0);

    expect(multi).toHaveTextContent(stickyPattern);
    expect(multi).toHaveTextContent(stickyPattern);
    expect(stickyPattern.lastIndex).toBe(0);
    expect(other).not.toHaveTextContent(globalPattern);
  });

  it("checks attributes positively and negatively without advancing global or sticky RegExp lastIndex", () => {
    render(<a href="/w/ws-1/research/job-9" data-state="running">View Job</a>);
    const link = screen.getByRole("link", { name: "View Job" });
    const globalHref = /research\/job-\d+/g;
    const stickyState = /running/y;

    expect(link).toHaveAttribute("href");
    expect(link).not.toHaveAttribute("aria-disabled");
    expect(link).toHaveAttribute("data-state", "running");
    expect(link).not.toHaveAttribute("data-state", "cancelled");

    expect(link).toHaveAttribute("href", globalHref);
    expect(link).toHaveAttribute("href", globalHref);
    expect(globalHref.lastIndex).toBe(0);

    expect(link).toHaveAttribute("data-state", stickyState);
    expect(link).toHaveAttribute("data-state", stickyState);
    expect(stickyState.lastIndex).toBe(0);
    expect(link).not.toHaveAttribute("href", /completed/g);
  });

  it("supports positive and negative assertions for toHaveFocus and toHaveValue", () => {
    render(
      <div>
        <input aria-label="Search count" type="number" defaultValue={12} />
        <button type="button">Focusable</button>
        <select aria-label="Topics" multiple defaultValue={["a", "b"]}>
          <option value="a">A</option>
          <option value="b">B</option>
          <option value="c">C</option>
        </select>
      </div>
    );

    const numberInput = screen.getByLabelText("Search count");
    const button = screen.getByRole("button", { name: "Focusable" });
    const multiSelect = screen.getByLabelText("Topics");

    button.focus();
    expect(button).toHaveFocus();
    expect(numberInput).not.toHaveFocus();

    expect(numberInput).toHaveValue(12);
    expect(numberInput).not.toHaveValue(15);
    expect(multiSelect).toHaveValue(["a", "b"]);
    expect(multiSelect).not.toHaveValue(["a"]);
  });
});
