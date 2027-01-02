"use client";

import { useSearchParams } from "next/navigation";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { leaveTo } from "@/lib/leave-to";
import { api, errorMessage } from "@/lib/session";

type Connection = {
  id: string;
  provider: string;
  title: string;
  account: string;
  owner: string | null;
  mine: boolean;
  status: "active" | "revoked";
  syncing: boolean;
  selected: number;
  last_synced_at: string | null;
  error: string | null;
  warning: string | null;
};
type Overview = { providers: { id: string; title: string }[]; connections: Connection[] };
type Resource = { id: string; name: string; selected: boolean };

const POLL_MS = 4000;
const NOTES: Record<string, string> = {
  google_drive:
    "Choose folders. Each file can be read here by those Google Drive shares it with. Where " +
    "your account cannot see who that is, only you can read it.",
  slack:
    "Invite the Threadline app to a channel in Slack, then choose it here. People can read " +
    "what they can see in Slack, matched by email address.",
  notion: "Choose pages. Only you can read what you import from Notion.",
};
const OUTCOMES: Record<string, string> = {
  done: "Connected. Now choose what to import.",
  failed: "The account could not be connected. Try again.",
  "other-account":
    "That is a different account. Disconnect the existing one first, then connect the new one.",
};

export function Connectors({ path, onSynced }: { path: string; onSynced: () => void }) {
  const outcome = OUTCOMES[useSearchParams().get("connection") ?? ""];
  const [data, setData] = useState<Overview | null>(null);
  const [version, setVersion] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [choosing, setChoosing] = useState<string | null>(null);
  const wasSyncing = useRef(false);
  const synced = useRef(onSynced);
  const url = `${path}/connectors`;
  const reload = () => setVersion((current) => current + 1);

  useEffect(() => {
    synced.current = onSynced;
  }, [onSynced]);

  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    async function load() {
      let syncing = wasSyncing.current;
      try {
        const next = await api<Overview>(url);
        if (stopped) return;
        setData(next);
        syncing = next.connections.some((connection) => connection.syncing);
        // Documents appear and disappear as synchronization goes.
        if (syncing || wasSyncing.current) synced.current();
        wasSyncing.current = syncing;
      } catch (cause) {
        if (stopped) return;
        setError(errorMessage(cause));
      }
      if (syncing) timer = setTimeout(load, POLL_MS);
    }

    void load();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [url, version]);

  async function act(action: () => Promise<unknown>) {
    setError(null);
    try {
      await action();
    } catch (cause) {
      setError(errorMessage(cause));
    }
    reload();
  }

  const connect = (provider: string) =>
    act(async () => {
      const started = await api<{ authorize_url: string }>(`${url}/${provider}`, {
        method: "POST",
      });
      leaveTo(started.authorize_url);
    });

  function disconnect(connection: Connection) {
    const question =
      `Disconnect ${connection.title} (${connection.account})? ` +
      "Everything imported from it will be removed from this workspace.";
    if (window.confirm(question)) {
      wasSyncing.current = true; // so that the document list is read again
      void act(() => api(`${url}/${connection.id}`, { method: "DELETE" }));
    }
  }

  // Nothing to show where no source is configured or connected.
  if (data && !data.providers.length && !data.connections.length) return null;

  const connected = new Set(data?.connections.filter((c) => c.mine).map((c) => c.provider));

  return (
    <section className="grid gap-4" aria-labelledby="sources-heading">
      <h2 id="sources-heading" className="text-lg font-semibold">
        Sources
      </h2>
      {outcome && <p role="status">{outcome}</p>}
      {error && (
        <p role="alert" className="text-danger">
          {error}
        </p>
      )}
      {!data && !error && (
        <p role="status" className="text-muted">
          Loading sources…
        </p>
      )}
      {data && data.connections.length > 0 && (
        <ul className="thread grid gap-5">
          {data.connections.map((connection) => (
            <li key={connection.id} className="grid gap-2">
              <div>
                <p className="break-words font-medium">
                  {connection.title} <span className="text-muted">{connection.account}</span>
                </p>
                <p className="text-sm text-muted">
                  {!connection.mine && <>Connected by {connection.owner} · </>}
                  {state(connection)}
                </p>
                {connection.error && <p className="text-sm text-danger">{connection.error}</p>}
                {connection.warning && <p className="text-sm">{connection.warning}</p>}
              </div>
              <div className="flex flex-wrap gap-4">
                {connection.mine && connection.status === "active" && (
                  <>
                    <button
                      className="link"
                      aria-expanded={choosing === connection.id}
                      onClick={() =>
                        setChoosing(choosing === connection.id ? null : connection.id)
                      }
                    >
                      Choose what to import
                    </button>
                    <button
                      className="link"
                      onClick={() =>
                        void act(() => api(`${url}/${connection.id}/sync`, { method: "POST" }))
                      }
                    >
                      Sync now
                    </button>
                  </>
                )}
                {connection.mine && connection.status === "revoked" && (
                  <button className="link" onClick={() => void connect(connection.provider)}>
                    Reconnect
                  </button>
                )}
                <button className="link" onClick={() => disconnect(connection)}>
                  Disconnect
                </button>
              </div>
              {choosing === connection.id && (
                <Selection
                  url={`${url}/${connection.id}`}
                  note={NOTES[connection.provider]}
                  onClose={() => {
                    setChoosing(null);
                    wasSyncing.current = true;
                    reload();
                  }}
                />
              )}
            </li>
          ))}
        </ul>
      )}
      {data && (
        <div className="flex flex-wrap gap-3">
          {data.providers
            .filter((provider) => !connected.has(provider.id))
            .map((provider) => (
              <button
                key={provider.id}
                className="button-secondary"
                onClick={() => void connect(provider.id)}
              >
                Connect {provider.title}
              </button>
            ))}
        </div>
      )}
    </section>
  );
}

