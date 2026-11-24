"use client";

import { useState } from "react";
import { Download } from "lucide-react";
import { downloadFile, type JobSummary } from "@/lib/api";

export function formatBytes(bytes: number | null): string {
  if (bytes === null || bytes === undefined) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function statusBadge(status: string) {
  switch (status) {
    case "completed":
      return "bg-emerald-50 text-emerald-700";
    case "failed":
      return "bg-red-50 text-red-700";
    case "processing":
    case "queued":
    case "uploaded":
      return "bg-brand-50 text-brand-700";
    default:
      return "bg-slate-100 text-ink-700";
  }
}

export function formatDate(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" });
}

/** One conversion row, shared by the dashboard overview and history pages. */
export default function JobRow({ job }: { job: JobSummary }) {
  const [downloading, setDownloading] = useState(false);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const canDownload = job.status === "completed" && job.download_url !== null;

  // Authenticated fetch (Bearer when signed in, ff_guest cookie for
  // guests) — never a plain <a>: a copied URL must not let an anonymous
  // person download a user-owned file.
  async function handleDownload() {
    if (!job.download_url || downloading) return;
    setDownloading(true);
    setDownloadError(null);
    try {
      await downloadFile(
        job.download_url,
        job.output_filename ?? "converted",
      );
    } catch (err) {
      setDownloadError(
        err instanceof Error ? err.message : "Download unavailable.",
      );
    } finally {
      setDownloading(false);
    }
  }

  return (
    <li className="flex flex-col gap-2 px-4 py-4 sm:flex-row sm:items-center sm:justify-between">
      <div className="min-w-0">
        <p className="truncate text-sm font-semibold text-ink-900">
          {job.original_filename ?? job.conversion}
        </p>
        <p className="mt-0.5 text-xs text-ink-500">
          {job.conversion} · {job.input_format} → {job.output_format} ·{" "}
          {formatDate(job.created_at)}
          {job.output_filename ? ` · ${job.output_filename}` : ""}
          {job.output_size_bytes !== null
            ? ` (${formatBytes(job.output_size_bytes)})`
            : ""}
        </p>
        {job.status === "failed" && job.error_message && (
          <p className="mt-1 text-xs text-red-700">{job.error_message}</p>
        )}
        {downloadError && (
          <p className="mt-1 text-xs text-red-700" role="alert">
            {downloadError}
          </p>
        )}
      </div>
      <div className="flex shrink-0 items-center gap-3">
        <span
          className={`inline-block rounded-full px-3 py-1 text-xs font-medium capitalize ${statusBadge(job.status)}`}
        >
          {job.status}
        </span>
        {canDownload ? (
          <button
            type="button"
            onClick={handleDownload}
            disabled={downloading}
            className="inline-flex items-center gap-1 rounded-lg bg-brand-600 px-3 py-2 text-xs font-medium text-white hover:bg-brand-700 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <Download className="h-3.5 w-3.5" aria-hidden="true" />
            {downloading ? "Downloading…" : "Download"}
          </button>
        ) : (
          <span className="text-xs text-ink-500">
            {job.status === "completed"
              ? "Download no longer available"
              : "No download yet"}
          </span>
        )}
      </div>
    </li>
  );
}
