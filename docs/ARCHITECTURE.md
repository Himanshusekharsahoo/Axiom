# AXIOM architecture

This guide describes the current application boundaries at a high level. It is based on source and configuration inspection; it is not a complete implementation specification or runtime verification.

## System overview

AXIOM uses a Next.js frontend, a FastAPI application, PostgreSQL with pgvector, Redis, a Celery worker, and a separate transactional outbox dispatcher. The API handles authenticated user operations. Research and document processing are asynchronous worker tasks. Documents and generated artifacts use configured storage paths; PostgreSQL stores metadata and application state.

```mermaid
flowchart LR
  Browser[Browser] --> Next[Next.js frontend]
  Next --> BFF[Next.js BFF routes]
  BFF -->|API requests and SSE proxy| FastAPI[FastAPI application]
  FastAPI --> Auth[Authentication and workspace authorization]
  Auth --> FastAPI
  FastAPI -->|application state and transactional outbox| PG[(PostgreSQL + pgvector)]
  Dispatcher[Outbox dispatcher] -->|claims pending events| PG
  Dispatcher -->|Celery task messages| Broker[(Redis broker)]
  Broker --> Worker[Celery worker]
  Worker -->|authorized state and evidence persistence| PG
  Worker --> Native[AXIOM Native Research Engine]
  Native -->|local retrieval| PG
  Native --> Files[Document, working, and artifact storage]
  Native -->|authorized and configured execution| Providers[External search and LLM providers]
  Worker -->|progress and activity events| EventStream[(Redis event stream)]
  EventStream --> FastAPI
  FastAPI --> BFF
  BFF -->|SSE| Next
  Next --> Browser
```

## Frontend and backend boundaries

The browser uses the Next.js application. Its Backend-for-Frontend routes handle server-side session and request forwarding for relevant interactions; authenticated API calls reach FastAPI, and the SSE BFF route proxies workspace-scoped research events. The backend remains authoritative for authentication, authorization, workspace access, validation, and persisted state. The frontend does not connect directly to PostgreSQL or Redis.

## Component responsibilities

| Component | Responsibility |
|---|---|
| Next.js frontend | Authentication UI, workspace/project/research pages, report presentation, and BFF routes for backend interactions |
| FastAPI | Authentication and authorization, request validation, workspace-scoped APIs, research/document creation, report access, and readiness endpoints |
| PostgreSQL + pgvector | Accounts, workspaces, projects, jobs, execution snapshots, document metadata/chunks, citations, activity, notifications, and vector retrieval data |
| Transactional outbox | Durable records for work that must be dispatched after the application transaction commits |
| Outbox dispatcher | Claims dispatchable events, requests database-issued worker capabilities where required, and publishes Celery tasks |
| Redis | Celery broker, research progress/event stream, and cancellation signaling |
| Celery worker | Document ingestion and research task execution; persists lifecycle changes and artifacts through configured interfaces |
| Native Research Engine | Perspective discovery, planning, retrieval, evidence evaluation and synthesis, adaptive backfilling, and report construction |
| Storage | Workspace/project document files, job working data, and generated report artifacts, using configured roots or adapters |

## Authentication and authorization boundaries

The frontend communicates with the API through its API/BFF clients. The backend authenticates requests and scopes workspace and project access. PostgreSQL RLS and transaction-local context provide database-side tenant boundaries. API, worker, dispatcher, and migration connections have separate role settings. Secure workers use job-scoped execution capabilities; they are not intended to reuse the API's workspace signing context.

Google OAuth and email/password authentication are implemented. The SSO / Workspace button is a UI placeholder and does not establish enterprise SSO support.

## Research submission and asynchronous dispatch

1. The frontend submits a research request to the workspace-scoped API.
2. The application validates the request and stores the job, execution configuration, and captured document corpus information.
3. The transaction records outbox work alongside application state.
4. The dispatcher claims eligible outbox events, obtains the appropriate worker authorization, and publishes a Celery task through the configured broker.
5. The worker validates its execution context, claims the job, and invokes the Native Research Engine.
6. The worker persists status, activity, report/citation data, and artifacts; progress is published for the frontend's event-stream path.

