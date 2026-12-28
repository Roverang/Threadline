"use client";

import { useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/session";

type Result = {
  document_id: string;
  filename: string;
  page: number | null;
  position: number;
  excerpt: string;
};

export function Search({ path }: { path: string }) {
  const [found, setFound] = useState<{ query: string; results: Result[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const query = String(new FormData(event.currentTarget).get("query")).trim();
    if (!query) return;
    setError(null);
    setBusy(true);
    try {
      const { results } = await api<{ results: Result[] }>(path, {
        method: "POST",
        body: JSON.stringify({ query }),
      });
      setFound({ query, results });
    } catch (cause) {
      setFound(null);
      setError(errorMessage(cause));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="grid gap-4" aria-label="Search">
      <form role="search" onSubmit={submit} className="flex flex-wrap items-end gap-3">
        <label className="grid min-w-48 flex-1 gap-1">
          Search this workspace
          <input
            className="input"
            name="query"
            type="search"
            required
            maxLength={500}
            placeholder="Ask in your own words"
          />
        </label>
        <button className="button" disabled={busy}>
          {busy ? "Searching…" : "Search"}
        </button>
      </form>

      {error && (
        <p role="alert" className="text-danger">
          {error}
        </p>
      )}

      {found && (
        <div className="grid gap-4" aria-busy={busy}>
          <div className="flex items-baseline justify-between gap-4">
            <h2 role="status" className="min-w-0 break-words text-lg font-semibold">
              {found.results.length > 0
                ? `Closest passages for “${found.query}”`
                : "No documents are ready to search yet."}
            </h2>
            <button className="link" onClick={() => setFound(null)}>
              Clear
            </button>
          </div>
          {found.results.length > 0 && (
            <ol className="thread grid gap-5">
              {found.results.map((result) => (
                <li key={`${result.document_id}:${result.position}`} className="grid gap-1">
                  <p className="min-w-0 break-words font-medium">
                    {result.filename}
                    {result.page !== null && (
                      <span className="font-normal text-muted"> · Page {result.page}</span>
                    )}
                  </p>
                  <p className="min-w-0 break-words">{result.excerpt}</p>
                </li>
              ))}
            </ol>
          )}
        </div>
      )}
    </section>
  );
}
