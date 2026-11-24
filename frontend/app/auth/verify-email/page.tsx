"use client";

import { Suspense, useEffect, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { CheckCircle2, Loader2, XCircle } from "lucide-react";
import { verifyEmail, resendVerification } from "@/lib/api";

type State = "loading" | "success" | "error";

function VerifyEmailInner() {
  const searchParams = useSearchParams();
  const token = searchParams.get("token");
  const [state, setState] = useState<State>(token ? "loading" : "error");
  const [error, setError] = useState<string | null>(
    token ? null : "No verification token was provided. Check the link in your email and try again.",
  );
  const [resendEmail, setResendEmail] = useState("");
  const [resending, setResending] = useState(false);
  const [resendMessage, setResendMessage] = useState<string | null>(null);

  async function onResend() {
    if (!resendEmail.trim()) {
      setResendMessage("Enter the email address you registered with.");
      return;
    }
    setResending(true);
    setResendMessage(null);
    await resendVerification(resendEmail.trim());
    setResending(false);
    setResendMessage(
      "If an account exists for that email, a new verification link has been sent. Check your inbox (and spam folder).",
    );
  }

  useEffect(() => {
    if (!token) return;
    let cancelled = false;
    verifyEmail(token)
      .then(() => {
        if (!cancelled) setState("success");
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setError(
          err instanceof Error
            ? err.message
            : "Email verification failed. The link may have expired.",
        );
        setState("error");
      });
    return () => {
      cancelled = true;
    };
  }, [token]);

  return (
    <div className="mx-auto max-w-md px-4 py-14 sm:px-6">
      <div className="rounded-xl border border-slate-200 bg-white p-6 text-center shadow-sm sm:p-8">
        {state === "loading" && (
          <div role="status">
            <Loader2 className="mx-auto h-10 w-10 animate-spin text-brand-600" aria-hidden="true" />
            <h1 className="mt-4 text-2xl font-bold text-ink-900">Verifying your email…</h1>
            <p className="mt-2 text-sm text-ink-500">This only takes a moment.</p>
          </div>
        )}
        {state === "success" && (
          <div role="status">
            <CheckCircle2 className="mx-auto h-10 w-10 text-emerald-600" aria-hidden="true" />
            <h1 className="mt-4 text-2xl font-bold text-ink-900">Email verified</h1>
            <p className="mt-2 text-sm text-ink-500">
              Your email address is confirmed. You can now sign in to FileFlow.
            </p>
            <Link
              href="/auth/login"
              className="mt-6 inline-block rounded-lg bg-brand-600 px-5 py-3 text-sm font-medium text-white hover:bg-brand-700"
            >
              Sign in
            </Link>
          </div>
        )}
        {state === "error" && (
          <div role="alert">
            <XCircle className="mx-auto h-10 w-10 text-red-600" aria-hidden="true" />
            <h1 className="mt-4 text-2xl font-bold text-ink-900">Verification failed</h1>
            <p className="mt-2 text-sm text-ink-500">
              {error ?? "Email verification failed. The link may have expired."}
            </p>
            <p className="mt-3 text-sm text-ink-500">
              Try opening the verification link from your email again, or create
              a new account if the link has expired.
            </p>
            <div className="mt-6 border-t border-slate-200 pt-6 text-left">
              <label htmlFor="resend-email" className="block text-sm font-medium text-ink-900">
                Resend verification email
              </label>
              <input
                id="resend-email"
                type="email"
                autoComplete="email"
                placeholder="you@example.com"
                value={resendEmail}
                onChange={(e) => setResendEmail(e.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-ink-900 focus:outline-none focus:ring-2 focus:ring-brand-600"
              />
              <button
                type="button"
                disabled={resending}
                onClick={() => void onResend()}
                className="mt-3 w-full rounded-lg bg-brand-600 px-5 py-3 text-sm font-medium text-white hover:bg-brand-700 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {resending ? "Sending…" : "Resend verification email"}
              </button>
              {resendMessage && (
                <p className="mt-3 text-sm text-ink-500" role="status">
                  {resendMessage}
                </p>
              )}
            </div>
            <div className="mt-6 flex flex-wrap justify-center gap-3">
              <Link
                href="/auth/login"
                className="rounded-lg bg-brand-600 px-5 py-3 text-sm font-medium text-white hover:bg-brand-700"
              >
                Sign in
              </Link>
              <Link
                href="/auth/register"
                className="rounded-lg bg-white px-5 py-3 text-sm font-medium text-ink-900 ring-1 ring-slate-300 hover:bg-slate-100"
              >
                Create a new account
              </Link>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

export default function VerifyEmailPage() {
  return (
    <Suspense
      fallback={
        <div className="mx-auto max-w-md px-4 py-14 text-center sm:px-6" role="status">
          <Loader2 className="mx-auto h-10 w-10 animate-spin text-brand-600" aria-hidden="true" />
          <p className="mt-4 text-sm text-ink-500">Verifying your email…</p>
        </div>
      }
    >
      <VerifyEmailInner />
    </Suspense>
  );
}
