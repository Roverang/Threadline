"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { AuthForm } from "@/components/auth-form";
import { Notice } from "@/components/notice";
import { useHashToken } from "@/lib/hash-token";
import {
  api,
  errorMessage,
  refreshUser,
  restoreSession,
  signOut,
  useSession,
  type User,
} from "@/lib/session";

/** Shown instead of workspaces until the account's address is confirmed. */
export function UnverifiedNotice({ user }: { user: User }) {
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function run(action: () => Promise<unknown>, done?: string) {
    setError(null);
    setMessage(null);
    try {
      await action();
      if (done) setMessage(done);
    } catch (cause) {
      setError(errorMessage(cause));
    }
  }

  return (
    <Notice title="Confirm your email address">
      <p>
        Open the link sent to <strong className="break-all">{user.email}</strong>, then come back.
      </p>
      {message && <p role="status">{message}</p>}
      {error && (
        <p role="alert" className="text-danger">
          {error}
        </p>
      )}
      <button className="button" onClick={() => void run(refreshUser)}>
        I have confirmed it
      </button>
      <button
        className="button-secondary"
        onClick={() =>
          void run(
            () => api("/auth/verify-email/resend", { method: "POST" }),
            "A new link is on its way.",
          )
        }
      >
        Send a new link
      </button>
      <button className="link justify-self-start" onClick={() => void run(signOut)}>
        Sign out
      </button>
    </Notice>
  );
}

export function VerifyEmail() {
  const session = useSession();
  const token = useHashToken();
  const router = useRouter();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => void restoreSession(), []);

  if (session.status === "signed-out") {
    return <AuthForm mode="login" notice="Sign in to confirm your email address." />;
  }
  if (session.status !== "signed-in" || token === undefined) {
    return (
      <Notice title="Confirm your email address">
        <p role="status" className="text-muted">
          Opening Threadline…
        </p>
      </Notice>
    );
  }

  async function confirm() {
    setError(null);
    setBusy(true);
    try {
      await api("/auth/verify-email", { method: "POST", body: JSON.stringify({ token }) });
      await refreshUser();
      router.replace("/");
    } catch (cause) {
      setError(errorMessage(cause));
      setBusy(false);
    }
  }

  return (
    <Notice title="Confirm your email address">
      {error && (
        <p role="alert" className="text-danger">
          {error}
        </p>
      )}
      {session.user.email_verified ? (
        <>
          <p>Your address is confirmed.</p>
          <Link className="link" href="/">
            Go to your workspaces
          </Link>
        </>
      ) : token ? (
        <>
          <p>
            Signed in as <strong className="break-all">{session.user.email}</strong>.
          </p>
          <button className="button" disabled={busy} onClick={() => void confirm()}>
            Confirm this address
          </button>
          <button
            className="link"
            onClick={() => signOut().catch((cause) => setError(errorMessage(cause)))}
          >
            Use another account
          </button>
        </>
      ) : (
        <p>This link is incomplete. Open it again from the email.</p>
      )}
    </Notice>
  );
}
