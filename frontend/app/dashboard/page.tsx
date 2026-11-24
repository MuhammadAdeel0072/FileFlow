"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Loader2 } from "lucide-react";
import { getDashboardOverview, type DashboardOverview } from "@/lib/api";
import JobRow, { formatDate } from "@/components/JobRow";

export default function DashboardPage() {
  const [overview, setOverview] = useState<DashboardOverview | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    getDashboardOverview()
      .then((data) => {
        if (!cancelled) setOverview(data);
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(
            err instanceof Error ? err.message : "Could not load the dashboard.",
          );
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  if (error) {
    return (
      <p className="rounded-lg bg-red-50 px-4 py-3 text-sm text-red-800" role="alert">
        {error}
      </p>
    );
  }

  if (!overview) {
    return (
      <div className="py-10 text-center" role="status">
        <Loader2 className="mx-auto h-8 w-8 animate-spin text-brand-600" aria-hidden="true" />
        <p className="mt-3 text-sm text-ink-500">Loading your dashboard…</p>
      </div>
    );
  }

  const { plan, usage, recent_jobs } = overview;
  const remaining =
    usage.conversions_remaining === null
      ? "Unlimited"
      : String(usage.conversions_remaining);

  return (
    <div className="space-y-6">
      <div className="grid gap-4 sm:grid-cols-2">
        {/* Current plan */}
        <section
          className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm"
          aria-labelledby="plan-heading"
        >
          <h2 id="plan-heading" className="text-sm font-medium uppercase tracking-wide text-ink-500">
            Current plan
          </h2>
          <p className="mt-2 text-2xl font-bold text-ink-900">{plan.name}</p>
          <ul className="mt-3 space-y-1 text-sm text-ink-700">
            <li>
              {plan.monthly_conversion_limit === null
                ? "Unlimited conversions per month"
                : `${plan.monthly_conversion_limit} conversions per month`}
            </li>
            <li>Up to {plan.max_file_size_mb} MB per file</li>
            <li>History kept for {plan.history_days} days</li>
          </ul>
          <p className="mt-4 text-xs text-ink-500">
            <Link href="/dashboard/settings" className="font-medium text-brand-600 hover:underline">
              Manage your account
            </Link>
          </p>
        </section>

        {/* Monthly usage */}
        <section
          className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm"
          aria-labelledby="usage-heading"
        >
          <h2 id="usage-heading" className="text-sm font-medium uppercase tracking-wide text-ink-500">
            Monthly usage
          </h2>
          <p className="mt-2 text-2xl font-bold text-ink-900">
            {usage.conversions_used} used · {remaining} remaining
          </p>
          <p className="mt-3 text-sm text-ink-500">
            {formatDate(usage.period_start)} — {formatDate(usage.period_end)}
          </p>
          <p className="mt-1 text-sm text-ink-500">
            Usage resets at the start of each month.
          </p>
        </section>
      </div>

      {/* Recent conversions */}
      <section aria-labelledby="recent-heading">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 id="recent-heading" className="text-xl font-bold text-ink-900">
            Recent conversions
          </h2>
          <Link
            href="/"
            className="rounded-lg bg-brand-600 px-4 py-2 text-sm font-medium text-white hover:bg-brand-700"
          >
            Convert another file
          </Link>
        </div>
        {recent_jobs.length === 0 ? (
          <div className="mt-4 rounded-xl border border-slate-200 bg-white p-6 text-sm text-ink-500">
            <p>No conversions yet.</p>
            <p className="mt-1">
              <Link href="/" className="font-medium text-brand-600 hover:underline">
                Convert your first file on the homepage
              </Link>{" "}
              — it will show up here.
            </p>
          </div>
        ) : (
          <ul className="mt-4 divide-y divide-slate-200 rounded-xl border border-slate-200 bg-white shadow-sm">
            {recent_jobs.map((job) => (
              <JobRow key={job.job_id} job={job} />
            ))}
          </ul>
        )}
        {recent_jobs.length > 0 && (
          <p className="mt-3 text-sm">
            <Link href="/dashboard/history" className="font-medium text-brand-600 hover:underline">
              View full history →
            </Link>
          </p>
        )}
      </section>
    </div>
  );
}
