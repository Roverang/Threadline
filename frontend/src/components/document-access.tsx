"use client";

import { useEffect, useState, type FormEvent } from "react";
import type { Member } from "@/components/members";
import { api, errorMessage } from "@/lib/session";

type Access = { visibility: "workspace" | "restricted"; user_ids: string[] };

/** Chooses who may read one document. */
export function DocumentAccess({
  workspacePath,
  documentId,
  onClose,
}: {
  workspacePath: string;
  documentId: string;
  onClose: () => void;
}) {
  const url = `${workspacePath}/documents/${documentId}/access`;
  const [access, setAccess] = useState<Access | null>(null);
  const [members, setMembers] = useState<Member[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    Promise.all([api<Access>(url), api<Member[]>(`${workspacePath}/members`)]).then(
      ([current, everyone]) => {
        setMembers(everyone);
        setAccess(current);
      },
      (cause) => setError(errorMessage(cause)),
    );
  }, [url, workspacePath]);

  async function save(event: FormEvent) {
    event.preventDefault();
    setError(null);
    try {
      await api(url, { method: "PUT", body: JSON.stringify(access) });
      onClose();
    } catch (cause) {
      setError(errorMessage(cause));
    }
  }

  const choose = (id: string, chosen: boolean) =>
    setAccess(
      (current) =>
        current && {
          ...current,
          user_ids: chosen
            ? [...current.user_ids, id]
            : current.user_ids.filter((other) => other !== id),
        },
    );

  return (
    <form onSubmit={save} className="grid w-full gap-3 rounded-md border border-line p-4">
      {error && (
        <p role="alert" className="text-danger">
          {error}
        </p>
      )}
      {!access && !error && (
        <p role="status" className="text-muted">
          Loading access…
        </p>
      )}
      {access && (
        <>
          <fieldset className="grid gap-2">
            <legend className="mb-2 font-medium">Who can read this</legend>
            {(
              [
                ["workspace", "Everyone in the workspace"],
                ["restricted", "Only chosen people"],
              ] as const
            ).map(([value, label]) => (
              <label key={value} className="flex items-center gap-2">
                <input
                  type="radio"
                  name="visibility"
                  checked={access.visibility === value}
                  onChange={() => setAccess({ ...access, visibility: value })}
                />
                {label}
              </label>
            ))}
          </fieldset>
          {access.visibility === "restricted" && (
            <fieldset className="grid gap-2">
              <legend className="mb-2 text-sm text-muted">
                The uploader, owners and admins can always read it.
              </legend>
              {members
                .filter((member) => member.role === "member")
                .map((member) => (
                  <label key={member.user_id} className="flex items-center gap-2">
                    <input
                      type="checkbox"
                      checked={access.user_ids.includes(member.user_id)}
                      onChange={(event) => choose(member.user_id, event.target.checked)}
                    />
                    <span className="min-w-0 break-all">
                      {member.name} <span className="text-sm text-muted">{member.email}</span>
                    </span>
                  </label>
                ))}
            </fieldset>
          )}
        </>
      )}
      <div className="flex gap-3">
        <button className="button" disabled={!access}>
          Save access
        </button>
        <button type="button" className="button-secondary" onClick={onClose}>
          Cancel
        </button>
      </div>
    </form>
  );
}
