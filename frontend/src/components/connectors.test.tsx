import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Connectors } from "./connectors";

const leaveTo = vi.fn();
let query = "";
vi.mock("@/lib/leave-to", () => ({ leaveTo: (url: string) => leaveTo(url) }));
vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams(query) }));

const DRIVE = {
  id: "c1",
  provider: "google_drive",
  title: "Google Drive",
  account: "uma@example.com",
  owner: "Uma",
  mine: true,
  status: "active",
  syncing: false,
  selected: 0,
  last_synced_at: null,
  error: null,
  warning: null,
};
const PROVIDERS = [
  { id: "google_drive", title: "Google Drive" },
  { id: "slack", title: "Slack" },
];
const json = (body: unknown, status = 200) => Response.json(body as object, { status });

let connections: object[];
let routes: Record<string, () => Response>;
let sent: [string, string | null][];

beforeEach(() => {
  query = "";
  connections = [DRIVE];
  sent = [];
  leaveTo.mockReset();
  routes = { "GET /connectors": () => json({ providers: PROVIDERS, connections }) };
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${url.replace("/api/v1/w", "")}`;
    if (!routes[key]) throw new Error(`unexpected request: ${key}`);
    sent.push([key, typeof init?.body === "string" ? init.body : null]);
    return routes[key]();
  });
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const show = (onSynced = () => {}) => render(<Connectors path="/w" onSynced={onSynced} />);

it("sends the browser to the provider to connect", async () => {
  routes["POST /connectors/slack"] = () => json({ authorize_url: "https://slack.example/auth" });
  show();
  await userEvent.click(await screen.findByRole("button", { name: "Connect Slack" }));
  expect(leaveTo).toHaveBeenCalledWith("https://slack.example/auth");
  expect(screen.queryByRole("button", { name: "Connect Google Drive" })).toBeNull();
});

it("imports what is chosen", async () => {
  routes["GET /connectors/c1/resources"] = () =>
    json([
      { id: "f1", name: "Handbook", selected: false },
      { id: "f2", name: "Diary", selected: false },
    ]);
  routes["PUT /connectors/c1/selection"] = () => new Response(null, { status: 204 });
  show();
  await userEvent.click(await screen.findByRole("button", { name: "Choose what to import" }));
  await userEvent.click(await screen.findByRole("checkbox", { name: "Handbook" }));
  await userEvent.click(screen.getByRole("button", { name: "Import chosen" }));
  expect(sent).toContainEqual(["PUT /connectors/c1/selection", '{"ids":["f1"]}']);
});

it("shows errors, and offers to reconnect a revoked account", async () => {
  connections = [{ ...DRIVE, status: "revoked", error: "Connect again." }];
  show();
  expect(await screen.findByText("Connect again.")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Reconnect" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Sync now" })).toBeNull();
});

it("only lets others disconnect a connection", async () => {
  connections = [{ ...DRIVE, mine: false }];
  show();
  expect(await screen.findByText(/Connected by Uma/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Sync now" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Choose what to import" })).toBeNull();
  expect(screen.getByRole("button", { name: "Disconnect" })).toBeTruthy();
});

it("disconnects after confirming, and has the documents read again", async () => {
  vi.spyOn(window, "confirm").mockReturnValue(true);
  routes["DELETE /connectors/c1"] = () => {
    connections = [];
    return new Response(null, { status: 204 });
  };
  const onSynced = vi.fn();
  show(onSynced);
  await userEvent.click(await screen.findByRole("button", { name: "Disconnect" }));
  expect(await screen.findByRole("button", { name: "Connect Google Drive" })).toBeTruthy();
  expect(onSynced).toHaveBeenCalled();
});

it("reports the outcome of connecting, and stays away where nothing is configured", async () => {
  query = "connection=other-account";
  show();
  expect(await screen.findByText(/different account/)).toBeTruthy();
  cleanup();
  routes["GET /connectors"] = () => json({ providers: [], connections: [] });
  const { container } = show();
  await vi.waitFor(() => expect(container.textContent).toBe(""));
});
