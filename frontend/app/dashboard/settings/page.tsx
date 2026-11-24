"use client";

import { useEffect, useState } from "react";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import { CheckCircle2, Loader2 } from "lucide-react";
import {
  changePassword,
  deleteAccount,
  getAccountMe,
  type AccountMe,
} from "@/lib/api";
import { useAuth } from "@/lib/auth-context";
import { formatDate } from "@/components/JobRow";

const passwordSchema = z
  .object({
    currentPassword: z.string().min(1, "Enter your current password."),
    newPassword: z.string().min(8, "New password must be at least 8 characters."),
    confirmPassword: z.string().min(1, "Confirm your new password."),
  })
  .refine((v) => v.newPassword === v.confirmPassword, {
    message: "Passwords do not match.",
    path: ["confirmPassword"],
  });

type PasswordFormValues = z.infer<typeof passwordSchema>;

const inputClass =
  "mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-ink-900 focus:outline-none focus:ring-2 focus:ring-brand-600";

export default function SettingsPage() {
  const { logout } = useAuth();
  const [account, setAccount] = useState<AccountMe | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [pwMessage, setPwMessage] = useState<{ ok: boolean; text: string } | null>(null);
  const [deleteArmed, setDeleteArmed] = useState(false);
  const [deletePassword, setDeletePassword] = useState("");
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);

  const {
    register,
    handleSubmit,
    reset,
    formState: { errors, isSubmitting },
  } = useForm<PasswordFormValues>({ resolver: zodResolver(passwordSchema) });

  useEffect(() => {
    let cancelled = false;
    getAccountMe()
      .then((data) => {
        if (!cancelled) setAccount(data);
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setLoadError(
            err instanceof Error ? err.message : "Could not load your account.",
          );
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  async function onPasswordSubmit(values: PasswordFormValues) {
    setPwMessage(null);
    try {
      await changePassword(values.currentPassword, values.newPassword);
      reset();
      setPwMessage({ ok: true, text: "Your password has been changed." });
    } catch (err) {
      setPwMessage({
        ok: false,
        text: err instanceof Error ? err.message : "Could not change your password.",
      });
    }
  }

  async function onDeleteConfirm() {
    if (!deleteArmed) {
      setDeleteArmed(true);
      return;
    }
    if (!deletePassword) {
      setDeleteError("Enter your current password to delete your account.");
      return;
    }
    setDeleting(true);
    setDeleteError(null);
    try {
      await deleteAccount(deletePassword);
      // Clear AuthContext (setUser(null)) and go home signed out.
      await logout();
    } catch (err) {
      setDeleteError(
        err instanceof Error ? err.message : "Could not delete your account.",
      );
      setDeleteArmed(false);
    } finally {
      setDeleting(false);
    }
  }

  if (loadError) {
    return (
      <p className="rounded-lg bg-red-50 px-4 py-3 text-sm text-red-800" role="alert">
        {loadError}
      </p>
    );
  }

  if (!account) {
    return (
      <div className="py-10 text-center" role="status">
        <Loader2 className="mx-auto h-8 w-8 animate-spin text-brand-600" aria-hidden="true" />
        <p className="mt-3 text-sm text-ink-500">Loading your settings…</p>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      {/* Profile */}
      <section
        className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm"
        aria-labelledby="profile-heading"
      >
        <h2 id="profile-heading" className="text-xl font-bold text-ink-900">Profile</h2>
        <dl className="mt-4 space-y-2 text-sm">
          <div className="flex flex-wrap gap-2">
            <dt className="w-32 font-medium text-ink-500">Email</dt>
            <dd className="text-ink-900">{account.email}</dd>
          </div>
          <div className="flex flex-wrap gap-2">
            <dt className="w-32 font-medium text-ink-500">Email verified</dt>
            <dd>
              {account.email_verified ? (
                <span className="inline-block rounded-full bg-emerald-50 px-3 py-1 text-xs font-medium text-emerald-700">
                  Verified
                </span>
              ) : (
                <span className="inline-block rounded-full bg-amber-50 px-3 py-1 text-xs font-medium text-amber-700">
                  Not verified — check your inbox for the verification link
                </span>
              )}
            </dd>
          </div>
          <div className="flex flex-wrap gap-2">
            <dt className="w-32 font-medium text-ink-500">Plan</dt>
            <dd className="text-ink-900">{account.plan}</dd>
          </div>
          <div className="flex flex-wrap gap-2">
            <dt className="w-32 font-medium text-ink-500">Member since</dt>
            <dd className="text-ink-900">{formatDate(account.created_at)}</dd>
          </div>
          <div className="flex flex-wrap gap-2">
            <dt className="w-32 font-medium text-ink-500">This month</dt>
            <dd className="text-ink-900">
              {account.usage.conversions_used} used ·{" "}
              {account.usage.conversions_remaining === null
                ? "unlimited remaining"
                : `${account.usage.conversions_remaining} remaining`}
            </dd>
          </div>
        </dl>
      </section>

      {/* Change password */}
      <section
        className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm"
        aria-labelledby="password-heading"
      >
        <h2 id="password-heading" className="text-xl font-bold text-ink-900">
          Change password
        </h2>
        {pwMessage && (
          <p
            className={`mt-4 flex items-start gap-2 rounded-lg px-4 py-3 text-sm ${
              pwMessage.ok ? "bg-emerald-50 text-emerald-800" : "bg-red-50 text-red-800"
            }`}
            role={pwMessage.ok ? "status" : "alert"}
          >
            {pwMessage.ok && <CheckCircle2 className="mt-0.5 h-5 w-5 shrink-0" aria-hidden="true" />}
            {pwMessage.text}
          </p>
        )}
        <form onSubmit={handleSubmit(onPasswordSubmit)} className="mt-4 space-y-4" noValidate>
          <div>
            <label htmlFor="currentPassword" className="block text-sm font-medium text-ink-900">
              Current password
            </label>
            <input
              id="currentPassword"
              type="password"
              autoComplete="current-password"
              className={inputClass}
              {...register("currentPassword")}
            />
            {errors.currentPassword && (
              <p className="mt-1 text-xs text-red-700">{errors.currentPassword.message}</p>
            )}
          </div>
          <div>
            <label htmlFor="newPassword" className="block text-sm font-medium text-ink-900">
              New password
            </label>
            <input
              id="newPassword"
              type="password"
              autoComplete="new-password"
              placeholder="At least 8 characters"
              className={inputClass}
              {...register("newPassword")}
            />
            {errors.newPassword && (
              <p className="mt-1 text-xs text-red-700">{errors.newPassword.message}</p>
            )}
          </div>
          <div>
            <label htmlFor="confirmPassword" className="block text-sm font-medium text-ink-900">
              Confirm new password
            </label>
            <input
              id="confirmPassword"
              type="password"
              autoComplete="new-password"
              className={inputClass}
              {...register("confirmPassword")}
            />
            {errors.confirmPassword && (
              <p className="mt-1 text-xs text-red-700">{errors.confirmPassword.message}</p>
            )}
          </div>
          <button
            type="submit"
            disabled={isSubmitting}
            className="rounded-lg bg-brand-600 px-5 py-3 text-sm font-medium text-white hover:bg-brand-700 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {isSubmitting ? "Changing…" : "Change password"}
          </button>
        </form>
      </section>

      {/* Subscription + privacy */}
      <section
        className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm"
        aria-labelledby="subscription-heading"
      >
        <h2 id="subscription-heading" className="text-xl font-bold text-ink-900">
          Subscription &amp; privacy
        </h2>
        <p className="mt-3 text-sm text-ink-700">
          You are on the <span className="font-medium text-ink-900">{account.plan}</span> plan.
          Subscription upgrades and billing are not available yet — this page
          will show them when they launch.
        </p>
        <p className="mt-2 text-sm text-ink-500">
          File retention: guest files are deleted after 24 hours; logged-in
          users&apos; outputs are kept for 7 days. Download links expire after
          60 minutes.
        </p>
        <p className="mt-2 text-sm">
          <button
            type="button"
            onClick={() => void logout()}
            className="font-medium text-brand-600 hover:underline"
          >
            Sign out
          </button>
        </p>
      </section>

      {/* Delete account */}
      <section
        className="rounded-xl border border-red-200 bg-white p-5 shadow-sm"
        aria-labelledby="delete-heading"
      >
        <h2 id="delete-heading" className="text-xl font-bold text-red-700">
          Delete account
        </h2>
        <p className="mt-3 text-sm text-ink-700">
          Deleting your account is permanent. Your profile is removed and your
          files are deleted under the normal retention rules. This cannot be
          undone.
        </p>
        {deleteError && (
          <p className="mt-3 rounded-lg bg-red-50 px-4 py-3 text-sm text-red-800" role="alert">
            {deleteError}
          </p>
        )}
        {deleteArmed && (
          <div className="mt-4 max-w-sm">
            <label htmlFor="deletePassword" className="block text-sm font-medium text-ink-900">
              Current password
            </label>
            <input
              id="deletePassword"
              type="password"
              autoComplete="current-password"
              placeholder="Required to delete your account"
              value={deletePassword}
              disabled={deleting}
              onChange={(e) => setDeletePassword(e.target.value)}
              className={inputClass}
            />
          </div>
        )}
        <div className="mt-4 flex flex-wrap items-center gap-3">
          <button
            type="button"
            disabled={deleting}
            onClick={() => void onDeleteConfirm()}
            className={`rounded-lg px-5 py-3 text-sm font-medium text-white disabled:cursor-not-allowed disabled:opacity-50 ${
              deleteArmed ? "bg-red-700 hover:bg-red-800" : "bg-red-600 hover:bg-red-700"
            }`}
          >
            {deleting
              ? "Deleting…"
              : deleteArmed
                ? "Confirm deletion"
                : "Delete my account"}
          </button>
          {deleteArmed && !deleting && (
            <button
              type="button"
              onClick={() => {
                setDeleteArmed(false);
                setDeletePassword("");
                setDeleteError(null);
              }}
              className="rounded-lg bg-white px-5 py-3 text-sm font-medium text-ink-900 ring-1 ring-slate-300 hover:bg-slate-100"
            >
              Cancel
            </button>
          )}
        </div>
      </section>
    </div>
  );
}
