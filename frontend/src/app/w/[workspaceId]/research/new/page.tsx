"use client";

import React from "react";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { ResearchComposer } from "@/components/research/ResearchComposer";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Spinner } from "@/components/ui/Spinner";
import { workspacesApi } from "@/lib/api/workspaces";
import { useAuthStore } from "@/lib/auth-store";
import { workspaceKeys } from "@/lib/query-client";
import type { ResearchJobResponse } from "@/types/research";
import { Breadcrumbs } from "@/components/navigation/Breadcrumbs";

export default function NewResearchPage() {
  const params = useParams();
  const searchParams = useSearchParams();
  const router = useRouter();
  const currentUserId = useAuthStore((state) => state.user?.id);

  const workspaceId = params.workspaceId as string;
  const recoveryJobId = searchParams.get("recoveryJobId") || undefined;
  const prefillJobId = recoveryJobId ? undefined : searchParams.get("prefillJobId") || undefined;
  const defaultProjectId = recoveryJobId ? undefined : searchParams.get("projectId") || undefined;
  const isEditMode = Boolean(prefillJobId);
  const composerModeKey = recoveryJobId
    ? `recovery:${recoveryJobId}`
    : prefillJobId
      ? `edit:${prefillJobId}`
      : "normal";
  const composerKey = `${workspaceId}:${composerModeKey}`;

  const membersQuery = useQuery({
    queryKey: workspaceKeys.members(workspaceId),
    queryFn: () => workspacesApi.listMembers(workspaceId),
    enabled: Boolean(isEditMode && workspaceId && currentUserId),
    retry: false,
  });
  const currentRole = membersQuery.data?.find((member) => member.user_id === currentUserId)?.role;
  const editAuthorized =
    !isEditMode ||
    Boolean(
      currentUserId &&
        !membersQuery.isLoading &&
        !membersQuery.isError &&
        membersQuery.data &&
        (currentRole === "workspace_admin" || currentRole === "researcher")
    );
  const editCheckingAuth = Boolean(
    isEditMode && currentUserId && (membersQuery.isLoading || (membersQuery.isFetching && !membersQuery.data))
  );

  const handleSuccess = (job: ResearchJobResponse) => {
    // Navigate immediately to the live execution timeline of the newly created research job
    router.push(`/w/${workspaceId}/research/${job.id}`);
  };

  return (
    <div className="max-w-4xl mx-auto space-y-6">
      <Breadcrumbs items={[
        { label: "Workspace", href: `/w/${workspaceId}` },
        { label: "All Research", href: `/w/${workspaceId}/research` },
        { label: isEditMode ? "Edit Research" : "New Research" },
      ]} />
      <div className="space-y-3">
        <Link href={`/w/${workspaceId}/research`}>
          <Button variant="ghost" size="sm" className="px-0 text-xs axiom-text-muted hover:axiom-text-primary">
            &larr; Back to All Research
          </Button>
        </Link>
        <div className="space-y-1">
          <h1 className="text-2xl font-semibold tracking-tight axiom-text-primary">
            {isEditMode ? "Edit Research" : "New Research"}
          </h1>
          <p className="max-w-2xl text-sm leading-relaxed axiom-text-muted">
            {isEditMode
              ? "Review and update the research inquiry before starting a new independent job."
              : "Set the project and describe the question you want AXIOM Native to investigate."}
          </p>
        </div>
      </div>

      {isEditMode && editCheckingAuth ? (
        <Card className="axiom-border axiom-bg-elevated p-8">
          <div className="flex items-center justify-center gap-3 text-sm axiom-text-secondary">
            <Spinner size="sm" />
            <span>Checking workspace permissions...</span>
          </div>
        </Card>
      ) : isEditMode && !editAuthorized ? (
        <Card className="axiom-border axiom-bg-elevated p-6">
          <div className="space-y-4">
            <Alert variant="danger" title="Permission required to edit research">
              {membersQuery.isError
                ? "Workspace permissions could not be confirmed. Return to research history and try again."
                : "Your workspace role does not allow editing or creating research."}
            </Alert>
            <Link href={`/w/${workspaceId}/research`}>
              <Button variant="outline" size="sm">Back to research history</Button>
            </Link>
          </div>
        </Card>
      ) : (
        <ResearchComposer
          key={composerKey}
          workspaceId={workspaceId}
          defaultProjectId={defaultProjectId}
          recoveryJobId={recoveryJobId}
          prefillJobId={prefillJobId}
          onSuccess={handleSuccess}
        />
      )}
    </div>
  );
}
