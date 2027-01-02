"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { Ask } from "@/components/ask";
import { Connectors } from "@/components/connectors";
import { Documents } from "@/components/documents";
import { Members } from "@/components/members";
import { PageShell } from "@/components/page-shell";
import { Search } from "@/components/search";
import { SignedIn } from "@/components/session-gate";
import { api, errorMessage, useDemo, type User } from "@/lib/session";

export function WorkspaceDocuments() {
  const { workspaceId } = useParams<{ workspaceId: string }>();
  return (
    <SignedIn>
      {(user) => (
        <PageShell user={user}>
          <Workspace key={workspaceId} id={workspaceId} user={user} />
        </PageShell>
      )}
    </SignedIn>
  );
}

const MODES = [
  { id: "ask", label: "Ask a question" },
  { id: "search", label: "Find passages" },
] as const;

function Workspace({ id, user }: { id: string; user: User }) {
  const demo = useDemo();
  const [name, setName] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [mode, setMode] = useState<(typeof MODES)[number]["id"]>("ask");
  const [imports, setImports] = useState(0);
  const path = `/workspaces/${encodeURIComponent(id)}`;

  useEffect(() => {
    api<{ name: string }>(path).then(
      (workspace) => setName(workspace.name),
      (cause) => setError(errorMessage(cause)),
    );
  }, [path]);

  return (
    <>
      <div className="grid gap-1">
        <Link className="link justify-self-start" href="/">
          All workspaces
        </Link>
        {name && <h1 className="break-words text-2xl font-semibold tracking-tight">{name}</h1>}
      </div>
      {error && (
        <p role="alert" className="text-danger">
          {error}
        </p>
      )}
      {!name && !error && (
        <p role="status" className="text-muted">
          Loading workspace…
        </p>
      )}
      {name && (
        <>
          <div className="flex gap-3" role="group" aria-label="Mode">
            {MODES.map(({ id, label }) => (
              <button
                key={id}
                className={mode === id ? "button" : "button-secondary"}
                aria-pressed={mode === id}
                onClick={() => setMode(id)}
              >
                {label}
              </button>
            ))}
          </div>
          {/* Both stay mounted, so switching does not lose the conversation. */}
          <div hidden={mode !== "ask"}>
            <Ask path={path} />
          </div>
          <div hidden={mode !== "search"}>
            <Search path={`${path}/search`} />
          </div>
          <Documents path={`${path}/documents`} refresh={imports} />
          {!demo && <Connectors path={path} onSynced={() => setImports((count) => count + 1)} />}
          {!demo && <Members path={path} user={user} />}
        </>
      )}
    </>
  );
}
