# Configuration reference

AXIOM reads backend settings from process environment variables and the root `.env` file when present. The frontend uses its own environment file. Public examples are templates, not production-ready secrets or complete deployment instructions. Do not copy real credential values into documentation, source control, or chat.

## Development and production

Development settings support local services and Mock Mode. Production settings require explicit process roles, dedicated database URLs, strong non-placeholder secrets, exact trusted origins, and secure worker capabilities. The production Compose file is a deployment configuration, not a local-development shortcut; production deployment remains deferred.

The backend's `AXIOM_PROCESS_ROLE` distinguishes `api`, `worker`, `dispatcher`, and `migration` processes. Set each process's environment independently; a shell's settings are not automatically shared with processes started elsewhere.

## Application and browser origins

| Variables | Purpose |
|---|---|
| `PROJECT_NAME`, `APP_NAME`, `ENVIRONMENT`, `APP_ENV`, `AXIOM_PROCESS_ROLE`, `DEBUG`, `LOG_LEVEL` | Application identity, environment, process role, debug mode, and logging |
| `BACKEND_CORS_ORIGINS`, `CORS_ORIGINS`, `ALLOWED_HOSTS`, `TRUSTED_PROXY_CIDRS` | Browser origins, accepted hostnames, and trusted proxy boundaries |
| `BACKEND_INTERNAL_URL`, `NEXT_PUBLIC_API_URL`, `NEXT_PUBLIC_APP_URL`, `NEXT_PUBLIC_ENABLE_COSTORM_LAB` | Frontend server-to-backend, browser API, frontend origin, and frontend feature configuration |

Use exact local origins in development. Production validation expects explicit secure origins and host configuration.

## PostgreSQL and database roles

| Variables | Purpose |
|---|---|
| `DATABASE_URL` | API database URL, using the application role |
| `MIGRATION_DATABASE_URL` | Privileged migration connection; Alembic otherwise falls back to `DATABASE_URL` |
| `WORKER_DATABASE_URL`, `WORKER_DB_USER`, `WORKER_DB_PASSWORD` | Dedicated worker database connection and role bootstrap inputs |
| `DISPATCHER_DATABASE_URL`, `DISPATCHER_DB_USER`, `DISPATCHER_DB_PASSWORD` | Dedicated outbox dispatcher connection and role |
| `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | Individual host/role settings used by supported URL assembly paths |
| `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_POOL_TIMEOUT`, `DB_ECHO` | SQLAlchemy connection pool and SQL logging behavior |

Keep API, worker, dispatcher, and migration roles separate. Secure worker and dispatcher processes require job-capability enforcement and must not be granted superuser or `BYPASSRLS` privileges. The included development bootstrap is not a substitute for production role provisioning.

## Authentication and authorization

| Variables | Purpose |
|---|---|
| `JWT_SECRET_KEY`, `JWT_ALGORITHM`, `ACCESS_TOKEN_EXPIRE_MINUTES` | Access-token signing and lifetime |
| `TOKEN_PAIR_ENCRYPTION_KEY`, `REFRESH_TOKEN_EXPIRE_DAYS`, `REFRESH_TOKEN_GRACE_PERIOD_SECONDS` | Refresh-token successor protection and session lifetime behavior |
| `DATABASE_RLS_HMAC_SECRET`, `DATABASE_RLS_KEY_ID`, `DATABASE_RLS_TOKEN_TTL_SECONDS`, `DATABASE_RLS_BOOTSTRAP_TTL_SECONDS` | API-side database authorization context |
| `WORKER_REQUIRE_JOB_CAPABILITY`, `WORKER_ALLOW_LEGACY_WORKSPACE_AUTH` | Worker authorization mode; production workers require capabilities and disable legacy workspace authorization |

Generate unique secrets outside the repository. Secure worker configuration intentionally avoids making the API signing secret available to the worker.

## Google OAuth

`GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `GOOGLE_OAUTH_REDIRECT_URI`, and `GOOGLE_OAUTH_ALLOWED_REDIRECT_URIS` configure Google OAuth. Related state/link lifetimes and request timeouts are configured by `GOOGLE_OAUTH_STATE_TTL_SECONDS`, `GOOGLE_OAUTH_LINK_TTL_SECONDS`, and `GOOGLE_OAUTH_REQUEST_TIMEOUT`. Configure the client ID/secret and exact callback allowlist together. Do not treat the SSO / Workspace placeholder as an authentication integration.

## Redis and Celery

