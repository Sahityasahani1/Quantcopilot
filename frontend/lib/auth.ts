/**
 * Phase 3 client auth plumbing.
 *
 * Stores the JWT session in localStorage, refreshes rotating refresh tokens,
 * and transparently attaches `Authorization: Bearer ...` to API requests.
 */

import { getApiBaseUrl } from "./api";

export const AUTH_STORAGE_KEY = "qc.session.v1";

export interface AuthUser {
  id: string;
  email: string;
  role: string;
}

export interface AuthAccount {
  id: string;
  name?: string;
  kind?: string;
  cash?: number;
}

export interface Session {
  access_token: string;
  refresh_token: string;
  token_type?: string;
  expires_in?: number;
  expires_at: number;
  user: AuthUser;
  account: AuthAccount;
}

type SessionPayload = Omit<Session, "expires_at">;

let installed = false;
let nativeFetch: typeof fetch | null = null;
let inFlightRefresh: Promise<Session | null> | null = null;

function readSession(): Session | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(AUTH_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Session;
    if (!parsed?.access_token || !parsed?.refresh_token) return null;
    return parsed;
  } catch {
    return null;
  }
}

export function getSession(): Session | null {
  return readSession();
}

export function setSession(payload: SessionPayload): Session {
  const expiresAt =
    typeof payload.expires_in === "number"
      ? Date.now() + payload.expires_in * 1000
      : Date.now() + 15 * 60 * 1000;
  const session: Session = { ...payload, expires_at: expiresAt };
  if (typeof window !== "undefined") {
    window.localStorage.setItem(AUTH_STORAGE_KEY, JSON.stringify(session));
  }
  return session;
}

export function clearSession(): void {
  if (typeof window !== "undefined") {
    window.localStorage.removeItem(AUTH_STORAGE_KEY);
  }
}

export function authHeaders(extra?: HeadersInit): Headers {
  const headers = new Headers(extra);
  const token = readSession()?.access_token;
  if (token) headers.set("Authorization", `Bearer ${token}`);
  return headers;
}

async function refreshSession(): Promise<Session | null> {
  const current = readSession();
  if (!current?.refresh_token) return null;
  const doFetch = nativeFetch ?? fetch;
  try {
    const response = await doFetch(`${getApiBaseUrl()}/api/v1/auth/refresh`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: current.refresh_token }),
    });
    if (!response.ok) {
      clearSession();
      return null;
    }
    return setSession((await response.json()) as SessionPayload);
  } catch {
    return null;
  }
}

/** Returns a valid access token, refreshing it when it is near expiry. */
export async function ensureAccessToken(): Promise<string | null> {
  const current = readSession();
  if (!current) return null;
  if (current.expires_at - Date.now() > 60_000) return current.access_token;
  if (!inFlightRefresh) {
    inFlightRefresh = refreshSession().finally(() => {
      inFlightRefresh = null;
    });
  }
  const next = await inFlightRefresh;
  return next?.access_token ?? null;
}

/** Wrap window.fetch once so every API call carries the bearer token. */
export function installAuthFetch(): void {
  if (installed || typeof window === "undefined") return;
  installed = true;
  nativeFetch = window.fetch.bind(window);

  window.fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url =
      typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    if (!url.startsWith(getApiBaseUrl())) {
      return nativeFetch!(input, init);
    }
    const headers = new Headers(
      init?.headers ?? (input instanceof Request ? input.headers : undefined),
    );
    const token = await ensureAccessToken();
    if (token && !headers.has("Authorization")) {
      headers.set("Authorization", `Bearer ${token}`);
    }
    return nativeFetch!(input, { ...init, headers });
  };
}

export async function authenticate(
  mode: "login" | "register",
  email: string,
  password: string,
  role = "TRADER",
): Promise<Session> {
  const body = mode === "register" ? { email, password, role } : { email, password };
  const doFetch = nativeFetch ?? fetch;
  const response = await doFetch(`${getApiBaseUrl()}/api/v1/auth/${mode}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = (await response.json().catch(() => ({}))) as Record<string, unknown>;
  if (!response.ok) {
    const detail = data.detail;
    throw new Error(typeof detail === "string" ? detail : "Authentication failed.");
  }
  return setSession(data as unknown as SessionPayload);
}
