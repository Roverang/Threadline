import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const router = { replace: vi.fn() };
vi.mock("next/navigation", () => ({
  useRouter: () => router,
  useSearchParams: () => new URLSearchParams(),
}));

const ADA = { id: "1", email: "ada@example.com", name: "Ada", email_verified: true };
const NEW = { ...ADA, email_verified: false };
const json = (body: unknown, status = 200) => Response.json(body as object, { status });
const noContent = () => new Response(null, { status: 204 });

let routes: Record<string, (body: Record<string, unknown>) => Response>;
let sent: [string, Record<string, unknown> | null][];

beforeEach(() => {
  router.replace.mockReset();
  sent = [];
  window.location.hash = "";
  routes = {
    "POST /auth/refresh": () => json({ access_token: "t", user: ADA }),
    "GET /auth/providers": () => json({ google: false }),
  };
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${url.replace("/api/v1", "")}`;
    if (!routes[key]) throw new Error(`unexpected request: ${key}`);
    const body = typeof init?.body === "string" ? JSON.parse(init.body) : null;
    sent.push([key, body]);
    return routes[key](body ?? {});
  });
  vi.resetModules(); // each test starts without a session
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const signedOut = () => json({ detail: "Session expired" }, 401);
const bodyOf = (key: string) => sent.find(([name]) => name === key)?.[1];

it("keeps an unverified account out until it confirms", async () => {
  const { SignedIn } = await import("./session-gate");
  routes["POST /auth/refresh"] = () => json({ access_token: "t", user: NEW });
  routes["POST /auth/verify-email/resend"] = () => new Response("null", { status: 202 });
  routes["GET /auth/me"] = () => json(ADA);
  render(<SignedIn>{() => <p>workspaces</p>}</SignedIn>);

  await userEvent.click(await screen.findByRole("button", { name: "Send a new link" }));
  expect(await screen.findByText("A new link is on its way.")).toBeTruthy();
  expect(screen.queryByText("workspaces")).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "I have confirmed it" }));
  expect(await screen.findByText("workspaces")).toBeTruthy();
});

it("confirms an address with the token from the fragment", async () => {
  window.location.hash = "#token=abc";
  const { VerifyEmail } = await import("./verify-email");
  routes["POST /auth/refresh"] = () => json({ access_token: "t", user: NEW });
  routes["POST /auth/verify-email"] = () => json(ADA);
  routes["GET /auth/me"] = () => json(ADA);
  render(<VerifyEmail />);
  await userEvent.click(await screen.findByRole("button", { name: "Confirm this address" }));
  await vi.waitFor(() => expect(router.replace).toHaveBeenCalledWith("/"));
  expect(bodyOf("POST /auth/verify-email")).toEqual({ token: "abc" });
});

it("changes a password from a reset link, and reports a used one", async () => {
  window.location.hash = "#token=abc";
  const { ResetPassword } = await import("./password-reset");
  let used = true;
  routes["POST /auth/reset-password"] = () =>
    used ? json({ detail: "This link has expired or was already used." }, 400) : noContent();
  render(<ResetPassword />);
  await userEvent.type(screen.getByLabelText("New password"), "a different long password");
  await userEvent.click(screen.getByRole("button", { name: "Change password" }));
  expect((await screen.findByRole("alert")).textContent).toMatch(/already used/);

  used = false;
  await userEvent.click(screen.getByRole("button", { name: "Change password" }));
  expect(await screen.findByRole("status")).toBeTruthy();
  expect(bodyOf("POST /auth/reset-password")).toEqual({
    token: "abc",
    password: "a different long password",
  });
});

const OFFER = { workspace_name: "Acme", email: ADA.email, role: "member" };

it("asks a visitor with an invitation to register with the invited address", async () => {
  window.location.hash = "#token=abc";
  const { Invitation } = await import("./invitation");
  routes["POST /auth/refresh"] = signedOut;
  routes["POST /invitations/preview"] = () => json(OFFER);
  render(<Invitation />);
  expect(await screen.findByText(/Join “Acme” as a member/)).toBeTruthy();
  expect(screen.getByLabelText("Email")).toHaveProperty("value", ADA.email);
  await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
  expect(screen.getByRole("heading", { name: "Sign in" })).toBeTruthy();
});

it("accepts an invitation and opens the workspace", async () => {
  window.location.hash = "#token=abc";
  const { Invitation } = await import("./invitation");
  routes["POST /invitations/preview"] = () => json(OFFER);
  routes["POST /invitations/accept"] = () => json({ id: "w1" });
  routes["GET /auth/me"] = () => json(ADA);
  render(<Invitation />);
  await userEvent.click(await screen.findByRole("button", { name: "Accept invitation" }));
  await vi.waitFor(() => expect(router.replace).toHaveBeenCalledWith("/workspaces/w1"));
});

it("will not accept an invitation for another address", async () => {
  window.location.hash = "#token=abc";
  const { Invitation } = await import("./invitation");
  routes["POST /invitations/preview"] = () => json({ ...OFFER, email: "bob@example.com" });
  render(<Invitation />);
  expect(await screen.findByRole("button", { name: "Sign out" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Accept invitation" })).toBeNull();
});

const member = (user_id: string, name: string, role: string) => ({
  user_id,
  name,
  email: `${name.toLowerCase()}@example.com`,
  role,
});

it("lets an owner invite, change roles and remove", async () => {
  const { Members } = await import("./members");
  routes["GET /w/members"] = () =>
    json([member("1", "Ada", "owner"), member("2", "Bob", "member")]);
  routes["GET /w/invitations"] = () => json([{ id: "i", email: "eve@x.com", role: "member" }]);
  routes["POST /w/invitations"] = () => json({}, 201);
  routes["PATCH /w/members/2"] = () => json({});
  routes["DELETE /w/members/2"] = noContent;
  routes["DELETE /w/invitations/i"] = noContent;
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<Members path="/w" user={ADA} />);

  await userEvent.selectOptions(await screen.findByLabelText("Role of Bob"), "admin");
  expect(bodyOf("PATCH /w/members/2")).toEqual({ role: "admin" });
  await userEvent.type(screen.getByLabelText("Invite by email"), "kim@example.com");
  await userEvent.click(screen.getByRole("button", { name: "Invite" }));
  expect(await screen.findByText("Invitation sent to kim@example.com.")).toBeTruthy();
  expect(bodyOf("POST /w/invitations")).toEqual({ email: "kim@example.com", role: "member" });
  await userEvent.click(screen.getByRole("button", { name: "Remove Bob" }));
  await userEvent.click(screen.getByRole("button", { name: "Withdraw invitation to eve@x.com" }));
  expect(sent.map(([key]) => key)).toEqual(
    expect.arrayContaining(["DELETE /w/members/2", "DELETE /w/invitations/i"]),
  );
});

it("offers a member nothing but leaving", async () => {
  const { Members } = await import("./members");
  routes["GET /w/members"] = () =>
    json([member("9", "Kim", "owner"), member("1", "Ada", "member")]);
  render(<Members path="/w" user={ADA} />);
  expect(await screen.findByRole("button", { name: "Leave" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Remove Kim" })).toBeNull();
  expect(screen.queryByLabelText("Invite by email")).toBeNull();
});

it("shares a restricted document with chosen members", async () => {
  const { DocumentAccess } = await import("./document-access");
  routes["GET /w/documents/d/access"] = () => json({ visibility: "workspace", user_ids: [] });
  routes["GET /w/members"] = () =>
    json([member("1", "Ada", "owner"), member("2", "Bob", "member")]);
  routes["PUT /w/documents/d/access"] = (body) => json(body);
  const onClose = vi.fn();
  render(<DocumentAccess workspacePath="/w" documentId="d" onClose={onClose} />);

  await userEvent.click(await screen.findByLabelText("Only chosen people"));
  expect(screen.queryByLabelText(/Ada/)).toBeNull(); // owners need no choosing
  await userEvent.click(screen.getByLabelText(/Bob/));
  await userEvent.click(screen.getByRole("button", { name: "Save access" }));
  await vi.waitFor(() => expect(onClose).toHaveBeenCalled());
  expect(bodyOf("PUT /w/documents/d/access")).toEqual({
    visibility: "restricted",
    user_ids: ["2"],
  });
});

it("uploads a restricted document as restricted from the start", async () => {
  const { UploadArea } = await import("./upload-area");
  routes["POST /w/documents?filename=a.txt&visibility=restricted"] = () => json({}, 201);
  const onUploaded = vi.fn();
  render(<UploadArea path="/w/documents" maxBytes={100} onUploaded={onUploaded} />);
  await userEvent.selectOptions(
    screen.getByLabelText(/New documents can be read by/),
    "restricted",
  );
  await userEvent.upload(screen.getByLabelText(/Add documents/), new File(["x"], "a.txt"));
  await vi.waitFor(() => expect(onUploaded).toHaveBeenCalled());
});
