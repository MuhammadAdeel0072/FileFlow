/**
 * Typed API client — Stage 3 (frontend).
 *
 * Implements EXACTLY the backend contract from the Stage 3 brief. No other
 * endpoints are called. Base URL comes from NEXT_PUBLIC_API_URL
 * (default http://localhost:8000).
 */
import {
  API_URL,
  apiErrorMessage,
  authFetch,
  clearAccessToken,
  getAccessToken,
  setAccessToken,
} from "./auth";

export { API_URL };

export interface User {
  id: string;
  email: string;
  email_verified: boolean;
  plan: string;
  created_at: string;
}

export interface Plan {
  slug: string;
  name: string;
  monthly_conversion_limit: number | null;
  max_file_size_mb: number;
  history_days: number;
}

export interface Usage {
  period_start: string;
  period_end: string;
  conversions_used: number;
  conversions_remaining: number | null;
}

export interface JobSummary {
  job_id: string;
  conversion: string;
  status: string;
  input_format: string;
  output_format: string;
  original_filename: string | null;
  output_filename: string | null;
  output_size_bytes: number | null;
  error_message: string | null;
  download_url: string | null;
  created_at: string;
  completed_at: string | null;
}

export interface DashboardOverview {
  plan: Plan;
  usage: Usage;
  recent_jobs: JobSummary[];
}

export interface HistoryResponse {
  jobs: JobSummary[];
  page: number;
  per_page: number;
  total: number;
}

export interface AccountMe extends User {
  usage: Usage;
}

export interface LoginResponse {
  access_token: string;
  token_type: string;
  user: { id: string; email: string; email_verified: boolean };
}

export interface RegisterResponse {
  id: string;
  email: string;
  email_verified: boolean;
  message: string;
}

async function postJson<T>(
  path: string,
  body: unknown,
  fallback: string,
  authed = false,
  method = "POST",
): Promise<T> {
  const fetchFn = authed ? authFetch : undefined;
  const res = fetchFn
    ? await fetchFn(path, {
        method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      })
    : await fetch(`${API_URL}${path}`, {
        method,
        headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify(body),
      });
  if (!res.ok) throw new Error(await apiErrorMessage(res, fallback));
  return (await res.json()) as T;
}

export async function register(
  email: string,
  password: string,
): Promise<RegisterResponse> {
  return postJson<RegisterResponse>(
    "/api/auth/register",
    { email, password },
    "Registration failed. Please try again.",
  );
}

export async function login(
  email: string,
  password: string,
): Promise<LoginResponse> {
  const data = await postJson<LoginResponse>(
    "/api/auth/login",
    { email, password },
    "Login failed. Check your email and password and try again.",
  );
  if (data.access_token) setAccessToken(data.access_token);
  return data;
}

export async function logout(): Promise<void> {
  try {
    await fetch(`${API_URL}/api/auth/logout`, {
      method: "POST",
      credentials: "include",
    });
  } catch {
    /* logout is best-effort — the token is cleared locally regardless */
  } finally {
    clearAccessToken();
  }
}

export async function verifyEmail(token: string): Promise<void> {
  await postJson("/api/auth/verify-email", { token }, "Email verification failed.");
}

/**
 * Ask the backend to re-send the verification email. The endpoint always
 * returns a generic 200, so the caller shows the same message regardless
 * and a failure here is treated the same way (like forgotPassword).
 */
export async function resendVerification(email: string): Promise<void> {
  try {
    await postJson<{ message: string }>(
      "/api/auth/resend-verification",
      { email },
      "Could not resend the verification email. Please try again.",
    );
  } catch {
    /* Intentionally swallowed: the UI message is identical either way. */
  }
}

export async function forgotPassword(email: string): Promise<void> {
  // Always 200 from the backend; the caller shows the same generic
  // message regardless, so a failure here is treated the same way.
  try {
    await postJson<{ message: string }>(
      "/api/auth/forgot-password",
      { email },
      "Could not send the reset email. Please try again.",
    );
  } catch {
    /* Intentionally swallowed: the UI message is identical either way. */
  }
}

export async function resetPassword(
  token: string,
  newPassword: string,
): Promise<void> {
  await postJson(
    "/api/auth/reset-password",
    { token, new_password: newPassword },
    "Password reset failed. The link may have expired.",
  );
}

export async function getMe(): Promise<User> {
  const res = await authFetch("/api/auth/me");
  if (!res.ok) throw new Error(await apiErrorMessage(res, "Could not load your account."));
  return (await res.json()) as User;
}

export async function getDashboardOverview(): Promise<DashboardOverview> {
  const res = await authFetch("/api/dashboard/overview");
  if (!res.ok) throw new Error(await apiErrorMessage(res, "Could not load the dashboard."));
  return (await res.json()) as DashboardOverview;
}

export async function getHistory(
  page = 1,
  perPage = 20,
): Promise<HistoryResponse> {
  const res = await authFetch(
    `/api/dashboard/history?page=${page}&per_page=${perPage}`,
  );
  if (!res.ok) throw new Error(await apiErrorMessage(res, "Could not load your history."));
  return (await res.json()) as HistoryResponse;
}

export async function changePassword(
  currentPassword: string,
  newPassword: string,
): Promise<void> {
  // Backend only accepts PATCH for this endpoint (dashboard.py).
  await postJson(
    "/api/account/password",
    { current_password: currentPassword, new_password: newPassword },
    "Could not change your password.",
    true,
    "PATCH",
  );
}

export async function getAccountMe(): Promise<AccountMe> {
  const res = await authFetch("/api/account/me");
  if (!res.ok) throw new Error(await apiErrorMessage(res, "Could not load your account."));
  return (await res.json()) as AccountMe;
}

export async function deleteAccount(currentPassword: string): Promise<void> {
  const res = await authFetch("/api/account", {
    method: "DELETE",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ current_password: currentPassword }),
  });
  if (!res.ok) throw new Error(await apiErrorMessage(res, "Could not delete your account."));
  clearAccessToken();
}

export { getAccessToken };

/**
 * Download a converted file via an authenticated fetch — never a plain
 * `<a>` link. User-owned downloads require an authenticated session
 * (Bearer token, refreshed once on 401 by `authFetch`); guest downloads
 * rely on the `ff_guest` cookie sent with `credentials: "include"`.
 * The response blob is saved with the friendly filename via a
 * programmatic click. A 404 means the link is invalid/expired or the
 * requester is not the owner — the caller shows an honest message,
 * never a fake success.
 */
export async function downloadFile(
  downloadUrl: string,
  filename: string,
): Promise<void> {
  const res = await authFetch(downloadUrl);
  if (!res.ok) {
    throw new Error(
      "This download is unavailable. Sign in again and try once more.",
    );
  }
  const blob = await res.blob();
  const objectUrl = URL.createObjectURL(blob);
  try {
    const a = document.createElement("a");
    a.href = objectUrl;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
  } finally {
    // Let the browser start the download before revoking the URL.
    setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
  }
}
