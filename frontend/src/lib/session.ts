/**
 * Client-side session. The access token lives only in memory; the long-lived refresh secret
 * is an httpOnly cookie that scripts cannot read, so a page load begins with a refresh.
 */
import { useSyncExternalStore } from "react";

export type User = { id: string; email: string; name: string; email_verified: boolean };

export type Session =
  | { status: "loading" | "signed-out" | "unreachable" }
  | { status: "signed-in"; user: User; demo: boolean };

type AuthResponse = { access_token: string; user: User; demo?: boolean };

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

const UNREACHABLE = "Threadline can't reach its server. Try again in a moment.";
const LOADING: Session = { status: "loading" };
const REFRESH_ATTEMPTS = 3;

let session: Session = LOADING;
let accessToken: string | null = null;
let refreshing: Promise<void> | null = null;
const listeners = new Set<() => void>();

function setSession(next: Session) {
  session = next;
  listeners.forEach((listener) => listener());
}

function signedIn(body: AuthResponse) {
  accessToken = body.access_token;
  setSession({ status: "signed-in", user: body.user, demo: body.demo ?? false });
}

function signedOut() {
  accessToken = null;
  setSession({ status: "signed-out" });
}

async function send(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  if (typeof init.body === "string") headers.set("Content-Type", "application/json");
  if (accessToken) headers.set("Authorization", `Bearer ${accessToken}`);
  try {
    return await fetch(`/api/v1${path}`, { ...init, headers });
  } catch {
    throw new ApiError(0, UNREACHABLE);
  }
}

async function toError(response: Response): Promise<ApiError> {
  const detail = await response
    .json()
    .then((body) => body.detail)
    .catch(() => null);
  if (typeof detail === "string") return new ApiError(response.status, detail);
  if (Array.isArray(detail) && detail[0]?.msg) {
    const field = String(detail[0].loc?.at(-1) ?? "Input");
    return new ApiError(response.status, `${field}: ${detail[0].msg}`);
  }
  return new ApiError(response.status, response.status >= 500 ? UNREACHABLE : "Request failed.");
}

async function refresh(): Promise<void> {
  for (let attempt = 1; ; attempt++) {
    const response = await send("/auth/refresh", { method: "POST" });
    if (response.ok) return signedIn(await response.json());
    if (response.status === 401) return signedOut();
    // 409: another tab refreshed first, and the browser now holds its newer cookie.
    if (response.status !== 409 || attempt === REFRESH_ATTEMPTS) throw await toError(response);
    await new Promise((resolve) => setTimeout(resolve, 150 * attempt));
  }
}

/** Concurrent callers share one request; parallel refreshes would invalidate each other. */
function refreshOnce(): Promise<void> {
  refreshing ??= refresh().finally(() => {
    refreshing = null;
  });
  return refreshing;
}

export async function restoreSession(): Promise<void> {
  if (session.status === "signed-in") return;
  setSession(LOADING);
  try {
    await refreshOnce();
  } catch {
    setSession({ status: "unreachable" });
  }
}

export function errorMessage(cause: unknown): string {
  return cause instanceof Error ? cause.message : "Something went wrong.";
}

async function request(path: string, init?: RequestInit): Promise<Response> {
  let response = await send(path, init);
  if (response.status === 401) {
    await refreshOnce();
    if (accessToken) response = await send(path, init);
  }
  if (!response.ok) throw await toError(response);
  return response;
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await request(path, init);
  return response.status === 204 ? (undefined as T) : response.json();
}

export async function apiBlob(path: string): Promise<Blob> {
  return (await request(path)).blob();
}

async function authenticate(path: string, body: object): Promise<void> {
  const response = await send(path, { method: "POST", body: JSON.stringify(body) });
  if (!response.ok) throw await toError(response);
  signedIn(await response.json());
}

export const signIn = (body: { email: string; password: string }) =>
  authenticate("/auth/login", body);

export const signUp = (body: { name: string; email: string; password: string }) =>
  authenticate("/auth/register", body);

export async function signOut(): Promise<void> {
  const response = await send("/auth/logout", { method: "POST" });
  if (!response.ok) throw await toError(response);
  signedOut();
}

/** Forget the session here, after the server has ended it. */
export function endSession(): void {
  signedOut();
}

/** Read the account again, after something about it changed. */
export async function refreshUser(): Promise<void> {
  const user = await api<User>("/auth/me");
  if (session.status === "signed-in") setSession({ ...session, user });
}

export async function signOutEverywhere(): Promise<void> {
  await api("/auth/logout-all", { method: "POST" });
  signedOut();
}

export function useSession(): Session {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => session,
    () => LOADING,
  );
}

/** Whether this is the public demonstration, where nothing can be changed. */
export function useDemo(): boolean {
  const current = useSession();
  return current.status === "signed-in" && current.demo;
}
