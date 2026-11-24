"use client";

import { useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import { getHistory, type HistoryResponse } from "@/lib/api";
import JobRow from "@/components/JobRow";

const PER_PAGE = 20;

export default function HistoryPage() {
  const [page, setPage] = useState(1);
  const [data, setData] = useState<HistoryResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    getHistory(page, PER_PAGE)
      .then((res) => {
        if (!cancelled) setData(res);
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Could not load your history.");
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [page]);

  const totalPages = data ? Math.max(1, Math.ceil(data.total / data.per_page)) : 1;

  return (
    <div>
      <h2 className="text-xl font-bold text-ink-900">Conversion history</h2>
      <p className="mt-1 text-sm text-ink-500">
        Your past conversions. Download links expire after 60 minutes.
      </p>

      {error && (
        <p className="mt-4 rounded-lg bg-red-50 px-4 py-3 text-sm text-red-800" role="alert">
          {error}
        </p>
      )}

      {loading && !data ? (
        <div className="py-10 text-center" role="status">
          <Loader2 className="mx-auto h-8 w-8 animate-spin text-brand-600" aria-hidden="true" />
          <p className="mt-3 text-sm text-ink-500">Loading your history…</p>
        </div>
      ) : data && data.jobs.length === 0 ? (
        <p className="mt-4 rounded-xl border border-slate-200 bg-white p-6 text-sm text-ink-500">
          No conversions yet. Convert a file and it will appear here.
        </p>
      ) : data ? (
        <>
          <p className="mt-4 text-sm text-ink-500">
            {data.total} conversion{data.total === 1 ? "" : "s"} · page {data.page} of{" "}
            {totalPages}
          </p>
          <ul className="mt-3 divide-y divide-slate-200 rounded-xl border border-slate-200 bg-white shadow-sm">
            {data.jobs.map((job) => (
              <JobRow key={job.job_id} job={job} />
            ))}
          </ul>
          <div className="mt-4 flex items-center justify-between gap-3">
            <button
              type="button"
              disabled={page <= 1 || loading}
              onClick={() => setPage((p) => Math.max(1, p - 1))}
              className="rounded-lg bg-white px-4 py-2 text-sm font-medium text-ink-900 ring-1 ring-slate-300 hover:bg-slate-100 disabled:cursor-not-allowed disabled:opacity-50"
            >
              ← Previous
            </button>
            <span className="text-sm text-ink-500">
              Page {page} of {totalPages}
            </span>
            <button
              type="button"
              disabled={page >= totalPages || loading}
              onClick={() => setPage((p) => p + 1)}
              className="rounded-lg bg-white px-4 py-2 text-sm font-medium text-ink-900 ring-1 ring-slate-300 hover:bg-slate-100 disabled:cursor-not-allowed disabled:opacity-50"
            >
              Next →
            </button>
          </div>
        </>
      ) : null}
    </div>
  );
}
