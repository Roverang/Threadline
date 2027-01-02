import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Ask } from "./ask";
import { Documents } from "./documents";
import { PageShell } from "./page-shell";
import { Workspaces } from "./workspaces";
import { restoreSession } from "@/lib/session";

const USER = { id: "u", email: "visitor@demo.invalid", name: "Visitor", email_verified: true };

beforeEach(async () => {
  vi.stubGlobal("fetch", async (url: string) => {
    if (url.endsWith("/auth/refresh"))
      return Response.json({ access_token: "t", user: USER, demo: true });
    if (url.endsWith("/workspaces")) return Response.json([]);
    return Response.json({ items: [], total: 0, max_upload_bytes: 1 });
  });
  await restoreSession();
});
afterEach(cleanup);

it("discloses the demo and offers nothing that would be refused", async () => {
  render(
    <PageShell user={USER}>
      <Ask path="/workspaces/w" />
      <Documents path="/workspaces/w/documents" />
    </PageShell>,
  );
  await screen.findByText("Nothing here yet.");
  expect(screen.getByText("Public demo.")).toBeTruthy();
  expect(screen.getByRole("list", { name: "Example questions" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Sign out" })).toBeNull();
  expect(document.querySelector("input[type=file]")).toBeNull();
});

it("cannot create workspaces", async () => {
  render(<Workspaces user={USER} />);
  await vi.waitFor(() => expect(screen.queryByRole("status")).toBeNull());
  expect(screen.queryByRole("button", { name: "Create workspace" })).toBeNull();
});
