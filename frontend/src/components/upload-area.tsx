"use client";

import { useState, type DragEvent } from "react";
import { api, errorMessage } from "@/lib/session";

type Transfer = { id: number; name: string; state: "waiting" | "uploading" | "failed"; error?: string };

const ACCEPT = ".pdf,.docx,.md,.markdown,.txt";
let nextId = 0;

export function UploadArea({
  path,
  maxBytes,
  onUploaded,
}: {
  path: string;
  maxBytes: number | null;
  onUploaded: () => void;
}) {
  const [transfers, setTransfers] = useState<Transfer[]>([]);
  const [dragging, setDragging] = useState(false);
  const [restricted, setRestricted] = useState(false);
  const limit = maxBytes === null ? null : `${Math.floor(maxBytes / 1024 ** 2)} MB`;

  const change = (id: number, changes: Partial<Transfer>) =>
    setTransfers((all) => all.map((item) => (item.id === id ? { ...item, ...changes } : item)));
  const dismiss = (id: number) => setTransfers((all) => all.filter((item) => item.id !== id));

  async function upload(files: File[]) {
    const batch = files.map((file) => ({ file, id: nextId++ }));
    setTransfers((all) => [
      ...all.filter((item) => item.state !== "failed"),
      ...batch.map(({ file, id }) => ({ id, name: file.name, state: "waiting" as const })),
    ]);
    for (const { file, id } of batch) {
      if (maxBytes !== null && file.size > maxBytes) {
        change(id, { state: "failed", error: `Files can be at most ${limit}.` });
        continue;
      }
      change(id, { state: "uploading" });
      try {
        const visibility = restricted ? "&visibility=restricted" : "";
        await api(`${path}?filename=${encodeURIComponent(file.name)}${visibility}`, {
          method: "POST",
          body: file,
        });
        dismiss(id);
        onUploaded();
      } catch (cause) {
        change(id, { state: "failed", error: errorMessage(cause) });
      }
    }
  }

  function drop(event: DragEvent) {
    event.preventDefault();
    setDragging(false);
    void upload([...event.dataTransfer.files]);
  }

  return (
    <section className="grid gap-3">
      <label className="flex flex-wrap items-center gap-3">
        New documents can be read by
        <select
          className="input !w-auto"
          value={restricted ? "restricted" : "workspace"}
          onChange={(event) => setRestricted(event.target.value === "restricted")}
        >
          <option value="workspace">everyone in the workspace</option>
          <option value="restricted">me, owners and admins</option>
        </select>
      </label>
      <label
        className={`grid cursor-pointer gap-2 rounded-md border border-dashed p-5 ${
          dragging ? "border-accent bg-surface" : "border-line"
        }`}
        onDragOver={(event) => {
          event.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={drop}
      >
        <span className="font-medium">Add documents</span>
        <span id="upload-hint" className="text-sm text-muted">
          Choose or drop PDF, DOCX, Markdown or text files{limit && `, up to ${limit} each`}.
        </span>
        <input
          type="file"
          multiple
          accept={ACCEPT}
          aria-describedby="upload-hint"
          className="min-w-0 text-sm text-muted file:mr-3 file:min-h-11 file:cursor-pointer file:rounded-md file:border file:border-solid file:border-line file:bg-surface file:px-4 file:font-medium file:text-foreground"
          onChange={(event) => {
            void upload([...(event.target.files ?? [])]);
            event.target.value = ""; // so the same file can be chosen again
          }}
        />
      </label>
      <ul aria-live="polite" className="grid gap-2 empty:hidden">
        {transfers.map((transfer) => (
          <li key={transfer.id} className="flex items-baseline justify-between gap-4">
            <span className="min-w-0 break-words">
              {transfer.name}
              {transfer.error && <span className="block text-sm text-danger">{transfer.error}</span>}
            </span>
            {transfer.state === "failed" ? (
              <button
                className="link"
                aria-label={`Dismiss ${transfer.name}`}
                onClick={() => dismiss(transfer.id)}
              >
                Dismiss
              </button>
            ) : (
              <span className="text-sm text-muted">
                {transfer.state === "uploading" ? "Uploading…" : "Waiting"}
              </span>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}
