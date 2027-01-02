"use client";

import { useRouter } from "next/navigation";
import { useEffect, type ReactNode } from "react";
import { UnverifiedNotice } from "@/components/verify-email";
import { restoreSession, useSession, type User } from "@/lib/session";

function Notice({ children }: { children: ReactNode }) {
  return <main className="grid min-h-dvh place-content-center gap-4 p-6 text-center">{children}</main>;
}

function Pending({ children }: { children: string }) {
  return (
    <Notice>
      <p role="status" className="text-muted">
        {children}
      </p>
    </Notice>
  );
}

function Unreachable() {
  return (
    <Notice>
      <p role="alert">Threadline can&apos;t reach its server.</p>
      <button className="button" onClick={() => void restoreSession()}>
        Try again
      </button>
    </Notice>
  );
}

/** Renders children for signed-in users and sends everyone else to the login page. */
export function SignedIn({ children }: { children: (user: User) => ReactNode }) {
  const session = useSession();
  const router = useRouter();

  useEffect(() => void restoreSession(), []);
  useEffect(() => {
    if (session.status === "signed-out") router.replace("/login");
  }, [session.status, router]);

  if (session.status === "signed-in") {
    if (session.user.email_verified === false) return <UnverifiedNotice user={session.user} />;
    return children(session.user);
  }
  if (session.status === "unreachable") return <Unreachable />;
  return <Pending>Opening Threadline…</Pending>;
}

/** Renders children for visitors and sends signed-in users to their workspaces. */
export function SignedOut({ children }: { children: ReactNode }) {
  const session = useSession();
  const router = useRouter();

  useEffect(() => void restoreSession(), []);
  useEffect(() => {
    if (session.status === "signed-in") router.replace("/");
  }, [session.status, router]);

  if (session.status === "signed-out") return children;
  if (session.status === "unreachable") return <Unreachable />;
  return <Pending>Opening Threadline…</Pending>;
}
