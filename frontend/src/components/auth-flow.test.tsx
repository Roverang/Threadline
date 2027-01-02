import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const router = { replace: vi.fn() };
let query = "";
vi.mock("next/navigation", () => ({
  useRouter: () => router,
  useSearchParams: () => new URLSearchParams(query),
}));

const USER = { id: "1", email: "ada@example.com", name: "Ada", email_verified: true };
const json = (body: unknown, status = 200) => Response.json(body as object, { status });

let routes: Record<string, () => Response>;
let LoginPage: () => React.ReactNode;
let HomePage: () => React.ReactNode;

beforeEach(async () => {
  query = "";
  router.replace.mockReset();
  routes = {
    "POST /auth/refresh": () => json({ detail: "Session expired" }, 401),
    "GET /auth/providers": () => json({ google: false }),
  };
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${url.replace("/api/v1", "")}`;
    if (!routes[key]) throw new Error(`unexpected request: ${key}`);
    return routes[key]();
  });
  vi.resetModules();
  LoginPage = (await import("@/app/login/page")).default;
  HomePage = (await import("@/app/page")).default;
});
afterEach(cleanup);

async function submitLogin() {
  await userEvent.type(await screen.findByLabelText("Email"), USER.email);
  await userEvent.type(screen.getByLabelText("Password"), "correct horse battery");
  await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
}

it("shows a rejected login and lets the user try again", async () => {
  routes["POST /auth/login"] = () => json({ detail: "Incorrect email or password" }, 401);
  render(<LoginPage />);
  await submitLogin();
  expect((await screen.findByRole("alert")).textContent).toBe("Incorrect email or password");
  expect(screen.getByRole("button", { name: "Sign in" })).toHaveProperty("disabled", false);
});

it("leaves the login page after signing in", async () => {
  routes["POST /auth/login"] = () => json({ access_token: "t", user: USER });
  render(<LoginPage />);
  await submitLogin();
  await vi.waitFor(() => expect(router.replace).toHaveBeenCalledWith("/"));
});

it("offers Google only when configured, and explains a failed attempt", async () => {
  query = "error=account_exists";
  routes["GET /auth/providers"] = () => json({ google: true });
  render(<LoginPage />);
  expect(await screen.findByRole("link", { name: "Continue with Google" })).toBeTruthy();
  expect(screen.getByRole("alert").textContent).toMatch(/already has a password/);
});

it("sends visitors from home to login", async () => {
  render(<HomePage />);
  await vi.waitFor(() => expect(router.replace).toHaveBeenCalledWith("/login"));
});

it("lists workspaces and adds a new one", async () => {
  routes["POST /auth/refresh"] = () => json({ access_token: "t", user: USER });
  routes["GET /workspaces"] = () => json([{ id: "a", name: "Ada's workspace", role: "owner" }]);
  routes["POST /workspaces"] = () => json({ id: "b", name: "Acme", role: "owner" }, 201);
  render(<HomePage />);
  expect(await screen.findByText("Ada's workspace")).toBeTruthy();
  await userEvent.type(screen.getByLabelText("New workspace name"), "Acme");
  await userEvent.click(screen.getByRole("button", { name: "Create workspace" }));
  expect(await screen.findByText("Acme")).toBeTruthy();
});

it("does not mistake an unreachable server for being signed out", async () => {
  routes["POST /auth/refresh"] = () => new Response("bad gateway", { status: 502 });
  render(<HomePage />);
  expect(await screen.findByRole("button", { name: "Try again" })).toBeTruthy();
  expect(router.replace).not.toHaveBeenCalled();
});
