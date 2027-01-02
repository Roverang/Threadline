# Architecture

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
  W --> G[Gemini API]
  A --> G
  W --> S[Drive, Slack, Notion]
  A --> S
```

## Decisions

**One public origin.** The browser calls `/api/*` on the frontend, and Next.js forwards it to the
backend. The session cookie is therefore first-party even when the two are hosted on different
domains, and the API needs no CORS policy.

**Short access tokens, rotating refresh sessions.** The access token is a 15-minute HS256 JWT held
only in page memory and bound to its sign-in session, which each request checks. The refresh secret is
an `HttpOnly`, `SameSite=Lax` cookie scoped to
`/api/v1/auth`; the database stores only its SHA-256 hash. Each refresh replaces the secret.
Presenting a replaced secret revokes the session, except within 10 seconds of the rotation, when
the API answers `409` so that a second tab can retry with the newer cookie. Sessions end 30 days
after sign-in regardless of activity. Ending a session also ends its access tokens, at the cost of
one lookup per request.

**Google accounts are never linked by email.** A password account may be unverified, so linking on
a matching address could let whoever registered it first keep access. The user is told to sign in
with their password instead.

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
delivered again. A run holds a PostgreSQL advisory lock for its document, so a duplicate waits
without using up an attempt, and the lock vanishes with the connection if the worker dies. As a
second safeguard each run stamps the document with a new `run_id`, and results are saved only while
that `run_id` is current: an outdated run cannot overwrite a newer one, and a deleted document stays
deleted. Attempts are counted when claiming, so
a file that crashes its worker is given up on after four tries.

**Duplicates are decided by content.** A file is refused if the uploader can already read a document
with the same SHA-256 hash in the workspace; a lock on the workspace settles simultaneous uploads.
Hidden documents and other workspaces are never considered, so a refusal reveals nothing.

**Access is a condition inside each query.** `access.readable` is part of the `WHERE` clause for
listing, downloads, search and answers, never a filter applied afterwards, so a hidden document
cannot affect results or counts. See [permissions.md](permissions.md).

**Deletion removes the file first.** If storage fails, the document stays listed and deletion can be
repeated, rather than leaving an unseen copy behind.

**Passages end at natural boundaries.** Text is cut into passages of up to 1,500 characters that
overlap by up to 200, preferably between paragraphs, then lines, sentences and words. No passage
crosses a PDF page, so each has one page number, and Markdown passages restart at headings. Starting
afresh there also keeps later passages identical when an earlier section is edited.

**Only new text is embedded.** Each passage stores the SHA-256 of its text. Before calling Gemini,
indexing copies the vector of any identical passage in the same workspace, never from another one.
Passages are saved in batches of 16, so an interrupted run resumes where it stopped. Runs that make
progress do not count towards the attempt limit, because a long document may hit the rate limit many
times. When Gemini says how long to wait, the retry waits that long.

**Vectors are only compared within one model.** Every passage records its provider, model and
dimensions, and search filters on them. The column has no fixed length, so dimensions are
configurable. `app.reindex` embeds documents again after a change and adds the matching index.

**Search filters by workspace inside the query.** PostgreSQL chooses between an exact scan of the
workspace's passages and an approximate HNSW index over all passages. The index knows nothing of
workspaces, so pgvector's iterative scan keeps reading until enough passages pass the filter. Only
documents in the `ready` state are searched. Queries are sent as POST bodies, since URLs end up in
logs.

**Answers are drafted by a model and checked by code.** `answers.py` runs these steps:

1. Search with the question, and for a follow-up also with the question before it.
2. Drop passages below a similarity threshold. If none is left, reply that the evidence is
   insufficient without calling the model. The threshold is lenient, because similarity alone cannot
   tell "parental leave" from "annual leave"; the model makes that call.
3. Fit the best passages and the latest turns into a token budget, estimated from byte length.
4. Ask for JSON: statements, each with source numbers and verbatim quotes.
5. Look up every quote in the passage it names, ignoring case, spacing and punctuation. Citations
   that fail are removed, statements left without one are dropped, and the user is told.

File names, pages and quotes shown to users come from the database, not from the model.

**Documents are untrusted input to the model.** Passages travel as JSON string values in the user
message, so they cannot close their field and pose as instructions; the rules are in the system
instruction. The defences that do not depend on the model's obedience matter more: it is given no
tools, sees only passages the asker may read, and its output is checked as above and rendered as
plain text. Conversation history comes from the browser and is treated as context, never as evidence.

**Original files are served as attachments.** The download route sends `nosniff` and a fixed media
type, never HTML. Browser tabs cannot send an access token, so the frontend fetches the file and
opens it from memory, with `#page=N` for PDFs.

**Limits fail closed.** Questions and searches are counted per user in fixed Redis windows by one Lua
script. If Redis cannot be reached the request is refused, because the provider is metered. Waiting
users get up to three attempts within 40 seconds; the Next.js proxy allows 60.

**The demonstration is closed by default.** With `DEMO_MODE`, a guard on every router refuses any route
missing from an allow-list, before authentication or reading a body, and a test walks all routes to
prove it. Visitors get a 15-minute token for a shared member account from the refresh endpoint, and
no session is stored. Addresses are counted by an HMAC of the network (/64 for IPv6), so none are
kept.

**A connector only describes its source.** Each implements `app.connectors.base.Connector`:
authorize, refresh, revoke, what can be chosen, and the complete list of documents with their
readers. One engine, `app.sync`, does the storing, diffing, deleting, retrying and locking, so
another source is one module and a registry entry.

**Synchronization lists everything and fetches what changed.** Change feeds do not reliably report
permissions inherited from folders or channel membership, and a missed revocation leaks. Listing
metadata on each run is simpler and self-correcting, at a cost that grows with the selection.

**Imported access comes only from the source.** Readers are rows of `document_principals`,
matched in the same query as every other access rule. One document is kept per connection, so one
member's view of a file can never widen another's; search shows identical passages once.

## Data model

| Table | Purpose |
| --- | --- |
| `users` | Lowercase unique email; `password_hash` is null for Google-only users |
| `email_tokens` | Hashes of single-use verification and reset links |
| `oauth_accounts` | Maps a provider's subject id to a user |
| `auth_sessions` | One signed-in browser: current and previous secret hash, expiry, revocation |
| `workspaces` | Tenant |
| `memberships` | User's role in a workspace: `owner`, `admin` or `member` |
| `invitations` | Pending offers of membership to an address |
| `documents` | Upload metadata, content hash, visibility, processing state and extracted text |
| `document_grants` | Members a restricted document is shared with |
| `chunks` | Passage text, page and offset, content hash, embedding and the model that made it |
| `connections` | A member's authorization of a source: encrypted tokens, selection, sync state |
| `document_principals` | Who the source lets read an imported document |
