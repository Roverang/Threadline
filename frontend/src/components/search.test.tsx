import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Search } from "./search";

const RESULT = {
  document_id: "d1",
  filename: "handbook.pdf",
  page: 2,
  position: 0,
  excerpt: "Employees receive annual leave.",
};

let respond: () => Response | Promise<Response>;
const bodies: unknown[] = [];

beforeEach(() => {
  bodies.length = 0;
  respond = () => Response.json({ results: [RESULT] });
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    expect(url).toBe("/api/v1/workspaces/w/search");
    bodies.push(JSON.parse(String(init.body)));
    return respond();
  });
  render(<Search path="/workspaces/w/search" />);
});
afterEach(cleanup);

const search = async (query: string) => {
  const input = screen.getByRole("searchbox", { name: "Search this workspace" });
  await userEvent.clear(input);
  await userEvent.type(input, `${query}{Enter}`);
};

it("shows the document, page and excerpt of each result, and clears them", async () => {
  await search("  time off ");
  expect(await screen.findByText("Employees receive annual leave.")).toBeTruthy();
  expect(screen.getByText("handbook.pdf").textContent).toBe("handbook.pdf · Page 2");
  expect(screen.getByRole("status").textContent).toContain("“time off”");
  expect(bodies).toEqual([{ query: "time off" }]);
  await userEvent.click(screen.getByRole("button", { name: "Clear" }));
  expect(screen.queryByText("handbook.pdf")).toBeNull();
});

it("omits the page for documents without pages", async () => {
  respond = () => Response.json({ results: [{ ...RESULT, filename: "a.txt", page: null }] });
  await search("x");
  expect((await screen.findByText("a.txt")).textContent).toBe("a.txt");
});

it("says when nothing can be searched", async () => {
  respond = () => Response.json({ results: [] });
  await search("x");
  expect(await screen.findByText("No documents are ready to search yet.")).toBeTruthy();
});

it("ignores a blank query", async () => {
  await search("   ");
  expect(bodies).toEqual([]);
});

it("replaces old results with the error when search fails, and can search again", async () => {
  await search("x");
  await screen.findByText("handbook.pdf");
  respond = () => Response.json({ detail: "Search is unavailable." }, { status: 503 });
  await search("y");
  expect((await screen.findByRole("alert")).textContent).toBe("Search is unavailable.");
  expect(screen.queryByText("handbook.pdf")).toBeNull();
  respond = () => Response.json({ results: [RESULT] });
  await search("z");
  expect(await screen.findByText("handbook.pdf")).toBeTruthy();
  expect(screen.queryByRole("alert")).toBeNull();
});

it("blocks a second search while one is running", async () => {
  let finish: (response: Response) => void = () => {};
  respond = () => new Promise((resolve) => (finish = resolve));
  await search("x");
  expect(screen.getByRole("button", { name: "Searching…" })).toHaveProperty("disabled", true);
  finish(Response.json({ results: [RESULT] }));
  await screen.findByText("handbook.pdf");
});
