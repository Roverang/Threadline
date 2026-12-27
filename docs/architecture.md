# Architecture

Sections marked **Planned** describe intent, not existing code.

## System

```mermaid
flowchart LR
  B[Browser] --> N[Next.js on Vercel]
  N -->|/api/* rewrite| A[FastAPI]
  A --> P[(PostgreSQL)]
  A -.-> R[(Redis)]
  R -.-> W[Celery worker]
  W -.-> P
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

## Data model

| Table | Purpose |
| --- | --- |
| `users` | Lowercase unique email; `password_hash` is null for Google-only users |
| `oauth_accounts` | Maps a provider's subject id to a user |
| `auth_sessions` | One signed-in browser: current and previous secret hash, expiry, revocation |
| `workspaces` | Tenant |
| `memberships` | User's role in a workspace: `owner`, `admin` or `member` |

## Planned

- **P02 Ingestion.** `documents` rows move through queued, processing, ready and failed. The API
  stores the upload and enqueues a Celery task; tasks are idempotent so a redelivery is harmless.
- **P03 Search.** `chunks` hold text, position and a pgvector embedding. A content hash per chunk
  avoids embedding unchanged text again. The embedding provider is not chosen yet.
- **P04 Answers.** Retrieved chunks are passed to a language model, and citations are checked
  against the chunks that were actually supplied.
- **P05 Permissions.** Document access is filtered inside the search query, never after it, so
  hidden documents cannot affect results. PostgreSQL row-level security is under consideration as
  a second layer. Member invitations and role enforcement land here.
- **P06 Connectors.** Each keeps a sync cursor, and carries source permissions into P05's model.
