/**
 * Auth token helpers + authenticated fetch — Stage 3 (frontend).
 *
 * Access-token storage: localStorage key "ff_access_token".
 *
 * KNOWN TRADE-OFF (documented, not hidden): localStorage is readable by
 * any JavaScript running on this origin, so a successful XSS attack could
 * steal the access token. The refresh token is NOT stored here — it lives
 * in an HttpOnly cookie (ff_refresh, path /api/auth) set by the backend,
 * so it is not reachable from JavaScript. The access token is short-lived
 * and is refreshed via that HttpOnly cookie. A future hardening step would
 * be to move the access token into an HttpOnly cookie too (via a Next.js
 * route handler / BFF), at the cost of extra server plumbing.
 */

export const API_URL =
  process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

const TOKEN_KEY = "ff_access_token";

export function getAccessToken(): string | null {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function setAccessToken(token: string): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(TOKEN_KEY, token);
  } catch {
    /* storage unavailable (private mode etc.) — caller still has the token in memory */
  }
}

export function clearAccessToken(): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.removeItem(TOKEN_KEY);
  } catch {
    /* ignore */
  }
}

function authHeaders(token: string | null): Record<string, string> {
  return token ? { Authorization: `Bearer ${token}` } : {};
}

/**
 * Fetch with Bearer auth + HttpOnly refresh-cookie credentials.
 *
 * On a 401, tries POST /api/auth/refresh once (cookie-based) and, if that
 * returns a fresh access token, retries the original request once with it.
 * If the refresh fails, the stored token is cleared and the original 401
 * response is returned so the caller can redirect to /auth/login.
 */
export async function authFetch(
  path: string,
  init: RequestInit = {},
): Promise<Response> {
  const url = path.startsWith("http") ? path : `${API_URL}${path}`;
  const token = getAccessToken();
  const headers = new Headers(init.headers);
  if (token) headers.set("Authorization", `Bearer ${token}`);

  let res = await fetch(url, { ...init, headers, credentials: "include" });
  if (res.status !== 401) return res;

  // One refresh attempt, then one retry.
  try {
    const refreshRes = await fetch(`${API_URL}/api/auth/refresh`, {
      method: "POST",
      credentials: "include",
    });
    if (!refreshRes.ok) {
      clearAccessToken();
      return res;
    }
    const data: unknown = await refreshRes.json().catch(() => null);
    const nextToken =
      data && typeof data === "object" && "access_token" in data
        ? String((data as { access_token: unknown }).access_token)
        : null;
    if (!nextToken) {
      clearAccessToken();
      return res;
    }
    setAccessToken(nextToken);
    const retryHeaders = new Headers(init.headers);
    retryHeaders.set("Authorization", `Bearer ${nextToken}`);
    res = await fetch(url, { ...init, headers: retryHeaders, credentials: "include" });
    if (res.status === 401) clearAccessToken();
    return res;
  } catch {
    clearAccessToken();
    return res;
  }
}

/** Extract a human-readable error message from a FastAPI error body. */
export async function apiErrorMessage(
  res: Response,
  fallback: string,
): Promise<string> {
  try {
    const body: unknown = await res.json();
    if (body && typeof body === "object" && "detail" in body) {
      const detail = (body as { detail: unknown }).detail;
      if (typeof detail === "string" && detail.trim()) return detail;
      if (Array.isArray(detail)) {
        const first = detail.find(
          (d): d is { msg: string } =>
            !!d && typeof d === "object" && "msg" in d,
        );
        if (first) return first.msg;
      }
    }
  } catch {
    /* not JSON — fall through */
  }
  return fallback;
}
