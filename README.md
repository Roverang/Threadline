# Threadline

Threadline is an enterprise knowledge platform in progress. The goal is to let a team ask questions
in natural language across its connected documents and get answers that cite their sources.

**Current state: Phase 1.** You can create an account, sign in, and create workspaces. Document
upload, search and answers do not exist yet.

## Status

| Phase | Scope | State |
| --- | --- | --- |
| P01 | Scaffolding, database, authentication, workspaces | Done |
| P02 | Document ingestion and background processing | Not started |
| P03 | Embeddings, vector indexing, semantic search | Not started |
| P04 | RAG answers with source citations | Not started |
| P05 | Authorization and tenant isolation | Not started |
| P06 | Google Drive, Slack and Notion connectors | Not started |
| P07 | Testing, reliability, performance | Not started |
| P08 | UI polish, deployment, documentation | Not started |

What Phase 1 includes:

- Email and password accounts (Argon2id), 15-minute JWTs, and rotating refresh sessions with
  reuse detection
- Google sign-in, off until credentials are configured. It is tested against a stub of Google's
  endpoints, not yet against Google itself.
- Workspaces with a membership check on every workspace route

Known gaps:

- No email verification, password reset or login rate limiting. Do not expose this publicly yet.
- Roles are stored but only membership is enforced, and there is no way to invite members.
- Nothing is deployed.

## Stack

Next.js 16 and TypeScript, FastAPI on Python 3.12, PostgreSQL 17. Redis, Celery and pgvector are
planned; the development database image already ships with pgvector.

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

**Frontend**, at http://localhost:3000, in a second terminal:

```powershell
cd frontend
npm ci
npm run dev
```

To run the API in Docker instead, create `backend/.env` as above and run
`docker compose --profile full up --build`.

## Test

The backend tests drop and recreate a database named `threadline_test` on the same server.

```powershell
cd backend;  .venv\Scripts\python -m pytest;  .venv\Scripts\ruff check .
cd frontend; npm test; npm run lint; npm run typecheck
```

After changing dependencies in `pyproject.toml`, regenerate the lock file with
`uv pip compile pyproject.toml --universal --python-version 3.12 -o requirements.lock`.

## Configuration

Every variable is documented in [backend/.env.example](backend/.env.example) and
[frontend/.env.example](frontend/.env.example). Local `.env` files are ignored by Git.
