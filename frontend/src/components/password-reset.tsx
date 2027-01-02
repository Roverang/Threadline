"use client";

import Link from "next/link";
import { useState, type FormEvent } from "react";
import { Notice } from "@/components/notice";
import { useHashToken } from "@/lib/hash-token";
import { api, endSession, errorMessage } from "@/lib/session";

function useSubmit(action: (form: FormData) => Promise<void>) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setError(null);
    setBusy(true);
    try {
      await action(form);
      setDone(true);
    } catch (cause) {
      setError(errorMessage(cause));
    }
    setBusy(false);
  }

  return { error, busy, done, submit };
}

function Problem({ error }: { error: string | null }) {
  return (
    error && (
      <p role="alert" className="text-danger">
        {error}
      </p>
    )
  );
}

const signInLink = (
  <Link className="link" href="/login">
    Sign in
  </Link>
);

export function ForgotPassword() {
  const { error, busy, done, submit } = useSubmit(async (form) => {
    await api("/auth/forgot-password", {
      method: "POST",
      body: JSON.stringify({ email: form.get("email") }),
    });
  });

  return (
    <Notice title="Reset your password">
      <Problem error={error} />
      {done ? (
        <p role="status">If there is an account for that address, a link is on its way.</p>
      ) : (
        <form onSubmit={submit} className="grid gap-4">
          <label className="grid gap-1">
            Email
            <input className="input" name="email" type="email" autoComplete="email" required />
          </label>
          <button className="button" disabled={busy}>
            {busy ? "Sending…" : "Send the link"}
          </button>
        </form>
      )}
      {signInLink}
    </Notice>
  );
}

export function ResetPassword() {
  const token = useHashToken();
  const { error, busy, done, submit } = useSubmit(async (form) => {
    await api("/auth/reset-password", {
      method: "POST",
      body: JSON.stringify({ token, password: form.get("password") }),
    });
    endSession(); // the server has signed out every session
  });

  return (
    <Notice title="Choose a new password">
      <Problem error={error} />
      {done ? (
        <p role="status">Your password is changed, and you are signed out everywhere.</p>
      ) : token === null ? (
        <p>This link is incomplete. Open it again from the email.</p>
      ) : (
        <form onSubmit={submit} className="grid gap-4">
          <label className="grid gap-1">
            New password
            <input
              className="input"
              name="password"
              type="password"
              autoComplete="new-password"
              minLength={12}
              maxLength={128}
              required
            />
          </label>
          <p className="-mt-2 text-sm text-muted">At least 12 characters.</p>
          <button className="button" disabled={busy || !token}>
            {busy ? "Saving…" : "Change password"}
          </button>
        </form>
      )}
      {signInLink}
    </Notice>
  );
}
