import { describe, expect, it } from "vitest";
import { isWorkspaceNavigationItemActive } from "@/lib/workspace-navigation";

describe("workspace navigation active state", () => {
  it("matches the Overview route exactly", () => {
    expect(isWorkspaceNavigationItemActive({ pathname: "/w/ws-1", hash: "", href: "/w/ws-1", exact: true })).toBe(true);
    expect(isWorkspaceNavigationItemActive({ pathname: "/w/ws-1/projects", hash: "", href: "/w/ws-1", exact: true })).toBe(false);
  });

  it("matches nested project and research routes by path segment", () => {
    expect(isWorkspaceNavigationItemActive({ pathname: "/w/ws-1/projects/proj-2", hash: "", href: "/w/ws-1/projects", subtree: true })).toBe(true);
    expect(isWorkspaceNavigationItemActive({ pathname: "/w/ws-1/research/job-1/report", hash: "", href: "/w/ws-1/research", subtree: true })).toBe(true);
    expect(isWorkspaceNavigationItemActive({ pathname: "/w/ws-1/researching", hash: "", href: "/w/ws-1/research", subtree: true })).toBe(false);
  });

  it("activates Activity on its dedicated route without treating the Overview anchor as the same destination", () => {
    expect(isWorkspaceNavigationItemActive({ pathname: "/w/ws-1/activity", hash: "", href: "/w/ws-1/activity", subtree: true })).toBe(true);
    expect(isWorkspaceNavigationItemActive({ pathname: "/w/ws-1/activity/recent", hash: "", href: "/w/ws-1/activity", subtree: true })).toBe(true);
    expect(isWorkspaceNavigationItemActive({ pathname: "/w/ws-1", hash: "#activity", href: "/w/ws-1/activity", subtree: true })).toBe(false);
  });

  it("keeps New Research separate from All Research", () => {
    expect(isWorkspaceNavigationItemActive({
      pathname: "/w/ws-1/research/new",
      hash: "",
      href: "/w/ws-1/research",
      subtree: true,
      excludedPaths: ["/w/ws-1/research/new"],
    })).toBe(false);
    expect(isWorkspaceNavigationItemActive({ pathname: "/w/ws-1/research", hash: "", href: "/w/ws-1/research", subtree: true })).toBe(true);
  });

  it("activates only the matching Overview anchor", () => {
    expect(isWorkspaceNavigationItemActive({ pathname: "/w/ws-1", hash: "#activity", href: "/w/ws-1#activity", expectedHash: "#activity" })).toBe(true);
    expect(isWorkspaceNavigationItemActive({ pathname: "/w/ws-1", hash: "#analytics", href: "/w/ws-1#activity", expectedHash: "#activity" })).toBe(false);
    expect(isWorkspaceNavigationItemActive({ pathname: "/w/ws-1/knowledge", hash: "#activity", href: "/w/ws-1#activity", expectedHash: "#activity" })).toBe(false);
  });
});
