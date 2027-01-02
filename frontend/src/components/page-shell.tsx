"use client";

import Link from "next/link";
import { useState, type ReactNode } from "react";
import {
  errorMessage,
  signOut,
  signOutEverywhere,
  useDemo,
  type User,
} from "@/lib/session";

export function PageShell({ user, children }: { user: User; children: ReactNode }) {
  const [error, setError] = useState<string | null>(null);
  const demo = useDemo();

  return (
    <div className="mx-auto grid w-full max-w-2xl gap-10 p-6 sm:py-12">
      <header className="flex flex-wrap items-center justify-between gap-4">
        <Link href="/" className="font-semibold tracking-tight">
          Threadline
        </Link>
        {demo ? (
          <p className="w-full rounded-md border border-line bg-surface p-3 text-sm">
            <strong>Public demo.</strong> The documents describe a fictional company, and nothing can
            be uploaded or changed. Questions are sent to Google’s Gemini API, so don’t enter anything
            private.
          </p>
        ) : (
          <div className="flex min-w-0 flex-wrap items-center gap-4">
            <span className="truncate text-muted">{user.email}</span>
            <button
              className="link"
              onClick={() => signOut().catch((cause) => setError(errorMessage(cause)))}
            >
              Sign out
            </button>
            <button
              className="link"
              onClick={() => {
                if (window.confirm("Sign out on every device, including this one?")) {
                  signOutEverywhere().catch((cause) => setError(errorMessage(cause)));
                }
              }}
            >
              Sign out everywhere
            </button>
          </div>
        )}
        {error && (
          <p role="alert" className="w-full text-danger">
            {error}
          </p>
        )}
      </header>
      <main className="grid min-w-0 gap-6">{children}</main>
    </div>
  );
}
