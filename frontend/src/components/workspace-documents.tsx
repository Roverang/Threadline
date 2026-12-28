"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { Documents } from "@/components/documents";
import { PageShell } from "@/components/page-shell";
import { Search } from "@/components/search";
import { SignedIn } from "@/components/session-gate";
import { api, errorMessage } from "@/lib/session";

export function WorkspaceDocuments() {
  const { workspaceId } = useParams<{ workspaceId: string }>();
  return (
    <SignedIn>
      {(user) => (
        <PageShell user={user}>
          <Workspace key={workspaceId} id={workspaceId} />
        </PageShell>
      )}
    </SignedIn>
  );
}

function Workspace({ id }: { id: string }) {
  const [name, setName] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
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
          <Search path={`${path}/search`} />
          <Documents path={`${path}/documents`} />
        </>
      )}
    </>
  );
}
