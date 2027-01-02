"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";
import { api, errorMessage, signIn, signUp } from "@/lib/session";

const GOOGLE_ERRORS: Record<string, string> = {
  google_failed: "Google sign-in didn't complete. Try again.",
  account_exists: "That email already has a password. Sign in with it instead.",
};

const COPY = {
  login: {
    title: "Sign in",
    submit: "Sign in",
    busy: "Signing in…",
    prompt: "New to Threadline?",
    link: { href: "/register", label: "Create an account" },
  },
  register: {
    title: "Create your account",
    submit: "Create account",
    busy: "Creating account…",
    prompt: "Already have an account?",
    link: { href: "/login", label: "Sign in" },
  },
} as const;

export function AuthForm({
  mode,
  notice,
  email,
  onSwitch,
}: {
  mode: keyof typeof COPY;
  /** Why the visitor is being asked to sign in. */
  notice?: string;
  email?: string;
  /** Switches between signing in and registering without leaving the page. */
  onSwitch?: () => void;
}) {
  const copy = COPY[mode];
  const redirectError = GOOGLE_ERRORS[useSearchParams().get("error") ?? ""] ?? null;
  const [error, setError] = useState<string | null>(redirectError);
  const [busy, setBusy] = useState(false);
  const [google, setGoogle] = useState(false);

  useEffect(() => {
    api<{ google: boolean }>("/auth/providers").then(
      (providers) => setGoogle(providers.google),
      () => {}, // Password sign-in still works without the Google button.
    );
  }, []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const value = (key: string) => String(form.get(key) ?? "");
    setError(null);
    setBusy(true);
    try {
      const credentials = { email: value("email"), password: value("password") };
      if (mode === "login") await signIn(credentials);
      else await signUp({ ...credentials, name: value("name") });
    } catch (cause) {
      setError(errorMessage(cause));
      setBusy(false);
    }
  }

  return (
    <main className="mx-auto flex min-h-dvh w-full max-w-sm flex-col justify-center gap-6 p-6">
      <header className="thread">
        <p className="text-muted">Threadline</p>
        <h1 className="text-2xl font-semibold tracking-tight">{copy.title}</h1>
      </header>

      {notice && <p>{notice}</p>}

      {error && (
        <p role="alert" className="text-danger">
          {error}
        </p>
      )}

      <form key={mode} onSubmit={submit} className="grid gap-4">
        {mode === "register" && (
          <label className="grid gap-1">
            Name
            <input className="input" name="name" autoComplete="name" required maxLength={100} />
          </label>
        )}
        <label className="grid gap-1">
          Email
          <input
            className="input"
            name="email"
            type="email"
            autoComplete="email"
            defaultValue={email}
            required
          />
        </label>
        <label className="grid gap-1">
          Password
          <input
            className="input"
            name="password"
            type="password"
            autoComplete={mode === "login" ? "current-password" : "new-password"}
            aria-describedby={mode === "register" ? "password-hint" : undefined}
            minLength={mode === "register" ? 12 : undefined}
            maxLength={128}
            required
          />
        </label>
        {mode === "register" && (
          <p id="password-hint" className="-mt-2 text-sm text-muted">
            At least 12 characters.
          </p>
        )}
        <button className="button" disabled={busy}>
          {busy ? copy.busy : copy.submit}
        </button>
      </form>

      {mode === "login" && (
        <Link className="link" href="/forgot-password">
          Forgot your password?
        </Link>
      )}

      {google && !onSwitch && (
        <a className="button-secondary" href="/api/v1/auth/google/start">
          Continue with Google
        </a>
      )}

      <p className="text-muted">
        {copy.prompt}{" "}
        {onSwitch ? (
          <button className="link" onClick={onSwitch}>
            {copy.link.label}
          </button>
        ) : (
          <Link className="link" href={copy.link.href}>
            {copy.link.label}
          </Link>
        )}
      </p>
    </main>
  );
}