function state({ status, syncing, selected, last_synced_at }: Connection): string {
  if (status === "revoked") return "Not connected";
  if (syncing) return "Synchronizing…";
  if (!selected) return "Nothing chosen yet";
  if (!last_synced_at) return "Not synchronized yet";
  return `Last synchronized ${new Date(last_synced_at).toLocaleString()}`;
}

/** Chooses the folders, channels or pages to import. */
function Selection({ url, note, onClose }: { url: string; note?: string; onClose: () => void }) {
  const [resources, setResources] = useState<Resource[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    api<Resource[]>(`${url}/resources`).then(setResources, (cause) =>
      setError(errorMessage(cause)),
    );
  }, [url]);

  async function save(event: FormEvent) {
    event.preventDefault();
    setError(null);
    setSaving(true);
    try {
      const ids = resources!.filter((resource) => resource.selected).map(({ id }) => id);
      await api(`${url}/selection`, { method: "PUT", body: JSON.stringify({ ids }) });
      onClose();
    } catch (cause) {
      setError(errorMessage(cause));
      setSaving(false);
    }
  }

  const choose = (id: string, selected: boolean) =>
    setResources(
      (current) =>
        current &&
        current.map((resource) => (resource.id === id ? { ...resource, selected } : resource)),
    );

  return (
    <form onSubmit={save} className="grid gap-3 rounded-md border border-line p-4">
      {note && <p className="text-sm text-muted">{note}</p>}
      {error && (
        <p role="alert" className="text-danger">
          {error}
        </p>
      )}
      {!resources && !error && (
        <p role="status" className="text-muted">
          Reading your account…
        </p>
      )}
      {resources?.length === 0 && <p>Nothing is available to import.</p>}
      {resources && resources.length > 0 && (
        <fieldset className="grid max-h-72 gap-2 overflow-y-auto">
          <legend className="sr-only">What to import</legend>
          {resources.map((resource) => (
            <label key={resource.id} className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={resource.selected}
                onChange={(event) => choose(resource.id, event.target.checked)}
              />
              <span className="min-w-0 break-words">{resource.name}</span>
            </label>
          ))}
        </fieldset>
      )}
      <div className="flex gap-3">
        <button className="button" disabled={!resources || saving}>
          Import chosen
        </button>
        <button type="button" className="button-secondary" onClick={onClose}>
          Cancel
        </button>
      </div>
    </form>
  );
}
