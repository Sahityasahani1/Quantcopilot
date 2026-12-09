"use client";

import React, { useEffect, useState } from "react";
import {
  authenticate,
  clearSession,
  ensureAccessToken,
  getSession,
  installAuthFetch,
  type Session,
} from "../lib/auth";

const AUTH_ENABLED = process.env.NEXT_PUBLIC_AUTH_REQUIRED === "true";

export function AuthGate({ children }: { children: React.ReactNode }) {
  const [ready, setReady] = useState(false);
  const [session, setSessionState] = useState<Session | null>(null);
  const [mode, setMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState("TRADER");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    installAuthFetch();
    if (!AUTH_ENABLED) {
      setReady(true);
      return;
    }
    let cancelled = false;
    (async () => {
      const existing = getSession();
      if (existing) {
        const token = await ensureAccessToken();
        if (!cancelled) setSessionState(token ? getSession() : null);
      }
      if (!cancelled) setReady(true);
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  if (!AUTH_ENABLED) return <>{children}</>;

  if (!ready) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-[#080A09] text-[#A7ADA8] text-sm font-mono">
        Verifying secure session…
      </div>
    );
  }

  if (session) {
    return (
      <>
        {children}
        <div className="fixed bottom-4 right-4 z-[100] flex items-center gap-3 rounded-full border border-[#2A3A33] bg-[#101713]/95 px-4 py-2 text-xs shadow-lg backdrop-blur">
          <span className="text-[#A7ADA8]">
            {session.user.email}
            <span className="ml-2 rounded bg-[#0E6B50]/20 px-1.5 py-0.5 font-mono text-[10px] text-[#4ADE80]">
              {session.user.role}
            </span>
          </span>
          <button
            type="button"
            onClick={() => {
              clearSession();
              setSessionState(null);
            }}
            className="rounded-full border border-[#2A3A33] px-3 py-1 font-semibold text-[#F2F0E8] transition hover:border-[#0E6B50] hover:text-[#4ADE80]"
          >
            Sign out
          </button>
        </div>
      </>
    );
  }

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const next = await authenticate(mode, email.trim(), password, role);
      setSessionState(next);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Authentication failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="min-h-screen flex items-center justify-center bg-[#080A09] px-4">
      <form
        onSubmit={handleSubmit}
        className="w-full max-w-md rounded-2xl border border-[#2A3A33] bg-[#0D120F] p-8 shadow-2xl"
      >
        <h1 className="text-xl font-semibold text-[#F2F0E8]">QuantCopilot AI</h1>
        <p className="mt-1 text-sm text-[#A7ADA8]">
          {mode === "login"
            ? "Sign in to the multi-tenant trading workstation."
            : "Create a paper-trading account and start in seconds."}
        </p>

        <div className="mt-6 space-y-4">
          <label className="block">
            <span className="text-xs uppercase tracking-wide text-[#A7ADA8]">Email</span>
            <input
              type="email"
              required
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              className="mt-1 w-full rounded-lg border border-[#2A3A33] bg-[#080A09] px-3 py-2 text-sm text-[#F2F0E8] outline-none focus:border-[#0E6B50]"
              placeholder="trader@example.com"
            />
          </label>

          <label className="block">
            <span className="text-xs uppercase tracking-wide text-[#A7ADA8]">Password</span>
            <input
              type="password"
              required
              minLength={8}
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              className="mt-1 w-full rounded-lg border border-[#2A3A33] bg-[#080A09] px-3 py-2 text-sm text-[#F2F0E8] outline-none focus:border-[#0E6B50]"
              placeholder="At least 8 characters"
            />
          </label>

          {mode === "register" && (
            <label className="block">
              <span className="text-xs uppercase tracking-wide text-[#A7ADA8]">Role</span>
              <select
                value={role}
                onChange={(event) => setRole(event.target.value)}
                className="mt-1 w-full rounded-lg border border-[#2A3A33] bg-[#080A09] px-3 py-2 text-sm text-[#F2F0E8] outline-none focus:border-[#0E6B50]"
              >
                <option value="VIEWER">Viewer</option>
                <option value="ANALYST">Analyst</option>
                <option value="TRADER">Trader</option>
                <option value="RISK_ADMIN">Risk admin</option>
              </select>
            </label>
          )}
        </div>

        {error && (
          <p className="mt-4 rounded-lg border border-red-900/60 bg-red-950/40 px-3 py-2 text-xs text-red-300">
            {error}
          </p>
        )}

        <button
          type="submit"
          disabled={busy}
          className="mt-6 w-full rounded-lg bg-[#0E6B50] px-4 py-2.5 text-sm font-semibold text-white transition hover:bg-[#138a66] disabled:opacity-60"
        >
          {busy ? "Please wait…" : mode === "login" ? "Sign in" : "Create account"}
        </button>

        <button
          type="button"
          onClick={() => {
            setMode(mode === "login" ? "register" : "login");
            setError(null);
          }}
          className="mt-3 w-full text-xs text-[#A7ADA8] underline-offset-4 hover:text-[#4ADE80] hover:underline"
        >
          {mode === "login" ? "Need an account? Register" : "Already registered? Sign in"}
        </button>
      </form>
    </div>
  );
}
