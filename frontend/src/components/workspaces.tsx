"use client";

import { useEffect, useState, type FormEvent } from "react";
import { api, signOut, type User } from "@/lib/session";

type Workspace = { id: string; name: string; role: "owner" | "admin" | "member" };

const message = (cause: unknown) =>
  cause instanceof Error ? cause.message : "Something went wrong.";

export function Workspaces({ user }: { user: User }) {
  const [workspaces, setWorkspaces] = useState<Workspace[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api<Workspace[]>("/workspaces").then(setWorkspaces, (cause) => setError(message(cause)));
  }, []);

  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const name = new FormData(form).get("name");
    setError(null);
    setBusy(true);
    try {
      const created = await api<Workspace>("/workspaces", {
        method: "POST",
        body: JSON.stringify({ name }),
      });
      setWorkspaces((current) => [...(current ?? []), created]);
      form.reset();
    } catch (cause) {
      setError(message(cause));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mx-auto grid w-full max-w-2xl gap-10 p-6 sm:py-12">
      <header className="flex flex-wrap items-center justify-between gap-4">
        <p className="font-semibold tracking-tight">Threadline</p>
        <div className="flex min-w-0 items-center gap-4">
          <span className="truncate text-muted">{user.email}</span>
          <button
            className="link"
            onClick={() => signOut().catch((cause) => setError(message(cause)))}
          >
            Sign out
          </button>
        </div>
      </header>

      <main className="grid gap-6">
        <h1 className="text-2xl font-semibold tracking-tight">Workspaces</h1>
        {error && (
          <p role="alert" className="text-danger">
            {error}
          </p>
        )}
        {!workspaces && !error && (
          <p role="status" className="text-muted">
            Loading workspaces…
          </p>
        )}
        {workspaces && (
          <ul className="thread grid gap-4">
            {workspaces.map((workspace) => (
              <li key={workspace.id} className="flex items-baseline justify-between gap-4">
                <span className="min-w-0 break-words font-medium">{workspace.name}</span>
                <span className="text-sm text-muted">{workspace.role}</span>
              </li>
            ))}
          </ul>
        )}
        <form onSubmit={create} className="flex flex-wrap items-end gap-3">
          <label className="grid min-w-48 flex-1 gap-1">
            New workspace name
            <input className="input" name="name" required maxLength={100} />
          </label>
          <button className="button" disabled={busy}>
            {busy ? "Creating…" : "Create workspace"}
          </button>
        </form>
      </main>
    </div>
  );
}
