"use client";

import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";
import { PageShell } from "@/components/page-shell";
import { api, errorMessage, useDemo, type User } from "@/lib/session";

type Workspace = { id: string; name: string; role: "owner" | "admin" | "member" };

export function Workspaces({ user }: { user: User }) {
  const [workspaces, setWorkspaces] = useState<Workspace[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const demo = useDemo();

  useEffect(() => {
    api<Workspace[]>("/workspaces").then(setWorkspaces, (cause) => setError(errorMessage(cause)));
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
      setError(errorMessage(cause));
    } finally {
      setBusy(false);
    }
  }

  return (
    <PageShell user={user}>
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
                <Link className="link min-w-0 break-words font-medium" href={`/workspaces/${workspace.id}`}>
                  {workspace.name}
                </Link>
                <span className="text-sm text-muted">{workspace.role}</span>
              </li>
            ))}
          </ul>
        )}
        {!demo && (
        <form onSubmit={create} className="flex flex-wrap items-end gap-3">
          <label className="grid min-w-48 flex-1 gap-1">
            New workspace name
            <input className="input" name="name" required maxLength={100} />
          </label>
          <button className="button" disabled={busy}>
            {busy ? "Creating…" : "Create workspace"}
          </button>
        </form>
        )}
    </PageShell>
  );
}
