# Threadline

Threadline is an enterprise knowledge platform in progress. The goal is to let a team ask questions
in natural language across its connected documents and get answers that cite their sources.

**Current state: Phase 2.** You can create an account and workspaces, upload documents, and follow
their processing. The extracted text is stored but cannot be searched yet: search and answers do
not exist.

## Status

| Phase | Scope | State |
| --- | --- | --- |
| P01 | Scaffolding, database, authentication, workspaces | Done |
| P02 | Document ingestion and background processing | Done |
| P03 | Embeddings, vector indexing, semantic search | Not started |
| P04 | RAG answers with source citations | Not started |
| P05 | Authorization and tenant isolation | Not started |
| P06 | Google Drive, Slack and Notion connectors | Not started |
| P07 | Testing, reliability, performance | Not started |
| P08 | UI polish, deployment, documentation | Not started |

What works:

- Email and password accounts (Argon2id), 15-minute JWTs, and rotating refresh sessions with
  reuse detection
- Google sign-in, off until credentials are configured. It is tested against a stub of Google's
  endpoints, not yet against Google itself.
- Workspaces with a membership check on every workspace route
- PDF, DOCX, Markdown and plain text uploads up to 25 MB, checked by content as well as extension.
  Identical files are rejected within a workspace.
- Text extraction in a Celery worker, with automatic retries, recovery from killed workers, and a
  manual retry for failed documents
- File storage on local disk or in an S3-compatible bucket. The S3 code is tested against
  botocore's stub, not yet against a real bucket.

Known gaps:

- No email verification, password reset or login rate limiting. Do not expose this publicly yet.
- Every member sees every document in a workspace. Roles only decide who may delete documents, and
  there is no way to invite members.
- Scanned PDFs are not read (no OCR), and DOCX headers, footers and footnotes are left out.
- A document whose task is lost stays queued until someone presses Retry, offered after 15 minutes.
- Nothing is deployed.

## Stack

Next.js 16 and TypeScript, FastAPI on Python 3.12, PostgreSQL 17, and Celery with Redis.
pgvector is planned; the development database image already includes it.

See [docs/architecture.md](docs/architecture.md) for the design and the reasons behind it.

## Run it locally

You need Python 3.12+, Node.js 22.13+ and Docker. Commands are for PowerShell.

**Database** (port 5433, so it does not clash with a local PostgreSQL):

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

The backend tests drop and recreate a database named `threadline_test` on the same server.

```powershell
cd backend;  .venv\Scripts\python -m pytest;  .venv\Scripts\ruff check .
cd frontend; npm test; npm run lint; npm run typecheck
```

The tests in `tests/test_worker.py` start a real Celery worker. They need Linux and a Redis database
they may erase, given as `TEST_REDIS_URL`, and are skipped otherwise. CI always runs them.

After changing dependencies in `pyproject.toml`, regenerate the lock file with
`uv pip compile pyproject.toml --universal --python-version 3.12 -o requirements.lock`.

## Configuration

Every variable is documented in [backend/.env.example](backend/.env.example) and
[frontend/.env.example](frontend/.env.example). Local `.env` files are ignored by Git.
