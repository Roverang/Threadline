# Threadline

Threadline is an enterprise knowledge platform in progress. The goal is to let a team ask questions
in natural language across its connected documents and get answers that cite their sources.

**[Try the live demo](https://threadline-workspace.vercel.app)**, a read-only version with sample
documents from a fictional company. No account is needed.

**Current state: Phase 6.** You can create an account and workspaces, invite others, upload
documents and choose who reads them, search by meaning, and ask questions. Answers cite the
document, and for PDFs the page, they came from, and never use a document the asker cannot read.
Google Drive,
Slack and Notion connectors are built, but **tested only against stand-ins, not the real
services**. The live demo still runs the read-only Phase 4 version.

## Status

| Phase | Scope | State |
| --- | --- | --- |
| P01 | Scaffolding, database, authentication, workspaces | Done |
| P02 | Document ingestion and background processing | Done |
| P03 | Embeddings, vector indexing, semantic search | Done |
| P04 | RAG answers with source citations | Done |
| P05 | Authorization and account security | Done |
| P06 | Google Drive, Slack and Notion connectors | Built; live verification pending |
| P07 | Testing, reliability, performance | Not started |
| P08 | UI polish, deployment, documentation | Not started |

What works:

- Email and password accounts (Argon2id), 15-minute JWTs, and rotating refresh sessions with
  reuse detection
- Email verification, password reset, sign-out everywhere and limits on sign-in attempts
- Workspace invitations, roles and member management
- Documents shared with the workspace or restricted to chosen members, enforced in listing,
  downloads, search and answers. See [docs/permissions.md](docs/permissions.md).
- Import from Google Drive, Slack and Notion, keeping their permissions, with scheduled and manual
  synchronization. Off until credentials are configured. See [docs/connectors.md](docs/connectors.md).
- Google sign-in, off until credentials are configured. It is tested against a stub of Google's
  endpoints, not yet against Google itself.
- Workspaces with a membership check on every workspace route
- PDF, DOCX, Markdown and plain text uploads up to 25 MB, checked by content as well as extension.
  Identical files are rejected within a workspace.
- Text extraction in a Celery worker, with automatic retries, recovery from killed workers, and a
  manual retry for failed documents
- Semantic search within a workspace: overlapping passages, Gemini embeddings, and cosine similarity
  in pgvector. Results show the document, the page for PDFs, and an excerpt. Text the workspace has
  already embedded is not sent again.
- Answers written by Gemini from the workspace's documents only. Each statement must quote a source,
  and any whose quote is not really there is dropped. If nothing relevant is found, it says so.
- Follow-up questions, and citations that open the original document at the cited page
- Limits on questions and searches per user, counted in Redis
- File storage on local disk or in an S3-compatible bucket. The S3 code is tested against
  botocore's stub, not yet against a real bucket.

Known gaps:

- Automated tests use stand-ins for Gemini. The real models were checked by hand with small samples
  (`scripts/check_gemini.py` and `scripts/check_answers.py`), which is not a measure of quality on
  large collections. Run both after changing a model.
- A citation proves that the quoted text is in the document, not that the statement follows from it.
  Prompt injection is contained, not ruled out: a hostile document could still mislead an answer.
- Conversations are not stored; they end when the page is closed.
- Search always returns the closest passages, even when none is relevant, and it has no keyword
  matching for exact terms such as part numbers.
- Email sending over SMTP is tested only against a stand-in, not a real mail server.
- Owners and admins can read every uploaded document in their workspace. There is no audit log. Other
  limits of the permission model are listed in [docs/permissions.md](docs/permissions.md).
- Scanned PDFs are not read (no OCR), and DOCX headers, footers and footnotes are left out.
- A document whose task is lost stays queued until someone presses Retry, offered after 15 minutes.
- Only the read-only demonstration is deployed. It runs on free plans: Gemini allows few requests per
  minute, so several visitors asking at once may be told to try again.

## Stack

Next.js 16 and TypeScript, FastAPI on Python 3.12, PostgreSQL 17 with pgvector, Celery with
Redis, and the Gemini API for embeddings and answers.

See [docs/architecture.md](docs/architecture.md) for the design and the reasons behind it.

## Run it locally

You need Python 3.12+, Node.js 22.13+ and Docker. Commands are for PowerShell.

**Database**, which must have the pgvector extension (port 5433, so it does not clash with a local PostgreSQL):

```powershell
docker compose up -d db
```

**API**, at http://localhost:8000/api/docs:

```powershell
cd backend
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.lock -e ".[dev]"
Copy-Item .env.example .env    # then set JWT_SECRET; the file says how
.venv\Scripts\alembic upgrade head
.venv\Scripts\uvicorn app.main:app --reload
```

**Email.** With the default `EMAIL_BACKEND=console`, nothing is sent: the API's terminal prints
each message, so open the verification or invitation link from there. A new account can do nothing
until its address is confirmed. Accounts from before Phase 5 confirm theirs at their next visit.

**Embeddings.** `.env.example` sets `EMBEDDING_PROVIDER=mock`, which needs no key but only matches
shared words. For real semantic search, create a key at https://aistudio.google.com/apikey, then set
`EMBEDDING_PROVIDER=gemini` and `GEMINI_API_KEY` and check it with harmless sample text:

```powershell
cd backend
.venv\Scripts\python -m scripts.check_gemini
.venv\Scripts\python -m scripts.check_answers
.venv\Scripts\python -m app.reindex    # embeds existing documents with the new provider
```

Gemini receives the text of every document, search and question. On its free tier Google may use that text to
improve its products, so keep confidential documents out of it.

**Background processing.** By default `.env.example` sets `TASKS_EAGER=true`, which processes each
file inside the upload request, so neither Redis nor a worker is needed. To use the real queue, set
`TASKS_EAGER=false` and `REDIS_URL=redis://localhost:6379/0`, then:

```powershell
docker compose --profile redis up -d redis
cd backend
.venv\Scripts\celery -A app.worker worker --pool solo    # Windows supports only this pool
```

The solo pool has no time limits or crash recovery; those need the Linux worker.

**Frontend**, at http://localhost:3000, in a second terminal:

```powershell
cd frontend
npm ci
npm run dev
```

To run the API, Redis and a Linux worker in Docker instead, create `backend/.env` as above and run
`docker compose --profile full up --build`.

## Test

The backend tests drop and recreate a database named `threadline_test` on the same server, which
needs pgvector. They use the mock embeddings and never contact Gemini. Without a database, these
still run: `pytest tests/test_chunking.py tests/test_embeddings.py tests/test_extraction.py
tests/test_gemini.py tests/test_limits.py tests/test_storage.py tests/test_verification.py`.

```powershell
cd backend;  .venv\Scripts\python -m pytest;  .venv\Scripts\ruff check .
cd frontend; npm test; npm run lint; npm run typecheck
```

The tests in `tests/test_worker.py` start a real Celery worker. They need Linux and a Redis database
they may erase, given as `TEST_REDIS_URL`, and are skipped otherwise. CI always runs them.

After changing dependencies in `pyproject.toml`, regenerate the lock file with
`uv pip compile pyproject.toml --universal --python-version 3.12 -o requirements.lock`.

## Deploy the demonstration

`DEMO_MODE=true` turns the app into a public, read-only demonstration. Visitors are signed in to one
shared account with the sample documents in `backend/app/demo_files`. Registration, sign-in, uploads,
retries, deletion and workspace creation are refused by the API, not just hidden. Limits count per
network address, plus daily totals for everyone. No worker or file storage is needed.

`vercel.json` deploys the frontend and the API as one Vercel project. It needs PostgreSQL with
pgvector (`DATABASE_URL`), Redis (`REDIS_URL`), and these production variables: `DEMO_MODE=true`,
`TASKS_EAGER=false`, `EMBEDDING_PROVIDER=gemini`, `GEMINI_API_KEY`, `JWT_SECRET`, `PUBLIC_URL`, and
`CLIENT_IP_HEADER=x-vercel-forwarded-for`.

Deploy from the repository root with `vercel deploy --prod`. The production build runs
`python -m app.release`, which applies migrations and loads the sample files; if that fails, the
previous deployment stays online. It runs there because Vercel does not let the database address be
read anywhere else. Check the result with `python -m scripts.check_live <url>` from `backend`.

Never point the demonstration at a database that holds real accounts; `app.demo` refuses to. Real
accounts and uploads have not been opened to the public: see
[the checklist](docs/permissions.md#before-letting-real-users-in) and the known gaps above.

## Configuration

Upgrading to Phase 6 needs `alembic upgrade head`. Connectors stay off until configured; run the
worker with `--beat` for scheduled synchronization.

Upgrading to Phase 5 needs `alembic upgrade head`, and an `EMAIL_BACKEND` other than `console` if
`PUBLIC_URL` is https and `DEMO_MODE` is off, or the API will not start.

When upgrading an existing `backend/.env`, add `EMBEDDING_PROVIDER` (and `GEMINI_API_KEY` for
Gemini), or the API will not start. After changing the embedding provider, model or dimensions, run
`python -m app.reindex`; until then documents embedded with the old settings are not found.

Every variable is documented in [backend/.env.example](backend/.env.example) and
[frontend/.env.example](frontend/.env.example). Local `.env` files are ignored by Git.
