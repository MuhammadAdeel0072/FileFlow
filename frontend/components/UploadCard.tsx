"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { CheckCircle2, Download, Loader2, UploadCloud, XCircle } from "lucide-react";
import { implementedTools, type ImplementedTool } from "@/lib/tools";
import { authFetch, getAccessToken } from "@/lib/auth";
import { getMe, downloadFile } from "@/lib/api";
import { useAuth } from "@/lib/auth-context";

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

// Polling stops after this long; the job may still finish on the server.
const POLL_TIMEOUT_MS = 10 * 60 * 1000;
// A failed status check is retried this many times before giving up.
const MAX_POLL_FAILURES = 5;

type Stage =
  | "idle"
  | "uploading"
  | "processing" // uploaded / queued / processing — indeterminate, never fake %
  | "completed"
  | "failed"
  | "stale"; // polling timed out — job may still be running server-side

interface JobState {
  job_id: string;
  conversion: string;
  status: string;
  output_filename: string | null;
  output_size_bytes: number | null;
  error_message: string | null;
  download_url: string | null;
}

function formatBytes(bytes: number | null): string {
  if (bytes === null || bytes === undefined) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function statusLabel(status: string): string {
  switch (status) {
    case "uploaded":
      return "File received — starting conversion…";
    case "queued":
      return "Waiting in the conversion queue…";
    case "processing":
      return "Converting your file…";
    default:
      return "Working…";
  }
}

/** Select options start at their first choice; text/number options start empty. */
function defaultOptionValues(tool: ImplementedTool): Record<string, string> {
  const values: Record<string, string> = {};
  for (const opt of tool.options ?? []) {
    values[opt.key] = opt.type === "select" ? (opt.choices?.[0] ?? "") : "";
  }
  return values;
}

/**
 * UploadCard — Stage 2: wired to the real API. Stage 3: upload + poll
 * fetches send credentials:"include" and a Bearer token when one is stored,
 * so signed-in users' conversions count against their account; guests keep
 * working exactly as before.
 *
 * Flow: pick a conversion → choose file(s) → POST /api/uploads →
 * poll GET /api/jobs/{id} → completed shows the real output filename,
 * size and a signed Download link. While converting, progress is an
 * honest indeterminate spinner — this UI never invents a percentage.
 *
 * A `?tool=<slug>` query param (from /tools or the homepage popular-tools
 * cards) preselects that conversion on load.
 */
export default function UploadCard() {
  const { user } = useAuth();
  const [tool, setTool] = useState<ImplementedTool>(implementedTools[0]);
  const [files, setFiles] = useState<File[]>([]);
  const [outputFormat, setOutputFormat] = useState<string>(
    implementedTools[0].outputFormats[0],
  );
  const [optionValues, setOptionValues] = useState<Record<string, string>>(() =>
    defaultOptionValues(implementedTools[0]),
  );
  const [isDragging, setIsDragging] = useState(false);
  const [stage, setStage] = useState<Stage>("idle");
  const [job, setJob] = useState<JobState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [downloading, setDownloading] = useState(false);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const [planSlug, setPlanSlug] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const pollTimer = useRef<ReturnType<typeof setInterval> | null>(null);
  const pollStartedAt = useRef<number>(0);
  const pollFailures = useRef<number>(0);
  const preselected = useRef(false);

  const signedIn = user !== null;
  const isPro = planSlug?.toLowerCase() === "pro";
  // Displayed limit: Pro 100 MB, everyone else (guest or Free) 25 MB.
  const maxFileSizeMb = isPro ? 100 : 25;

  // Signed-in users see their own plan limit; guests (or a failed lookup)
  // see the Free guest line. Failure is silent by design.
  useEffect(() => {
    if (!getAccessToken()) return;
    let cancelled = false;
    getMe()
      .then((me) => {
        if (!cancelled) setPlanSlug(typeof me.plan === "string" ? me.plan : null);
      })
      .catch(() => {
        /* fail silently to the guest line */
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // Preselect a tool from ?tool=<slug> (links from /tools and the
  // homepage popular-tools cards). Runs once, on mount.
  useEffect(() => {
    if (preselected.current) return;
    preselected.current = true;
    const slug = new URLSearchParams(window.location.search).get("tool");
    if (slug) pickTool(slug);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    return () => {
      if (pollTimer.current) clearInterval(pollTimer.current);
    };
  }, []);

  function stopPolling() {
    if (pollTimer.current) {
      clearInterval(pollTimer.current);
      pollTimer.current = null;
    }
  }

  function pickTool(slug: string) {
    const next = implementedTools.find((t) => t.slug === slug);
    if (!next) return;
    setTool(next);
    setOutputFormat(next.outputFormats[0]);
    setOptionValues(defaultOptionValues(next));
    setFiles([]);
    setJob(null);
    setError(null);
    setStage("idle");
  }

  function acceptFiles(list: FileList | null) {
    if (!list) return;
    const chosen = Array.from(list);
    const acceptedFormats = tool.inputFormats.map((f) => f.toLowerCase());
    const rejected: string[] = [];
    const valid = chosen.filter((f) => {
      const name = f.name.toLowerCase();
      if (!acceptedFormats.some((fmt) => name.endsWith(fmt))) {
        rejected.push(
          `${f.name} — needs a ${tool.inputFormats.join(" / ")} file`,
        );
        return false;
      }
      if (f.size > maxFileSizeMb * 1024 * 1024) {
        rejected.push(
          `${f.name} — over the ${maxFileSizeMb} MB limit (${formatBytes(f.size)})`,
        );
        return false;
      }
      return true;
    });
    setFiles(tool.multiFile ? valid : valid.slice(0, 1));
    setError(
      rejected.length > 0
        ? `Some files were not added: ${rejected.join("; ")}.`
        : null,
    );
  }

  /** Client-side checks for the tool's required options/files. Backend stays the backstop. */
  function validateBeforeUpload(): string | null {
    if (tool.slug === "pdf-extract-pages") {
      if (!((optionValues.pages ?? "").trim())) {
        return "Enter the pages to extract, e.g. 2-4.";
      }
    }
    if (tool.slug === "image-resize") {
      const width = (optionValues.width ?? "").trim();
      const height = (optionValues.height ?? "").trim();
      if (!width && !height) {
        return "Enter a width and/or a height in pixels to resize the image.";
      }
    }
    if (tool.slug === "pdf-merge" && files.length < 2) {
      return "Choose at least two PDF files to merge.";
    }
    return null;
  }

  async function pollJob(jobId: string) {
    // Give up polling after ~10 minutes — the job may still finish on the
    // server; the user is told to check their history instead of waiting.
    if (Date.now() - pollStartedAt.current > POLL_TIMEOUT_MS) {
      stopPolling();
      setStage("stale");
      return;
    }
    try {
      const res = await authFetch(`/api/jobs/${jobId}`);
      if (!res.ok) throw new Error("Could not check the conversion status.");
      const data: JobState = await res.json();
      pollFailures.current = 0;
      if (data.status === "completed") {
        stopPolling();
        setJob(data);
        setStage("completed");
      } else if (data.status === "failed") {
        stopPolling();
        setJob(data);
        setError(data.error_message ?? "The conversion failed. Please try again.");
        setStage("failed");
      } else {
        setJob(data);
        setStage("processing");
      }
    } catch (err) {
      // Transient poll failure (network blip, brief 5xx): retry a few
      // times before failing the job.
      pollFailures.current += 1;
      if (pollFailures.current >= MAX_POLL_FAILURES) {
        stopPolling();
        setError(err instanceof Error ? err.message : "Something went wrong.");
        setStage("failed");
      }
      // Otherwise keep polling; the status line keeps showing the last
      // known state.
    }
  }

  async function startConversion() {
    if (files.length === 0) {
      setError("Choose a file first.");
      return;
    }
    const validationError = validateBeforeUpload();
    if (validationError) {
      setError(validationError);
      return;
    }
    setError(null);
    setStage("uploading");
    const form = new FormData();
    files.forEach((f) => form.append("files", f));
    form.append("conversion", tool.slug);
    if (tool.outputFormats.length > 1) form.append("output_format", outputFormat);
    const options: Record<string, string | number> = {};
    for (const [key, value] of Object.entries(optionValues)) {
      if (value !== "") {
        const asNumber = Number(value);
        options[key] = Number.isNaN(asNumber) || key === "pages" ? value : asNumber;
      }
    }
    if (Object.keys(options).length > 0) form.append("options", JSON.stringify(options));
    let res: Response;
    try {
      const token = getAccessToken();
      res = await fetch(`${API_URL}/api/uploads`, {
        method: "POST",
        body: form,
        credentials: "include",
        headers: token ? { Authorization: `Bearer ${token}` } : undefined,
      });
    } catch {
      setError("Could not reach the FileFlow server. Is the backend running?");
      setStage("failed");
      return;
    }
    if (!res.ok) {
      let detail = "The upload failed. Please try again.";
      try {
        const body = await res.json();
        if (typeof body.detail === "string") detail = body.detail;
      } catch {
        /* keep the generic message */
      }
      setError(detail);
      setStage("failed");
      return;
    }
    const data: JobState = await res.json();
    if (data.status === "completed") {
      setJob(data);
      setStage("completed");
      return;
    }
    if (data.status === "failed") {
      setJob(data);
      setError(data.error_message ?? "The conversion failed. Please try again.");
      setStage("failed");
      return;
    }
    setJob(data);
    setStage("processing");
    pollStartedAt.current = Date.now();
    pollFailures.current = 0;
    pollTimer.current = setInterval(() => void pollJob(data.job_id), 1000);
  }

  function reset() {
    stopPolling();
    setFiles([]);
    setJob(null);
    setError(null);
    setDownloading(false);
    setDownloadError(null);
    setStage("idle");
    setOptionValues(defaultOptionValues(tool));
  }

  // Authenticated fetch (Bearer when signed in, ff_guest cookie for
  // guests) — never a plain <a>: a copied URL must not let an anonymous
  // person download a user-owned file.
  async function handleDownload() {
    if (!job?.download_url || downloading) return;
    setDownloading(true);
    setDownloadError(null);
    try {
      await downloadFile(job.download_url, job.output_filename ?? "converted");
    } catch (err) {
      setDownloadError(
        err instanceof Error ? err.message : "Download unavailable.",
      );
    } finally {
      setDownloading(false);
    }
  }

  const busy = stage === "uploading" || stage === "processing";
  const acceptAttr = tool.inputFormats.join(",");
  const inputLabel = tool.multiFile
    ? "Choose PDF files (two or more)"
    : `Choose a ${tool.inputFormats.join(" / ")} file`;
  const retentionLine = signedIn
    ? isPro
      ? "Pro: up to 100 MB per file · Files are deleted after 7 days"
      : "Free plan: up to 25 MB per file · Files are deleted after 7 days"
    : "Guest: up to 25 MB per file · Files are deleted after 24 hours";

  return (
    <div
      role="region"
      aria-label="File upload and conversion"
      onDragOver={(e) => {
        e.preventDefault();
        setIsDragging(true);
      }}
      onDragLeave={() => setIsDragging(false)}
      onDrop={(e) => {
        e.preventDefault();
        setIsDragging(false);
        if (!busy) acceptFiles(e.dataTransfer.files);
      }}
      className={`mx-auto mt-10 max-w-2xl rounded-2xl border-2 border-dashed bg-slate-50 p-8 text-center transition-colors sm:p-10 ${
        isDragging ? "border-brand-600 bg-brand-50" : "border-slate-300"
      }`}
    >
      <UploadCloud className="mx-auto h-10 w-10 text-brand-600" aria-hidden="true" />
      <p className="mt-4 text-lg font-semibold text-ink-900">
        Drag and drop your file here
      </p>
      <p className="mt-1 text-sm text-ink-500">{retentionLine}</p>

      {/* Conversion picker */}
      <div className="mt-6 text-left">
        <label htmlFor="conversion" className="block text-sm font-medium text-ink-900">
          What do you want to do?
        </label>
        <select
          id="conversion"
          value={tool.slug}
          disabled={busy}
          onChange={(e) => pickTool(e.target.value)}
          className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-ink-900 focus:outline-none focus:ring-2 focus:ring-brand-600"
        >
          {implementedTools.map((t) => (
            <option key={t.slug} value={t.slug}>
              {t.name} ({t.inputFormats.join("/").toUpperCase()} →{" "}
              {t.outputFormats.join("/").toUpperCase()})
            </option>
          ))}
        </select>
        <p className="mt-1 text-xs text-ink-500">{tool.description}</p>
      </div>

      {/* Output format, when the conversion offers a choice */}
      {tool.outputFormats.length > 1 && (
        <div className="mt-4 text-left">
          <label htmlFor="output-format" className="block text-sm font-medium text-ink-900">
            Output format
          </label>
          <select
            id="output-format"
            value={outputFormat}
            disabled={busy}
            onChange={(e) => setOutputFormat(e.target.value)}
            className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-ink-900 focus:outline-none focus:ring-2 focus:ring-brand-600"
          >
            {tool.outputFormats.map((fmt) => (
              <option key={fmt} value={fmt}>
                {fmt.replace(".", "").toUpperCase()}
              </option>
            ))}
          </select>
        </div>
      )}

      {/* Conversion options */}
      {tool.options && tool.options.length > 0 && (
        <div className="mt-4 grid gap-3 text-left sm:grid-cols-2">
          {tool.options.map((opt) => (
            <div key={opt.key}>
              <label htmlFor={`opt-${opt.key}`} className="block text-sm font-medium text-ink-900">
                {opt.label}
              </label>
              {opt.type === "select" ? (
                <select
                  id={`opt-${opt.key}`}
                  value={optionValues[opt.key] ?? opt.choices?.[0] ?? ""}
                  disabled={busy}
                  onChange={(e) =>
                    setOptionValues((v) => ({ ...v, [opt.key]: e.target.value }))
                  }
                  className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-ink-900 focus:outline-none focus:ring-2 focus:ring-brand-600"
                >
                  {opt.choices?.map((c) => (
                    <option key={c} value={c}>
                      {opt.key === "degrees" ? `${c}°` : c.toUpperCase()}
                    </option>
                  ))}
                </select>
              ) : (
                <input
                  id={`opt-${opt.key}`}
                  type={opt.type}
                  inputMode={opt.type === "number" ? "numeric" : "text"}
                  placeholder={opt.placeholder}
                  value={optionValues[opt.key] ?? ""}
                  disabled={busy}
                  onChange={(e) =>
                    setOptionValues((v) => ({ ...v, [opt.key]: e.target.value }))
                  }
                  className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-ink-900 focus:outline-none focus:ring-2 focus:ring-brand-600"
                />
              )}
            </div>
          ))}
        </div>
      )}

      {/* File picker */}
      <input
        ref={inputRef}
        type="file"
        accept={acceptAttr}
        multiple={Boolean(tool.multiFile)}
        className="hidden"
        aria-label={inputLabel}
        onChange={(e) => acceptFiles(e.target.files)}
      />
      <button
        type="button"
        disabled={busy}
        onClick={() => inputRef.current?.click()}
        className="mt-6 rounded-lg bg-white px-5 py-3 text-sm font-medium text-ink-900 ring-1 ring-slate-300 hover:bg-slate-100 disabled:cursor-not-allowed disabled:opacity-50"
      >
        {inputLabel}
      </button>

      {files.length > 0 && (
        <ul className="mt-4 space-y-1 text-left" aria-label="Selected files">
          {files.map((f) => (
            <li key={f.name} className="truncate rounded-lg bg-white px-3 py-2 text-sm text-ink-900 ring-1 ring-slate-200">
              {f.name} · {formatBytes(f.size)}
            </li>
          ))}
        </ul>
      )}

      <div className="mt-6">
        <button
          type="button"
          disabled={busy || files.length === 0}
          onClick={startConversion}
          className="rounded-lg bg-brand-600 px-6 py-3 text-sm font-medium text-white hover:bg-brand-700 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {stage === "uploading" ? "Uploading…" : "Convert"}
        </button>
      </div>

      {/* Processing — honest indeterminate indicator, no fake % */}
      {stage === "processing" && (
        <div className="mt-6 flex items-center justify-center gap-2 text-sm text-ink-900" role="status">
          <Loader2 className="h-5 w-5 animate-spin text-brand-600" aria-hidden="true" />
          {job ? statusLabel(job.status) : "Converting your file…"}
        </div>
      )}

      {/* Validation / upload error — shown while idle (client-side checks)
          as well as after a failed upload/conversion. */}
      {(stage === "failed" || stage === "idle") && error && (
        <div className="mt-6 flex items-start gap-2 rounded-lg bg-red-50 px-4 py-3 text-left text-sm text-red-800" role="alert">
          <XCircle className="mt-0.5 h-5 w-5 shrink-0" aria-hidden="true" />
          <span>{error}</span>
        </div>
      )}

      {/* Polling timed out — the conversion may still finish server-side. */}
      {stage === "stale" && (
        <div className="mt-6 rounded-lg bg-amber-50 px-4 py-4 text-center" role="status">
          <p className="text-sm font-semibold text-ink-900">
            Still working — this conversion is taking longer than usual.
          </p>
          <p className="mt-1 text-sm text-ink-500">
            {signedIn ? (
              <>
                Check your{" "}
                <Link href="/dashboard/history" className="font-medium text-brand-600 hover:underline">
                  conversion history
                </Link>{" "}
                in a few minutes — your file will appear there when it is ready.
              </>
            ) : (
              "Please wait a few minutes and try again — your file may still be converting."
            )}
          </p>
          <button
            type="button"
            onClick={reset}
            className="mt-4 rounded-lg bg-white px-5 py-2 text-sm font-medium text-ink-900 ring-1 ring-slate-300 hover:bg-slate-100"
          >
            Convert Another File
          </button>
        </div>
      )}

      {/* Success */}
      {stage === "completed" && job && job.download_url && (
        <div className="mt-6 rounded-lg bg-emerald-50 px-4 py-4 text-center" role="status">
          <CheckCircle2 className="mx-auto h-8 w-8 text-emerald-600" aria-hidden="true" />
          <p className="mt-2 text-sm font-semibold text-ink-900">
            Your file is ready — {job.output_filename}
            {job.output_size_bytes !== null && ` (${formatBytes(job.output_size_bytes)})`}
          </p>
          <p className="mt-1 text-xs text-ink-500">
            Download link expires after 60 minutes; the file is deleted after{" "}
            {signedIn ? "7 days" : "24 hours"}.
          </p>
          <div className="mt-4 flex flex-wrap justify-center gap-3">
            <button
              type="button"
              onClick={handleDownload}
              disabled={downloading}
              className="inline-flex items-center gap-2 rounded-lg bg-brand-600 px-5 py-3 text-sm font-medium text-white hover:bg-brand-700 disabled:cursor-not-allowed disabled:opacity-50"
            >
              <Download className="h-4 w-4" aria-hidden="true" />
              {downloading ? "Downloading…" : "Download"}
            </button>
            <button
              type="button"
              onClick={reset}
              className="rounded-lg bg-white px-5 py-3 text-sm font-medium text-ink-900 ring-1 ring-slate-300 hover:bg-slate-100"
            >
              Convert Another File
            </button>
          </div>
          {downloadError && (
            <p className="mt-3 text-xs text-red-700" role="alert">
              {downloadError}
            </p>
          )}
        </div>
      )}

      {stage === "failed" && (
        <button
          type="button"
          onClick={reset}
          className="mt-4 rounded-lg bg-white px-5 py-2 text-sm font-medium text-ink-900 ring-1 ring-slate-300 hover:bg-slate-100"
        >
          Try Again
        </button>
      )}
    </div>
  );
}
