# Permissions and account security

## Who can do what

A **workspace** is a tenant. Nothing crosses from one to another: every tenant-owned row carries
`workspace_id`, and every route below `/workspaces/{workspace_id}` first checks membership. An
outsider gets `404`, the same answer as for a workspace that does not exist.

| Action | Owner | Admin | Member |
| --- | :-: | :-: | :-: |
| Upload, search, ask | ✓ | ✓ | ✓ |
| Read documents shared with the workspace | ✓ | ✓ | ✓ |
| Read any restricted document | ✓ | ✓ | only if uploader or chosen |
| Delete a document, decide who reads it | any | any | own uploads |
| Retry a failed document they can read | ✓ | ✓ | ✓ |
| See the member list, including addresses | ✓ | ✓ | ✓ |
| Invite and withdraw members | ✓ | ✓ | |
| Invite and withdraw admins | ✓ | | |
| Change roles, including making an owner | ✓ | | |
| Remove a member | anyone | members only | |
| Leave | unless last owner | ✓ | ✓ |

A workspace always keeps an owner. Membership changes lock the workspace and read roles again,
so two owners who step down at the same moment cannot both succeed.

## Documents

A document is shared with the **workspace** (the default) or **restricted**. A restricted one is
readable by its uploader, by members chosen by name, and by owners and admins. Admins are not
excluded because they control membership and access: a restriction against them could be lifted
by them, so it would promise something it cannot deliver. Visibility can be set with the upload,
so that a confidential file is never visible to everyone, even briefly.

### Where it is enforced

The rule is one SQL condition, `access.readable`, placed in the `WHERE` clause of each query:

| Path | Effect on a document you may not read |
| --- | --- |
| Listing | Not listed and not counted |
| Status, download, retry, delete, sharing | `404`, as if it did not exist |
| Semantic search | Never selected, so it affects no result, ranking or excerpt |
| Answers | Its passages are never sent to the model, so it cannot be quoted or cited |
| Duplicate upload | Not mentioned: your copy is accepted as a separate document |

Because the condition is evaluated when the query runs, removal from a workspace during a slow
request takes effect at once. Two steps take long enough to need a second check:

- **Answers.** Writing one takes seconds. Before returning it, every passage the model saw is
  checked again; if any is no longer readable, the whole answer is discarded with `409`.
- **Uploads.** Membership is checked again after the file has been received and stored.

Removing a member deletes the grants to them, withdraws invitations they sent, and detaches them
from their uploads, which stay in the workspace. Inviting them back restores none of it.

## Invitations

An invitation is for one address and one role, lasts seven days, and works once. Inviting the
same address again replaces it. It is accepted by a signed-in account with exactly that address,
and holding the link confirms the address. It lapses if its sender loses the right to send it.

The link is sent only by email and never returned to the sender. Otherwise a sender could
register someone else's address and "confirm" it with their own invitation.

## Accounts

**Email verification.** A new password account can sign in but can use no workspace until its
address is confirmed. The link works once, for 24 hours, and only while signed in to that same
account, so that someone who registers your address gains nothing if you click. Google accounts
arrive verified.

**Password reset.** The link works once, for one hour. Using it ends every session and confirms
the address, which also takes back an address that someone else registered. The answer to a
reset request is the same whether or not the account exists, and the email is sent after it.

Emailed secrets are 256 random bits in the URL fragment, which browsers send to no server. The
database keeps only their SHA-256 hashes.

**Sessions.** The access token is a 15-minute JWT held in page memory and bound to its sign-in
session, which is checked on every request. Signing out, signing out everywhere, a password
reset and detected reuse of a refresh secret therefore take effect immediately. The refresh
secret is an `HttpOnly`, `SameSite=Lax`, `Secure` cookie limited to `/api/v1/auth`, rotated on
each use. A session ends 30 days after sign-in; there is no shorter idle timeout.

**Rate limits.** Counted in Redis in fixed windows, and refused if Redis is unavailable.

| What | Limit |
| --- | --- |
| Sign-in attempts to one account from one network | 10 per 15 minutes |
| Sign-in attempts from one network | 100 per 15 minutes |
| Sign-in attempts to one account from all networks | 100 per hour |
| Registrations from one network | 20 per hour |
| Reset requests | 3 per account and 20 per network, per hour |
| Verification emails | 3 per account per hour |
| Invitations | 30 per sender per hour |

The first four are configurable. A network is an IPv4 address or an IPv6 `/64`, stored only as
a keyed hash.

## Before letting real users in

- `DEMO_MODE=false`, with a database of its own, never the demonstration's.
- `PUBLIC_URL` on https, which also makes cookies `Secure`.
- `EMAIL_BACKEND=smtp` and working SMTP settings. The console backend, which logs links, is
  refused on https.
- `TASKS_EAGER=false` with Redis. Eager mode counts rate limits per process only.
- `CLIENT_IP_HEADER` set to a header your platform overwrites. Without it, everyone behind the
  frontend's proxy may count as one network and share its limits.
- A `JWT_SECRET` used nowhere else. Changing it signs everyone out of their access tokens.

## Limitations

- Owners and admins can read everything in their workspace.
- Withdrawing access cannot recall what was already read, downloaded or shown in an open page.
- Registration says when an address already has an account, and a reset request for a known
  address does slightly more work. Both reveal which addresses are registered, within limits.
- Someone spreading guesses over many networks can use up an account's hourly allowance and so
  delay its owner's sign-in. A password reset does not clear the counter.
- Identical text already embedded in the workspace is not embedded again, including text from
  restricted documents. A member who uploads a guess could in principle notice that it was
  processed faster. No content is returned.
- In large workspaces the approximate vector index may find fewer passages for a member who can
  read only a small share of them. This affects completeness, not secrecy.
- There is no audit log, and access is not additionally enforced by PostgreSQL row-level
  security. RLS would need a separate database role and per-request session settings.
- Accounts and workspaces cannot be deleted through the application.