| Variables | Purpose |
|---|---|
| `REDIS_URL` or `REDIS_HOST`, `REDIS_PORT`, `REDIS_DB`, `REDIS_PASSWORD` | Redis event-stream and cancellation connection |
| `CELERY_BROKER_URL` | Celery task broker; can be derived from Redis configuration when supported |
| `CELERY_TASK_TIME_LIMIT`, `CELERY_TASK_SOFT_TIME_LIMIT`, `CELERY_PREFETCH_MULTIPLIER`, `CELERY_ACKS_LATE` | Worker task execution and delivery behavior |
| `OUTBOX_POLL_INTERVAL_SECONDS`, `OUTBOX_BATCH_SIZE`, `OUTBOX_MAX_RETRIES`, `OUTBOX_STALE_CLAIM_SECONDS` | Dispatcher polling and bounded delivery/reclaim behavior |
| `WORKER_HEARTBEAT_INTERVAL_SECONDS`, `DISPATCHER_HEARTBEAT_INTERVAL_SECONDS`, `DISPATCHER_HEARTBEAT_TTL_SECONDS` | Worker and dispatcher health signaling |

Use separate, authenticated Redis URLs where required by the deployment topology. The broker and event-stream functions may use the same Redis service, but they remain distinct application responsibilities.

## Storage and documents

| Variables | Purpose |
|---|---|
| `DOCUMENT_STORAGE_DIR`, `ARTIFACT_STORAGE_DIR`, `RESEARCH_WORKING_DIR` | Local document, generated artifact, and job working roots |
| `DOCUMENT_MAX_FILE_SIZE_BYTES`, `DOCUMENT_ALLOWED_EXTENSIONS` | Document upload constraints |
| `DOCUMENT_CHUNK_SIZE`, `DOCUMENT_CHUNK_OVERLAP` | Ingestion chunking parameters |
| `S3_ENDPOINT_URL`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `S3_REGION`, `S3_BUCKET_DOCUMENTS`, `S3_BUCKET_ARTIFACTS`, `S3_BUCKET_QUARANTINE` | S3-related settings retained in configuration/templates; their presence alone does not activate an S3 storage backend |
| `STORAGE_MIN_FREE_BYTES`, `STORAGE_READINESS_TIMEOUT_SECONDS` | Storage readiness checks |

The active storage service uses directories beneath `./runtime/` by default. Keep private uploads, reports, and working data outside public source control. Production Compose mounts dedicated document, artifact, and job volumes. Current storage references use the filesystem paths; do not assume the S3-related settings activate object storage.

## Research, Mock Mode, and external providers

| Variables | Purpose |
|---|---|
| `STORM_MOCK_ENGINE` | Offline/mock engine behavior; `true` prevents external provider calls and is not allowed in production |
| `ALLOW_REAL_PROVIDER_EXECUTION` | Explicit operational opt-in for real provider execution; keep `false` unless separately authorized |
| `OPENAI_API_KEY`, `OPENAI_MODEL`, `OPENAI_TEMPERATURE`, `OPENAI_REQUEST_TIMEOUT` | OpenAI provider settings |
| `TAVILY_API_KEY`, `TAVILY_SEARCH_DEPTH`, `TAVILY_MAX_RESULTS`, `TAVILY_TIMEOUT` | Tavily public web-search settings |
| `EMBEDDING_PROVIDER`, `EMBEDDING_MODEL`, `EMBEDDING_DIMENSION` | Embedding and vector representation settings |
| `RESEARCH_MAX_EXECUTING_PER_USER`, `RESEARCH_MAX_QUEUED_PER_USER`, `RESEARCH_MAX_QUEUED_GLOBAL`, `RESEARCH_MAX_EXECUTING_GLOBAL` | Research admission limits |
| `JOB_MAX_EXECUTION_ATTEMPTS`, `JOB_STALE_RUNNING_SECONDS`, `RESEARCH_EXECUTION_ADMISSION_RETRY_SECONDS` | Execution and recovery bounds |
| `NATIVE_CHECKPOINT_INTEGRATION_ENABLED`, `NATIVE_CHECKPOINT_RUNTIME_READY` | Checkpoint feature readiness controls |

For offline local use, set `STORM_MOCK_ENGINE=true` and `ALLOW_REAL_PROVIDER_EXECUTION=false` in the worker's effective environment and leave provider keys unset. The source selector expresses requested evidence sources; it does not authorize paid providers. Live provider behavior and research quality remain unverified here.

The Tavily client is declared in the backend requirements. The OpenAI adapter imports the OpenAI SDK, but `requirements-backend.txt` does not directly declare that SDK. Therefore these settings and source adapters do not by themselves establish a complete, reproducible provider installation; resolve the dependency contract before enabling OpenAI execution. This documentation task does not alter dependencies or call either provider.

## Public templates

- Backend: [`.env.example`](../.env.example)
- Frontend: [`frontend/.env.example`](../frontend/.env.example)
- Production Compose template: [`deploy/production.env.example`](../deploy/production.env.example)

Templates contain placeholders and example configuration only. Use protected, untracked local files for real values. Never copy credentials from the local development Compose file into production.
