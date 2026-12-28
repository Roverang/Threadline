import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Ask } from "./ask";

const CITATION = {
  document_id: "d1",
  filename: "handbook.pdf",
  page: 3,
  quote: "25 days of leave",
  excerpt: "Staff get 25 days of leave each year.",
};
const ANSWER = {
  statements: [
    { text: "You get 25 days.", citations: [1] },
    { text: "<b>Really</b>.", citations: [1] },
  ],
  citations: [CITATION],
  omitted: 0,
};

let respond: () => Response | Promise<Response>;
let file: () => Response;
const bodies: { question: string; history: unknown[] }[] = [];

beforeEach(() => {
  bodies.length = 0;
  respond = () => Response.json(ANSWER);
  file = () => new Response("%PDF-", { headers: { "content-type": "application/pdf" } });
  vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
    if (url === "/api/v1/workspaces/w/documents/d1/file") return file();
    expect(url).toBe("/api/v1/workspaces/w/answers");
    bodies.push(JSON.parse(String(init.body)));
    return respond();
  });
  URL.createObjectURL = vi.fn(() => "blob:x");
  URL.revokeObjectURL = vi.fn();
  render(<Ask path="/workspaces/w" />);
});
afterEach(cleanup);

const ask = (question: string) => userEvent.type(screen.getByRole("textbox"), `${question}{Enter}`);

it("shows the answer as text with its sources", async () => {
  await ask("How much leave?");
  expect(await screen.findByText(/You get 25 days\./)).toBeTruthy();
  expect(screen.getByText(/<b>Really<\/b>/)).toBeTruthy(); // never rendered as HTML
  const sources = screen.getByRole("list", { name: "Sources" });
  expect(within(sources).getByText("25 days of leave").tagName).toBe("MARK");
  const marker = screen.getAllByRole("link", { name: "Source 1" })[0];
  expect(document.getElementById(marker.getAttribute("href")!.slice(1))).toBeTruthy();
});

it("opens the cited document at its page", async () => {
  const tab = { opener: window, location: { href: "" }, close: vi.fn() };
  vi.stubGlobal("open", vi.fn(() => tab));
  await ask("x");
  await userEvent.click(await screen.findByRole("button", { name: "handbook.pdf, page 3" }));
  await vi.waitFor(() => expect(tab.location.href).toBe("blob:x#page=3"));
  expect(tab.opener).toBeNull();
});

it("reports a document that cannot be opened", async () => {
  const tab = { location: { href: "" }, close: vi.fn() };
  vi.stubGlobal("open", vi.fn(() => tab));
  file = () => Response.json({ detail: "Document not found" }, { status: 404 });
  await ask("x");
  await userEvent.click(await screen.findByRole("button", { name: "handbook.pdf, page 3" }));
  expect((await screen.findByRole("alert")).textContent).toBe("Document not found");
  expect(tab.close).toHaveBeenCalled();
});

it("sends earlier turns with a follow-up, and forgets them after starting over", async () => {
  await ask("How much leave?");
  await screen.findByText(/You get 25 days\./);
  await ask("And part-time?");
  await vi.waitFor(() => expect(bodies).toHaveLength(2));
  expect(bodies[1]).toEqual({
    question: "And part-time?",
    history: [{ question: "How much leave?", answer: "You get 25 days. <b>Really</b>." }],
  });
  await userEvent.click(await screen.findByRole("button", { name: "Start over" }));
  await ask("New topic");
  expect(bodies[2].history).toEqual([]);
});

it("says when the evidence is insufficient or could not be confirmed", async () => {
  respond = () => Response.json({ statements: [], citations: [], omitted: 0 });
  await ask("x");
  expect(await screen.findByText(/don’t contain enough/)).toBeTruthy();
  respond = () => Response.json({ statements: [], citations: [], omitted: 2 });
  await ask("y");
  expect(await screen.findByText(/couldn’t confirm/)).toBeTruthy();
});

it("discloses that part of an answer was left out", async () => {
  respond = () => Response.json({ ...ANSWER, omitted: 1 });
  await ask("x");
  expect(await screen.findByText(/Part of the answer was left out/)).toBeTruthy();
});

it("shows progress, then an error that can be retried", async () => {
  let finish: (response: Response) => void = () => {};
  respond = () => new Promise((resolve) => (finish = resolve));
  await ask("x");
  expect(screen.getByRole("status").textContent).toContain("Reading");
  expect(screen.getByRole("button", { name: "Answering…" })).toHaveProperty("disabled", true);
  finish(Response.json({ detail: "Busy. Try again." }, { status: 503 }));
  expect(await screen.findByText("Busy. Try again.")).toBeTruthy();

  respond = () => Response.json(ANSWER);
  await userEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByText(/You get 25 days\./)).toBeTruthy();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(bodies.map(({ question }) => question)).toEqual(["x", "x"]);
});
