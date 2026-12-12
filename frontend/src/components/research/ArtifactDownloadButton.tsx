"use client";

import React, { useState } from "react";
import { Button } from "@/components/ui/Button";
import { artifactsApi } from "@/lib/api/artifacts";

interface ArtifactDownloadButtonProps {
  workspaceId: string;
  jobId: string;
  artifactId: string;
  fileName: string;
  fileSizeBytes?: number | null;
  className?: string;
}

export function ArtifactDownloadButton({
  workspaceId,
  jobId,
  artifactId,
  fileName,
  fileSizeBytes,
  className = "",
}: ArtifactDownloadButtonProps) {
  const [isDownloading, setIsDownloading] = useState(false);
  const [downloadError, setDownloadError] = useState<string | null>(null);

  const handleDownload = async () => {
    setIsDownloading(true);
    setDownloadError(null);

    try {
      await artifactsApi.downloadArtifact(workspaceId, jobId, artifactId, fileName);
    } catch (err) {
      setDownloadError(err instanceof Error ? err.message : "Download failed");
    } finally {
      setIsDownloading(false);
    }
  };

  const formattedSize =
    fileSizeBytes && fileSizeBytes > 0
      ? fileSizeBytes < 1024
        ? `${fileSizeBytes} B`
        : fileSizeBytes < 1024 * 1024
        ? `${(fileSizeBytes / 1024).toFixed(1)} KB`
        : `${(fileSizeBytes / (1024 * 1024)).toFixed(1)} MB`
      : null;

  return (
    <div className="inline-flex flex-col">
      <Button
        variant="outline"
        size="sm"
        isLoading={isDownloading}
        disabled={isDownloading}
        onClick={handleDownload}
        className={`text-xs axiom-border hover:axiom-bg-hover axiom-text-primary inline-flex items-center space-x-1.5 ${className}`}
      >
        <span>⬇</span>
        <span>Download {fileName}</span>
        {formattedSize && (
          <span className="text-[10px] axiom-text-muted font-mono ml-1">
            ({formattedSize})
          </span>
        )}
      </Button>
      {downloadError && (
        <span className="text-[10px] axiom-text-error mt-1">
          {downloadError}
        </span>
      )}
    </div>
  );
}
