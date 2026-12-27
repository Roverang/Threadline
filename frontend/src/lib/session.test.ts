import { beforeEach, describe, expect, it, vi } from "vitest";

const USER = { id: "1", email: "ada@example.com", name: "Ada" };
const json = (body: unknown, status = 200) => Response.json(body as object, { status });
const auth = (token = "token-1") => json({ access_token: token, user: USER });

let session: typeof import("./session");
const fetchMock = vi.fn<typeof fetch>();

const paths = () => fetchMock.mock.calls.map(([url]) => url);
const sentToken = (call: number) =>
  new Headers(fetchMock.mock.calls[call][1]?.headers).get("Authorization");

beforeEach(async () => {
  vi.resetModules(); // the session is module state
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
  session = await import("./session");
});

describe("api", () => {
  it("sends the access token after sign-in", async () => {
    fetchMock.mockResolvedValueOnce(auth()).mockResolvedValueOnce(json([]));
    await session.signIn({ email: USER.email, password: "x" });
    await session.api("/workspaces");
    expect(sentToken(1)).toBe("Bearer token-1");
  });

  it("refreshes once for concurrent 401s, then retries each request", async () => {
    let current = "expired";
    fetchMock.mockImplementation(async (url, init) => {
      if (url === "/api/v1/auth/refresh") {
        current = "fresh";
        return auth("fresh");
      }
      const token = new Headers(init?.headers).get("Authorization");
      return token === `Bearer ${current}` ? json("ok") : json({ detail: "no" }, 401);
    });
    await expect(Promise.all([session.api("/a"), session.api("/b")])).resolves.toEqual([
      "ok",
      "ok",
    ]);
    expect(paths().filter((path) => path === "/api/v1/auth/refresh")).toHaveLength(1);
  });

  it("does not retry forever when the session is gone", async () => {
    fetchMock.mockImplementation(async () => json({ detail: "Session expired" }, 401));
    await expect(session.api("/workspaces")).rejects.toMatchObject({ status: 401 });
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("retries a refresh that lost a race with another tab", async () => {
    fetchMock
      .mockResolvedValueOnce(json({ detail: "expired" }, 401))
      .mockResolvedValueOnce(json({ detail: "retry" }, 409))
      .mockResolvedValueOnce(auth("fresh"))
      .mockResolvedValueOnce(json("ok"));
    await expect(session.api("/workspaces")).resolves.toBe("ok");
    expect(sentToken(3)).toBe("Bearer fresh");
  });

  it("turns validation errors and network failures into messages", async () => {
    fetchMock.mockResolvedValueOnce(json({ detail: [{ loc: ["body", "name"], msg: "Required" }] }, 422));
    await expect(session.api("/x")).rejects.toThrow("name: Required");
    fetchMock.mockRejectedValueOnce(new TypeError("offline"));
    await expect(session.api("/x")).rejects.toThrow(/can't reach/);
  });
});
