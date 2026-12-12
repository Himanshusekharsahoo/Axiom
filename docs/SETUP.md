# Local development setup

These instructions document the repository's current local components. They have not been executed as part of this documentation change. Use an isolated development machine and do not reuse development settings for production.

## Requirements

- **Python:** the backend container uses Python 3.12; use Python 3.12 for the closest local match.
- **Node.js:** the frontend container uses Node.js 22.
- **pnpm:** the frontend container pins pnpm 9.15.2 through Corepack.
- **PostgreSQL:** PostgreSQL with the `vector` extension. The local Compose file uses pgvector/PostgreSQL 16; production Compose declares PostgreSQL 17.
- **Redis:** Redis 7 is used by the local Compose configuration.
- **Docker Compose:** optional, for the repository's local database and Redis services.

Version support beyond the versions declared by the container configuration has not been established here.

## Prepare local environment files

From the repository root in PowerShell:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
if (-not (Test-Path frontend/.env.local)) { Copy-Item frontend/.env.example frontend/.env.local }
```

Review the templates and fill only local values. Never commit `.env` or `frontend/.env.local`. The backend configuration loads the root `.env`; Next.js uses `frontend/.env.local` for frontend settings.

The local Compose PostgreSQL bootstrap expects a `WORKER_DB_PASSWORD` value for the worker role. Set that in the untracked root `.env` before starting its PostgreSQL service. The bootstrap SQL runs only when PostgreSQL initializes a new data volume; it does not re-provision roles in an existing volume.

The checked-in `docker-compose.yml` and `docker/postgres/init-db.sql` contain development-only role/bootstrap assumptions. Do not expose the local services to an untrusted network or reuse those credentials elsewhere. This repository does not provide a single portable, least-privilege, fresh-database provisioning procedure for every host-based development setup; preserve the role separation and use the documented bootstrap contracts rather than a generic database-creation command.

## Start local PostgreSQL and Redis

After reviewing the local Compose configuration, confirming its host port is available for this isolated development database, and setting its required local worker password:

```powershell
docker compose up -d postgres redis
```

The development Compose PostgreSQL service initializes the `vector` extension and role bootstrap SQL on a fresh volume. Do not assume this will repair an existing database volume. Do not use this development Compose file as a production deployment procedure.

## Backend dependencies and database migrations

In a PowerShell terminal at the repository root:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-backend.txt -c constraints.txt
```

Configure the API, worker, dispatcher, and migration connection URLs for their dedicated database roles. `MIGRATION_DATABASE_URL` is the migration connection; Alembic falls back to `DATABASE_URL` if it is unset, so explicitly configure the intended privileged migration role before running migrations. Do not use the runtime API role as a substitute for migration privileges.

The repository migration source currently extends through `0049_fix_research_terminal_transition_fencing`. Apply the migration chain to a correctly provisioned development database with:

```powershell
python -m alembic upgrade head
```

Migration execution and database provisioning are not performed by this guide or by the documentation change.

## Start application processes

Use separate activated PowerShell terminals from the repository root, with the required local environment variables available to each process.

**FastAPI backend** (port 8000):

```powershell
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

The application exposes `/health` and `/ready`; versioned API routes are mounted under `/api/v1`.

**Celery research worker:**

```powershell
celery -A app.worker.celery_app:celery_app worker --loglevel=INFO --queues=research_jobs
```

**Transactional outbox dispatcher:**

```powershell
python -m app.services.outbox_dispatcher
```

For secure worker/dispatcher operation, set `WORKER_REQUIRE_JOB_CAPABILITY=true`, keep `WORKER_ALLOW_LEGACY_WORKSPACE_AUTH=false`, and provide the dedicated `WORKER_DATABASE_URL` and `DISPATCHER_DATABASE_URL` respectively, plus the configured Celery broker. Ensure document, artifact, and working directories are available to every process that needs them. Starting these processes can consume queued work already in the local database.

## Start the frontend

In another terminal:

```powershell
Set-Location frontend
corepack enable
corepack prepare pnpm@9.15.2 --activate
pnpm install --frozen-lockfile
pnpm dev
```

The frontend development server is expected at `http://localhost:3000`; the backend is expected at `http://127.0.0.1:8000`. Configure `BACKEND_INTERNAL_URL`, `NEXT_PUBLIC_API_URL`, and `NEXT_PUBLIC_APP_URL` in the frontend local environment file to match the local topology. Browser and server-side requests may use different URLs.

## Mock Mode

For authorized offline development, set `STORM_MOCK_ENGINE=true` and `ALLOW_REAL_PROVIDER_EXECUTION=false` in the worker's effective process environment. Keep provider credentials unset. Mock Mode is rejected for production by configuration validation. Never enable paid provider execution as part of these local setup steps.

## Optional authentication and provider configuration

Google sign-in requires a Google OAuth client ID, client secret, callback URI, and matching allowed callback URI configuration. Set these only in protected local environment files and register the exact local callback with the OAuth application. Do not copy credentials into this repository.

Provider-test caution: the external-provider test module contains opt-in live Tavily and OpenAI calls when the corresponding credentials are configured. Keep those credentials unset unless you intentionally authorize external requests and any associated cost. Live OpenAI or Tavily provider execution is optional and is not required for local Mock Mode. Provider adapters require their corresponding credentials and explicit real-provider execution authorization; configure them only when provider use has been separately approved and any associated cost is understood. Keep `ALLOW_REAL_PROVIDER_EXECUTION=false` for offline development. No provider request is needed to review the UI or follow this guide.

## Common local setup issues

- **PostgreSQL port is already in use:** choose an isolated local port arrangement before starting Compose; do not stop an unrelated database service blindly.
- **Roles or `vector` extension are missing:** Compose initialization SQL runs on a fresh PostgreSQL volume only. Existing volumes need a separately reviewed role and extension provisioning procedure.
- **Migration permission errors:** configure `MIGRATION_DATABASE_URL` for the intended migration role; do not grant migration privileges to the runtime API role as a shortcut.
- **Worker cannot claim or execute jobs:** verify the worker's dedicated database URL, capability enforcement settings, Redis broker configuration, and that dispatcher and worker process environments are configured separately.
- **Frontend cannot reach the API:** check `BACKEND_INTERNAL_URL`, `NEXT_PUBLIC_API_URL`, `NEXT_PUBLIC_APP_URL`, CORS origins, and the host/port used by each process.
- **No live internet evidence in Mock Mode:** this is expected. Mock Mode bypasses external search and LLM generation and uses deterministic lexical retrieval; insufficient-evidence output is not a substantive research result.
- **OAuth callback errors:** verify the local redirect URI exactly matches the configured callback allowlist and the provider application settings.

## Setup limitations

The local Compose configuration contains development-only bootstrap credentials, and its database role initialization is one-time per fresh volume. Existing volumes may require a separately reviewed role-provisioning procedure. This guide intentionally does not provide generic SQL or privileged role-creation commands. Production deployment, backups, TLS, and service orchestration are outside this local setup guide.
