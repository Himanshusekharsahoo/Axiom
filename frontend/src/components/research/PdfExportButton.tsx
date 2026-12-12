"use client";

import React, { useEffect, useRef, useState } from "react";
import { Download, Check, AlertCircle } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Spinner } from "@/components/ui/Spinner";
import { downloadReportPdf } from "@/lib/pdf/report-pdf-generator";
import type { ResearchJobResponse } from "@/types/research";
import type { CitationResponse } from "@/types/research";

interface PdfExportButtonProps {
  job: ResearchJobResponse;
  activeVersion?: "polished" | "draft";
  projectName?: string;
  className?: string;
  citations?: CitationResponse[];
}

export function PdfExportButton({
  job,
  activeVersion = "polished",
  projectName,
  className = "",
  citations,
}: PdfExportButtonProps) {
  const [isExporting, setIsExporting] = useState<boolean>(false);
  const [exportSuccess, setExportSuccess] = useState<boolean>(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const exportInFlightRef = useRef(false);
  const successTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => () => {
    if (successTimerRef.current) clearTimeout(successTimerRef.current);
  }, []);

  // Check if target version content exists
  const hasPolished = !!job.polished_article;
  const hasDraft = !!job.draft_article;

  // Determine effective export version
  const effectiveVersion: "polished" | "draft" =
    activeVersion === "polished" && hasPolished
      ? "polished"
      : activeVersion === "draft" && hasDraft
      ? "draft"
      : hasPolished
      ? "polished"
      : "draft";

  const isEnabled = hasPolished || hasDraft;

  const handleExport = async (e: React.MouseEvent) => {
    e.preventDefault();
    if (exportInFlightRef.current || !isEnabled) return;

    exportInFlightRef.current = true;
    setIsExporting(true);
    setErrorMessage(null);
    setExportSuccess(false);

    try {
      await downloadReportPdf(job, {
        version: effectiveVersion,
        projectName,
        citations,
      });
      setExportSuccess(true);
      successTimerRef.current = setTimeout(() => setExportSuccess(false), 3000);
    } catch {
      setErrorMessage("PDF export could not be completed. Please try again.");
    } finally {
      exportInFlightRef.current = false;
      setIsExporting(false);
    }
  };

  return (
    <div className={`relative inline-block ${className}`}>
      <Button
        type="button"
        size="sm"
        variant="neutralSecondary"
        onClick={handleExport}
        disabled={!isEnabled || isExporting}
        aria-label={!isEnabled ? "PDF export unavailable until a report is available" : `Export ${effectiveVersion} report as PDF`}
        className="font-medium text-xs flex items-center space-x-1.5 px-3 py-1.5"
        title={
          !isEnabled
            ? "PDF export is available once research report is compiled."
            : `Export the ${effectiveVersion === "polished" ? "polished" : "draft"} report currently displayed as PDF`
        }
      >
        {isExporting ? (
          <>
            <Spinner size="sm" className="axiom-text-muted" />
            <span>Compiling PDF...</span>
          </>
        ) : exportSuccess ? (
          <>
            <Check className="w-3.5 h-3.5 axiom-text-success" />
            <span role="status" aria-live="polite">PDF exported</span>
          </>
        ) : (
          <>
            <Download className="w-3.5 h-3.5" />
            <span>Export PDF</span>
          </>
        )}
      </Button>

      {errorMessage && (
        <div role="alert" className="absolute right-0 top-full mt-1.5 z-20 w-64 p-2 rounded border axiom-alert-error text-[11px] flex items-start space-x-1.5 shadow-lg">
          <AlertCircle className="w-3.5 h-3.5 mt-0.5 shrink-0" />
          <span>{errorMessage}</span>
        </div>
      )}
    </div>
  );
}
