"use client";

import Link from "next/link";
import type { ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { ArrowUpRight, FileText, FlaskConical, FolderOpen, ShieldCheck } from "lucide-react";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/Card";
import { documentsApi, documentKeys } from "@/lib/api/documents";

export function DataPrivacySettings({ workspaceId }: { workspaceId: string }) {
  const base = `/w/${encodeURIComponent(workspaceId)}`;
  const deletionPolicy = useQuery({
    queryKey: documentKeys.deletionPolicy(workspaceId),
    queryFn: () => documentsApi.getDeletionPolicy(workspaceId),
    enabled: Boolean(workspaceId),
    retry: false,
    staleTime: 0,
    refetchOnMount: "always",
  });
  const deletionAvailability = deletionPolicy.isSuccess && !deletionPolicy.isFetching
    ? deletionPolicy.data.permanent_delete_enabled ? "Currently enabled in the existing guarded workflow; eligibility checks still apply." : "Currently unavailable in the existing workflow."
    : "Availability could not be confirmed. Treat permanent deletion as unavailable.";
  return <div className="space-y-5">
    <header><h2 className="text-xl font-semibold axiom-text-primary">Data &amp; privacy</h2><p className="mt-1 text-sm axiom-text-muted">Manage existing workspace data through its current authorized interfaces and review what the application supports.</p></header>
    <Card><CardHeader><CardTitle>Manage your workspace data</CardTitle><CardDescription>These links open existing workspace tools; Settings does not create copies or exports.</CardDescription></CardHeader><CardContent className="grid gap-3 sm:grid-cols-3">
      <LinkCard href={`${base}/knowledge?tab=documents`} icon={<FolderOpen className="h-4 w-4" aria-hidden="true" />} title="Documents" description="Open Knowledge Base document management." />
      <LinkCard href={`${base}/research`} icon={<FlaskConical className="h-4 w-4" aria-hidden="true" />} title="Research history" description="Review research in All Research." />
      <LinkCard href={`${base}/knowledge?tab=reports`} icon={<FileText className="h-4 w-4" aria-hidden="true" />} title="Reports and exports" description="Open existing report and artifact management." />
    </CardContent></Card>
    <Card><CardHeader><CardTitle>Removal and retention</CardTitle><CardDescription>Different actions affect different records.</CardDescription></CardHeader><CardContent className="space-y-4 text-sm axiom-text-muted">
      <section><h3 className="font-medium axiom-text-primary">Remove a document from a project</h3><p className="mt-1">This removes that project association. It does not permanently delete the workspace document or its associations with other projects.</p></section>
      <section><h3 className="font-medium axiom-text-primary">Project and workspace deletion</h3><p className="mt-1">These use soft deletion and remove items from ordinary navigation. Associated historical records may be retained but are not necessarily accessible through normal routes. No retention period, restoration guarantee, or physical-erasure guarantee is stated here.</p></section>
      <section><h3 className="font-medium axiom-text-primary">Permanent document deletion</h3><p className="mt-1">{deletionAvailability} When enabled, the existing guarded flow remains subject to processing state and historical-reference protections. This page does not enable or control deletion.</p>{deletionPolicy.isFetching && <p role="status" className="mt-1 text-xs">Checking current availability…</p>}{deletionPolicy.isError && <Button type="button" size="sm" variant="outline" className="mt-2" onClick={() => void deletionPolicy.refetch()}>Check availability again</Button>}</section>
      <Alert variant="warning" title="Active work">Workspace soft deletion does not automatically cancel active research jobs or document-processing work.</Alert>
    </CardContent></Card>
    <Card><CardHeader><CardTitle>Reports and account operations</CardTitle><CardDescription>Existing report access remains subject to each research item’s availability and authorization.</CardDescription></CardHeader><CardContent className="space-y-3 text-sm axiom-text-muted">
      <p>Available reports and artifacts can be reviewed or downloaded through existing research interfaces. Not every research job has a downloadable report. This page does not provide bulk research export.</p>
      <div className="flex items-start gap-2"><ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 axiom-text-muted" aria-hidden="true" /><p>Account-wide data export, permanent account deletion, and bulk permanent workspace-data erasure are not currently supported.</p></div>
      <p>No account deletion, bulk export, restoration, or erasure controls are available here.</p>
    </CardContent></Card>
  </div>;
}

function LinkCard({ href, icon, title, description }: { href: string; icon: ReactNode; title: string; description: string }) {
  return <Link href={href} aria-label={`${title}: ${description}`} className="flex min-h-24 items-start gap-3 rounded-md border axiom-border-interactive p-4 text-left transition-colors hover:axiom-bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:axiom-ring-focus"><span className="mt-0.5 axiom-text-muted">{icon}</span><span><span className="block font-medium axiom-text-primary">{title}<ArrowUpRight className="ml-1 inline h-3 w-3" aria-hidden="true" /></span><span className="mt-1 block text-xs axiom-text-muted">{description}</span></span></Link>;
}
