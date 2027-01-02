"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";
import { api, errorMessage, type User } from "@/lib/session";

type Role = "owner" | "admin" | "member";
export type Member = { user_id: string; name: string; email: string; role: Role };
type Invitation = { id: string; email: string; role: Role };

export function Members({ path, user }: { path: string; user: User }) {
  const router = useRouter();
  const [members, setMembers] = useState<Member[] | null>(null);
  const [invitations, setInvitations] = useState<Invitation[]>([]);
  const [version, setVersion] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const mine = members?.find((member) => member.user_id === user.id)?.role;
  const manages = mine === "owner" || mine === "admin";

  useEffect(() => {
    api<Member[]>(`${path}/members`).then(setMembers, (cause) => setError(errorMessage(cause)));
  }, [path, version]);
  useEffect(() => {
    if (!manages) return;
    api<Invitation[]>(`${path}/invitations`).then(setInvitations, (cause) =>
      setError(errorMessage(cause)),
    );
  }, [path, version, manages]);

  async function act(action: () => Promise<unknown>) {
    setError(null);
    setMessage(null);
    try {
      await action();
    } catch (cause) {
      setError(errorMessage(cause));
      return false;
    } finally {
      setVersion((current) => current + 1);
    }
    return true;
  }

  async function invite(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = new FormData(form);
    const email = String(values.get("email"));
    const body = JSON.stringify({ email, role: values.get("role") ?? "member" });
    if (await act(() => api(`${path}/invitations`, { method: "POST", body }))) {
      setMessage(`Invitation sent to ${email}.`);
      form.reset();
    }
  }

  async function remove(member: Member) {
    const leaving = member.user_id === user.id;
    const question = leaving
      ? "Leave this workspace? You will lose access to its documents."
      : `Remove ${member.name}? They will lose access to its documents.`;
    if (!window.confirm(question)) return;
    const removed = await act(() =>
      api(`${path}/members/${member.user_id}`, { method: "DELETE" }),
    );
    if (removed && leaving) router.replace("/");
  }

  const changeRole = (member: Member, role: string) =>
    act(() =>
      api(`${path}/members/${member.user_id}`, {
        method: "PATCH",
        body: JSON.stringify({ role }),
      }),
    );

  return (
    <section className="grid gap-4" aria-labelledby="members-heading">
      <h2 id="members-heading" className="text-lg font-semibold">
        Members
      </h2>
      {error && (
        <p role="alert" className="text-danger">
          {error}
        </p>
      )}
      {message && <p role="status">{message}</p>}
      {!members && !error && (
        <p role="status" className="text-muted">
          Loading members…
        </p>
      )}
      {members && (
        <ul className="thread grid gap-4">
          {members.map((member) => (
            <li key={member.user_id} className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
              <div className="min-w-0 flex-1 basis-60">
                <p className="break-words font-medium">{member.name}</p>
                <p className="break-all text-sm text-muted">{member.email}</p>
              </div>
              {mine === "owner" ? (
                <select
                  className="input !w-auto"
                  aria-label={`Role of ${member.name}`}
                  value={member.role}
                  onChange={(event) => void changeRole(member, event.target.value)}
                >
                  <option value="owner">owner</option>
                  <option value="admin">admin</option>
                  <option value="member">member</option>
                </select>
              ) : (
                <span className="text-sm text-muted">{member.role}</span>
              )}
              {member.user_id === user.id ? (
                <button className="link" onClick={() => void remove(member)}>
                  Leave
                </button>
              ) : (
                (mine === "owner" || (mine === "admin" && member.role === "member")) && (
                  <button
                    className="link"
                    aria-label={`Remove ${member.name}`}
                    onClick={() => void remove(member)}
                  >
                    Remove
                  </button>
                )
              )}
            </li>
          ))}
        </ul>
      )}
      {manages && (
        <>
          <form onSubmit={invite} className="flex flex-wrap items-end gap-3">
            <label className="grid min-w-48 flex-1 gap-1">
              Invite by email
              <input className="input" name="email" type="email" required />
            </label>
            {mine === "owner" && (
              <label className="grid gap-1">
                Role
                <select className="input" name="role" defaultValue="member">
                  <option value="member">member</option>
                  <option value="admin">admin</option>
                </select>
              </label>
            )}
            <button className="button">Invite</button>
          </form>
          {invitations.length > 0 && (
            <ul className="grid gap-2" aria-label="Pending invitations">
              {invitations.map((invitation) => (
                <li key={invitation.id} className="flex items-baseline justify-between gap-4">
                  <span className="min-w-0 break-all">
                    {invitation.email}{" "}
                    <span className="text-sm text-muted">invited as {invitation.role}</span>
                  </span>
                  {(mine === "owner" || invitation.role === "member") && (
                    <button
                      className="link"
                      aria-label={`Withdraw invitation to ${invitation.email}`}
                      onClick={() =>
                        void act(() =>
                          api(`${path}/invitations/${invitation.id}`, { method: "DELETE" }),
                        )
                      }
                    >
                      Withdraw
                    </button>
                  )}
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </section>
  );
}
