# Architecture

Sections marked **Planned** describe intent, not existing code.

## System

```mermaid
flowchart LR
  B[Browser] --> N[Next.js on Vercel]
  N -->|/api/* rewrite| A[FastAPI]
  A --> P[(PostgreSQL)]
  A --> F[(File storage)]
  A --> R[(Redis)]
  R --> W[Celery worker]
  W --> P
  W --> F
  W -.-> S[Drive, Slack, Notion]
```

Solid lines exist today. Dotted lines are planned.

## Decisions

**One public origin.** The browser calls `/api/*` on the frontend, and Next.js forwards it to the
backend. The session cookie is therefore first-party even when the two are hosted on different
domains, and the API needs no CORS policy.

**Short access tokens, rotating refresh sessions.** The access token is a 15-minute HS256 JWT held
only in page memory. The refresh secret is an `HttpOnly`, `SameSite=Lax` cookie scoped to
`/api/v1/auth`; the database stores only its SHA-256 hash. Each refresh replaces the secret.
Presenting a replaced secret revokes the session, except within 10 seconds of the rotation, when
the API answers `409` so that a second tab can retry with the newer cookie. Sessions end 30 days
after sign-in regardless of activity. Signing out does not cancel an access token already issued;
it lapses within 15 minutes.

**Google accounts are never linked by email.** Threadline does not verify the email of a password
account, so linking on a matching address would let whoever registered it first keep access. The
user is told to sign in with their password instead.

**The workspace is the tenant boundary.** Every tenant-owned table will carry `workspace_id`.
Routes below `/workspaces/{workspace_id}` depend on `current_membership`, which answers `404` for
both unknown and foreign workspaces.

**Synchronous SQLAlchemy.** FastAPI runs these endpoints in a thread pool, and Celery workers can
later share the same database code without a second, async implementation.

**Uploads are raw request bodies.** A multipart form is written to disk in full before the endpoint
runs. Streaming the body lets the membership check come first and stops reading at the size limit.
The file name travels as a query parameter, is used only for display, and never forms part of a
path: storage keys are `{workspace_id}/{document_id}`.

**PostgreSQL holds the processing state; Celery only delivers work.** There is no result backend.

```mermaid
stateDiagram-v2
  [*] --> queued
  queued --> processing: worker claims it
  processing --> ready
  processing --> queued: temporary failure
  processing --> failed: unreadable, or 4 attempts used
  failed --> queued: user retries
```

**Tasks may run more than once.** They are acknowledged after the work, so a killed worker's task is
delivered again. Each run claims the document under a row lock and stamps it with a new `run_id`; a
result is saved only if that `run_id` is still current, so an outdated or duplicate run cannot
overwrite a newer one, and a deleted document stays deleted. Attempts are counted when claiming, so
a file that crashes its worker is given up on after four tries.

**Duplicates are decided by content.** A unique constraint on workspace and SHA-256 hash settles
simultaneous uploads. The same file may exist in different workspaces, and neither learns of it.

**Deletion removes the file first.** If storage fails, the document stays listed and deletion can be
repeated, rather than leaving an unseen copy behind.

## Data model

| Table | Purpose |
| --- | --- |
| `users` | Lowercase unique email; `password_hash` is null for Google-only users |
| `oauth_accounts` | Maps a provider's subject id to a user |
| `auth_sessions` | One signed-in browser: current and previous secret hash, expiry, revocation |
| `workspaces` | Tenant |
| `memberships` | User's role in a workspace: `owner`, `admin` or `member` |
| `documents` | Upload metadata, content hash, processing state and extracted text |

## Planned

- **P03 Search.** Processing gains chunking and embedding steps. `chunks` hold text, position and a pgvector embedding. A content hash per chunk
  avoids embedding unchanged text again. The embedding provider is not chosen yet.
- **P04 Answers.** Retrieved chunks are passed to a language model, and citations are checked
  against the chunks that were actually supplied.
- **P05 Permissions.** Document access is filtered inside the search query, never after it, so
  hidden documents cannot affect results. PostgreSQL row-level security is under consideration as
  a second layer. Member invitations and role enforcement land here.
- **P06 Connectors.** Each keeps a sync cursor, and carries source permissions into P05's model.
