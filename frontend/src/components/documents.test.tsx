import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Documents, formatBytes } from "./documents";

const PATH = "/workspaces/w/documents";
const doc = (changes = {}) => ({
  id: "d1",
  filename: "plan.txt",
  size_bytes: 2048,
  status: "ready",
  error: null,
  can_retry: false,
  can_delete: true,
  ...changes,
});

let items: ReturnType<typeof doc>[];
let onPost: (url: URL, init: RequestInit) => Response;
let onDelete: () => Response;
const requests: string[] = [];

beforeEach(() => {
  items = [];
  requests.length = 0;
  onPost = () => Response.json(doc(), { status: 201 });
  onDelete = () => new Response(null, { status: 204 });
  vi.stubGlobal("fetch", async (input: string, init: RequestInit = {}) => {
    const url = new URL(input, "http://x");
    const method = init.method ?? "GET";
    requests.push(`${method} ${url.pathname.replace(`/api/v1${PATH}`, "")}${url.search}`);
    if (method === "POST") return onPost(url, init);
    if (method === "DELETE") return onDelete();
    return Response.json({ items, total: items.length, max_upload_bytes: 1024 ** 2 });
  });
});
afterEach(cleanup);

const file = (name: string, size = 5) => new File(["x".repeat(size)], name);
const choose = async (...files: File[]) =>
  userEvent.upload(await screen.findByLabelText(/Add documents/), files);

it("uploads the raw file and shows it until it is ready", async () => {
  let body: unknown;
  onPost = (url, init) => {
    body = init.body;
    expect(new Headers(init.headers).get("content-type")).toBeNull();
    items = [doc({ filename: url.searchParams.get("filename"), status: "queued" })];
    return Response.json(items[0], { status: 201 });
  };
  render(<Documents path={PATH} />);
  await screen.findByText("Nothing here yet.");
  await choose(file("a & b.txt"));
  expect(await screen.findByText("a & b.txt")).toBeTruthy();
  expect(body).toBeInstanceOf(File);
  await screen.findByText("Waiting");

  items = [{ ...items[0], status: "ready" }];
  expect(await screen.findByText("Ready", {}, { timeout: 4000 })).toBeTruthy();
});

it("does not poll once everything has settled", async () => {
  items = [doc()];
  render(<Documents path={PATH} />);
  await screen.findByText("Ready");
  await new Promise((resolve) => setTimeout(resolve, 2300));
  expect(requests).toHaveLength(1);
});

it("continues with the remaining files after one is rejected", async () => {
  onPost = (url) =>
    url.searchParams.get("filename") === "dup.txt"
      ? Response.json({ detail: "Already in the workspace." }, { status: 409 })
      : Response.json(doc(), { status: 201 });
  render(<Documents path={PATH} />);
  await screen.findByText(/up to 1 MB/);
  await choose(file("dup.txt"), file("big.txt", 1024 ** 2 + 1), file("ok.txt"));
  await screen.findByText("Already in the workspace.");
  await screen.findByText("Files can be at most 1 MB.");
  await waitFor(() => expect(requests).toContain("POST ?filename=ok.txt"));
  expect(requests).not.toContain("POST ?filename=big.txt");
  await waitFor(() => expect(screen.queryByText("ok.txt")).toBeNull());
});

it("explains a failure and lets the user retry", async () => {
  items = [doc({ status: "failed", error: "This file is damaged.", can_retry: true })];
  onPost = () => {
    items = [doc()];
    return Response.json(items[0]);
  };
  render(<Documents path={PATH} />);
  await screen.findByText(/This file is damaged/);
  await userEvent.click(screen.getByRole("button", { name: "Retry plan.txt" }));
  await screen.findByText("Ready");
  expect(requests).toContain("POST /d1/retry");
});

it("deletes only after confirmation, and reports a failed deletion", async () => {
  items = [doc()];
  const confirm = vi.fn(() => false);
  vi.stubGlobal("confirm", confirm);
  render(<Documents path={PATH} />);
  const button = await screen.findByRole("button", { name: "Delete plan.txt" });
  await userEvent.click(button);
  expect(requests).not.toContain("DELETE /d1");

  confirm.mockReturnValue(true);
  onDelete = () => Response.json({ detail: "Try again." }, { status: 503 });
  await userEvent.click(button);
  expect((await screen.findByRole("alert")).textContent).toBe("plan.txt: Try again.");
});

it("formats sizes", () => {
  expect([500, 2048, 1536, 26214400].map(formatBytes)).toEqual(["500 B", "2 KB", "1.5 KB", "25 MB"]);
});
