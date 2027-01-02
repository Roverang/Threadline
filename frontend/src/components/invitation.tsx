"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { AuthForm } from "@/components/auth-form";
import { Notice } from "@/components/notice";
import { useHashToken } from "@/lib/hash-token";
import {
  api,
  errorMessage,
  refreshUser,
  restoreSession,
  signOut,
  useSession,
} from "@/lib/session";

type Preview = { workspace_name: string; email: string; role: "admin" | "member" };

const TITLE = "Workspace invitation";

export function Invitation() {
  const session = useSession();
  const token = useHashToken();
  const router = useRouter();
  const [preview, setPreview] = useState<Preview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [mode, setMode] = useState<"login" | "register">("register");
  const [busy, setBusy] = useState(false);

  useEffect(() => void restoreSession(), []);
  useEffect(() => {
    if (!token) return;
    api<Preview>("/invitations/preview", { method: "POST", body: JSON.stringify({ token }) }).then(
      setPreview,
      (cause) => setError(errorMessage(cause)),
    );
  }, [token]);

  async function accept() {
    setError(null);
    setBusy(true);
    try {
      const joined = await api<{ id: string }>("/invitations/accept", {
        method: "POST",
        body: JSON.stringify({ token }),
      });
      await refreshUser(); // accepting also confirms the address
      router.replace(`/workspaces/${joined.id}`);
    } catch (cause) {
      setError(errorMessage(cause));
      setBusy(false);
    }
  }

  const problem = error && (
    <p role="alert" className="text-danger">
      {error}
    </p>
  );

  if (!preview || session.status === "loading") {
    return (
      <Notice title={TITLE}>
        {problem ?? (
          <p role="status" className="text-muted">
            {token === null ? "This link is incomplete." : "Opening the invitation…"}
          </p>
        )}
        <Link className="link" href="/">
          Go to Threadline
        </Link>
      </Notice>
    );
  }

  const offer = `Join “${preview.workspace_name}” as ${preview.role === "admin" ? "an admin" : "a member"}.`;

  if (session.status !== "signed-in") {
    return (
      <AuthForm
        mode={mode}
        email={preview.email}
        notice={`${offer} Use the address the invitation was sent to.`}
        onSwitch={() => setMode(mode === "login" ? "register" : "login")}
      />
    );
  }

  return (
    <Notice title={TITLE}>
      {problem}
      <p>{offer}</p>
      {session.user.email === preview.email ? (
        <button className="button" disabled={busy} onClick={() => void accept()}>
          Accept invitation
        </button>
      ) : (
        <>
          <p>
            It was sent to <strong className="break-all">{preview.email}</strong>, and you are
            signed in as <strong className="break-all">{session.user.email}</strong>.
          </p>
          <button
            className="button-secondary"
            onClick={() => signOut().catch((cause) => setError(errorMessage(cause)))}
          >
            Sign out
          </button>
        </>
      )}
    </Notice>
  );
}
