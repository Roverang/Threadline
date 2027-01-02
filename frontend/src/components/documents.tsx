"use client";

import { useEffect, useState } from "react";
import { DocumentAccess } from "@/components/document-access";
import { UploadArea } from "@/components/upload-area";
import { api, errorMessage, useDemo } from "@/lib/session";

type Document = {
  id: string;
  filename: string;
  size_bytes: number;
  status: "queued" | "processing" | "ready" | "failed";
  error: string | null;
  can_retry: boolean;
  can_delete: boolean;
  visibility: "workspace" | "restricted";
  can_share: boolean;
  source: string | null;
};

type DocumentPage = { items: Document[]; total: number; max_upload_bytes: number };

const PAGE_SIZE = 25;
const POLL_MS = 2000;
const SOURCES: Record<string, string> = {
  google_drive: "Google Drive",
  slack: "Slack",
  notion: "Notion",
};
const STATUS = { queued: "Waiting", processing: "Processing…", ready: "Ready", failed: "Failed" };

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const [value, unit] = bytes < 1024 ** 2 ? [bytes / 1024, "KB"] : [bytes / 1024 ** 2, "MB"];
  return `${value < 10 ? Math.round(value * 10) / 10 : Math.round(value)} ${unit}`;
}

export function Documents({ path, refresh = 0 }: { path: string; refresh?: number }) {
  const demo = useDemo();
  const [page, setPage] = useState(0);
  const [version, setVersion] = useState(0);
  const [data, setData] = useState<DocumentPage | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [sharing, setSharing] = useState<string | null>(null);
  const reload = () => setVersion((current) => current + 1);

  // Fetch, then keep fetching while anything on this page is still being processed.
  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    async function load() {
      let again = true;
      try {
        const next = await api<DocumentPage>(
          `${path}?limit=${PAGE_SIZE}&offset=${page * PAGE_SIZE}`,
        );
        if (stopped) return;
        setError(null);
        // Deleting the last document on the last page leaves that page empty.
        if (next.items.length === 0 && page > 0) return setPage(page - 1);
        setData(next);
        again = next.items.some(({ status }) => status === "queued" || status === "processing");
      } catch (cause) {
        if (stopped) return;
        setError(errorMessage(cause));
      }
      if (again) timer = setTimeout(load, POLL_MS);
    }

    void load();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [path, page, version, refresh]);

  async function act(document: Document, init: RequestInit, suffix = "") {
    setActionError(null);
    try {
      await api(`${path}/${document.id}${suffix}`, init);
    } catch (cause) {
      setActionError(`${document.filename}: ${errorMessage(cause)}`);
    }
    reload();
  }

  function remove(document: Document) {
    if (window.confirm(`Delete “${document.filename}”? This can't be undone.`)) {
      void act(document, { method: "DELETE" });
    }
  }

  const pages = Math.ceil((data?.total ?? 0) / PAGE_SIZE);

  return (
    <>
      {!demo && (
        <UploadArea
          path={path}
          maxBytes={data?.max_upload_bytes ?? null}
          onUploaded={() => {
            setPage(0);
            reload();
          }}
        />
      )}

      <section className="grid gap-4" aria-labelledby="documents-heading">
        <h2 id="documents-heading" className="text-lg font-semibold">
          Documents
        </h2>
        {[error, actionError].map(
          (text, index) =>
            text && (
              <p key={index} role="alert" className="break-words text-danger">
                {text}
              </p>
            ),
        )}
        {!data && !error && (
          <p role="status" className="text-muted">
            Loading documents…
          </p>
        )}
        {data?.total === 0 && <p className="text-muted">Nothing here yet.</p>}
        {data && data.total > 0 && (
          <ul className="thread grid gap-5">
            {data.items.map((document) => (
              <li key={document.id} className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
                <div className="min-w-0 flex-1 basis-60">
                  <p className="break-words font-medium">{document.filename}</p>
                  <p className="text-sm text-muted">
                    {formatBytes(document.size_bytes)} ·{" "}
                    <span className={document.status === "failed" ? "text-danger" : undefined}>
                      {STATUS[document.status]}
                    </span>
                    {document.error && <> · {document.error}</>}
                    {document.source ? (
                      <> · From {SOURCES[document.source] ?? document.source}</>
                    ) : (
                      document.visibility === "restricted" && <> · Restricted</>
                    )}
                  </p>
                </div>
                {document.can_retry && (
                  <button
                    className="link"
                    aria-label={`Retry ${document.filename}`}
                    onClick={() => void act(document, { method: "POST" }, "/retry")}
                  >
                    Retry
                  </button>
                )}
                {document.can_share && (
                  <button
                    className="link"
                    aria-label={`Access to ${document.filename}`}
                    aria-expanded={sharing === document.id}
                    onClick={() => setSharing(sharing === document.id ? null : document.id)}
                  >
                    Access
                  </button>
                )}
                {document.can_delete && (
                  <button
                    className="link"
                    aria-label={`Delete ${document.filename}`}
                    onClick={() => remove(document)}
                  >
                    Delete
                  </button>
                )}
                {sharing === document.id && (
                  <DocumentAccess
                    workspacePath={path.replace(/\/documents$/, "")}
                    documentId={document.id}
                    onClose={() => {
                      setSharing(null);
                      reload();
                    }}
                  />
                )}
              </li>
            ))}
          </ul>
        )}
        {pages > 1 && (
          <nav className="flex items-center gap-4" aria-label="Document pages">
            <button
              className="button-secondary"
              disabled={page === 0}
              onClick={() => setPage(page - 1)}
            >
              Newer
            </button>
            <span className="text-muted">
              Page {page + 1} of {pages}
            </span>
            <button
              className="button-secondary"
              disabled={page + 1 >= pages}
              onClick={() => setPage(page + 1)}
            >
              Older
            </button>
          </nav>
        )}
      </section>
    </>
  );
}
