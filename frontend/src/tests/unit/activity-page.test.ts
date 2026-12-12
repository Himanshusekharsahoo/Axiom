import { describe, expect, it } from "vitest";
import { ACTIVITY_CATEGORIES, ACTIVITY_EVENT_TYPES, activityEventCategory } from "@/lib/api/activity";
import { activityKeys } from "@/lib/query-client";
import { actorLabel, eventPresentation, localDateBoundary, localPresetRange, safeActivityPath, safeFailureLabel } from "@/app/w/[workspaceId]/activity/presentation";

const workspaceId = "43b2845b-f4a6-4636-9ff8-bd15a0d1b161";
const researchId = "11111111-2222-4333-8444-555555555555";

describe("Activity frontend contracts", () => {
  it("provides exactly four server categories and twenty distinct event presentations", () => {
    expect(ACTIVITY_CATEGORIES).toEqual(["research", "projects", "documents", "workspace"]);
    expect(ACTIVITY_EVENT_TYPES).toHaveLength(20);
    expect(new Set(ACTIVITY_EVENT_TYPES).size).toBe(20);
    for (const type of ACTIVITY_EVENT_TYPES) expect(eventPresentation(type).title).not.toBe("Workspace activity");
    for (const type of ACTIVITY_EVENT_TYPES) expect(ACTIVITY_CATEGORIES).toContain(activityEventCategory(type));
    expect(activityEventCategory("project.renamed")).toBe("projects");
    expect(activityEventCategory("document.indexed")).toBe("documents");
  });

  it("uses workspace-scoped, filter-specific query identities", () => {
    const filters = { category: "research" as const, sort: "newest" as const };
    expect(activityKeys.listing(workspaceId, filters)).not.toEqual(activityKeys.listing("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", filters));
    expect(activityKeys.listing(workspaceId, filters)).not.toEqual(activityKeys.listing(workspaceId, { ...filters, sort: "oldest" }));
  });

  it("only accepts same-workspace, resource-appropriate internal destinations", () => {
    expect(safeActivityPath(`/w/${workspaceId}/research/${researchId}`, workspaceId, "research_job")).toBe(`/w/${workspaceId}/research/${researchId}`);
    expect(safeActivityPath(`/w/${workspaceId}/research/${researchId}`, workspaceId, "project")).toBeNull();
    expect(safeActivityPath("https://example.com", workspaceId, "research_job")).toBeNull();
    expect(safeActivityPath(`/w/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa/research/${researchId}`, workspaceId, "research_job")).toBeNull();
  });

  it("converts local date selections using local calendar boundaries", () => {
    const start = localDateBoundary("2026-03-08");
    const through = localDateBoundary("2026-03-08", true);
    expect(start).not.toBeNull();
    expect(through).not.toBeNull();
    const startDate = new Date(start!);
    const endDate = new Date(through!);
    expect([startDate.getFullYear(), startDate.getMonth(), startDate.getDate(), startDate.getHours()]).toEqual([2026, 2, 8, 0]);
    expect([endDate.getFullYear(), endDate.getMonth(), endDate.getDate(), endDate.getHours()]).toEqual([2026, 2, 9, 0]);
    expect(localDateBoundary("2026-02-30")).toBeNull();
  });

  it("uses safe actor and failure labels and provides an unknown-event fallback", () => {
    expect(actorLabel("user")).toBe("User");
    expect(actorLabel("worker")).toBe("Worker");
    expect(actorLabel("system")).toBe("System");
    expect(actorLabel("unknown")).not.toBe("You");
    expect(safeFailureLabel("provider")).toBeTruthy();
    expect(safeFailureLabel("raw exception text")).toBeNull();
    expect(eventPresentation("future.event").title).toBe("Workspace activity");
  });

  it("calculates preset ranges from local midnights rather than fixed UTC offsets", () => {
    const now = new Date(2026, 2, 10, 15, 30);
    const range = localPresetRange("7days", now);
    const from = new Date(range.from);
    const before = new Date(range.before);
    expect([from.getFullYear(), from.getMonth(), from.getDate(), from.getHours()]).toEqual([2026, 2, 4, 0]);
    expect([before.getFullYear(), before.getMonth(), before.getDate(), before.getHours()]).toEqual([2026, 2, 11, 0]);
  });
});