The outbox separates durable application intent from broker delivery. The dispatcher is a distinct process and is not interchangeable with either the API or worker.

## Document ingestion and retrieval

Documents are associated with a workspace and may be attached to projects. The ingestion worker reads the stored source, extracts text, chunks content, and stores searchable metadata and embeddings. Local retrieval uses project/workspace constraints and the captured corpus allowed for a research execution. Mutable project-document associations and immutable execution corpus snapshots serve different purposes.

## Event streaming and progress

The worker publishes progress events to the configured Redis event-stream path. The backend reads/replays those events for the workspace-scoped stream endpoint, and a Next.js BFF route proxies the stream to the browser. This progress channel is distinct from durable job state and the outbox's Celery dispatch role; the report and job records remain available through authorized APIs.

## Research source modes

- **Knowledge Base (`knowledge_base`)** retrieves local indexed evidence and requires an eligible corpus.
- **Internet (`internet`)** uses public web evidence and excludes local document evidence from the job.
- **Hybrid (`hybrid`)** allows both evidence classes; it is the default for new research.

Query construction enforces a source-level rule against using private document-derived content in external web-search queries. This does not assert that authorized online LLM processing never receives document content. External provider execution is separately controlled by Mock Mode, provider authorization, credentials, and worker configuration.

## Native execution, checkpoints, and recovery

The active worker selects the Native Engine. At a high level it discovers perspectives, plans research, retrieves and evaluates evidence, synthesizes claims/knowledge, assesses gaps and may perform bounded adaptive backfilling, then builds a report and citations. Progress is streamed separately from durable report/job state.

Eligible execution checkpoints capture versioned stage state and configuration identity. Resume Research continues the same eligible job from a compatible checkpoint; Edit Research creates a new independent job. Recovery and stale-dispatch handling are bounded by the application and database contracts. This guide does not assert that every historical checkpoint is resumable.

## Reports and citations

The engine builds report structures and citation provenance from retrieved evidence. The worker persists report artifacts and citation records; authorized APIs expose report and artifact access to the frontend. Markdown/PDF export and citation exploration are available. Structured JSON fallback and database-backed publication/retrieval citation metadata have documented limitations; generated metadata is not necessarily persisted in every API response.

Research details may also expose evidence-availability diagnostics such as selected source mode and per-source availability. Historical jobs and reports can lack newer diagnostic metadata; the interface must not infer successful research for an unavailable or excluded source.

## Mock Mode and provider authorization

`STORM_MOCK_ENGINE` controls offline/mock execution. Provider adapters also require explicit real-provider authorization and provider configuration. The worker derives provider authorization from both the offline mode and `ALLOW_REAL_PROVIDER_EXECUTION`. Mock Mode is intended not to make external provider requests. Real-provider execution is not validated by this documentation work and must not be inferred from the presence of API keys.

Mock Mode bypasses live web search and LLM generation and uses deterministic lexical local retrieval rather than production semantic retrieval. A report marked insufficient evidence records that the run did not obtain enough usable evidence to support substantive findings; it must not be interpreted as successful substantive research.

## Security and known limits

Security mechanisms include password hashing, JWT/session validation, role-separated database connections, RLS, worker capabilities, terminal-transition fencing, outbox authorization, and storage containment. These controls reduce risk but do not constitute a complete security audit or production-readiness claim. Production deployment is deferred. Local Compose configuration is for development only and includes development bootstrap assumptions; role provisioning and migration credentials must be handled deliberately.

Live provider execution and production research quality remain unaccepted. The backend requirements manifest declares the Tavily client but does not directly declare the OpenAI SDK imported by the OpenAI adapter; provider installation reproducibility therefore remains an unresolved dependency contract. Historical report JSON fallback and persistence of some citation metadata are also limited. These documentation notes do not change application behavior or dependencies.
