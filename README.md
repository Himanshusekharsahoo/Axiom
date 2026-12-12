<div align="center">
  <h1>AXIOM</h1>
  <p><strong>AI-Powered Research Intelligence Platform</strong></p>
  <p><em>Research. Discover. Synthesize.</em></p>

  <p>
    <img src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&amp;logoColor=white" alt="Python 3.12">
    <img src="https://img.shields.io/badge/FastAPI-API-009688?logo=fastapi&amp;logoColor=white" alt="FastAPI">
    <img src="https://img.shields.io/badge/Next.js-15.1.0-black?logo=nextdotjs&amp;logoColor=white" alt="Next.js 15.1.0">
    <img src="https://img.shields.io/badge/React-19-61DAFB?logo=react&amp;logoColor=black" alt="React 19">
    <img src="https://img.shields.io/badge/TypeScript-5.7-3178C6?logo=typescript&amp;logoColor=white" alt="TypeScript 5.7">
    <img src="https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&amp;logoColor=white" alt="PostgreSQL 16">
    <img src="https://img.shields.io/badge/pgvector-vector%20search-336791" alt="pgvector">
    <img src="https://img.shields.io/badge/Redis-7-DC382D?logo=redis&amp;logoColor=white" alt="Redis 7">
    <img src="https://img.shields.io/badge/Celery-5.4.x-37814A?logo=celery&amp;logoColor=white" alt="Celery 5.4">
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache--2.0-blue.svg" alt="Apache License 2.0"></a>
  </p>

  <p>
    <a href="#overview">Overview</a> ·
    <a href="#core-features">Features</a> ·
    <a href="#engineering-highlights">Engineering</a> ·
    <a href="#research-source-modes">Research sources</a> ·
    <a href="#native-research-workflow">Workflow</a> ·
    <a href="#system-architecture">Architecture</a> ·
    <a href="#application-screenshots">Screenshots</a> ·
    <a href="#getting-started">Get started</a> ·
    <a href="#project-status-and-limitations">Limitations</a>
  </p>
</div>

## Overview

AXIOM is a full-stack AI research platform designed to transform complex research topics into structured, evidence-driven reports through automated research planning, multi-source retrieval, evidence evaluation, and knowledge synthesis.

It brings document intelligence, research orchestration, citation management, and personal knowledge organization into a unified research workspace. The AXIOM Native Research Engine supports structured investigation, while the application connects research projects, indexed documents, asynchronous execution, evidence, and reports.

![AXIOM landing page](docs/screenshots/landing-page.png)

## Core features

### Intelligent research

- Multi-stage research orchestration with perspective discovery and research planning.
- Knowledge Base, Internet, and Combined source modes.
- Evidence retrieval, evaluation, synthesis, and conditional evidence-gap backfilling.
- Structured research reports with source provenance.

### Knowledge management

- Personal workspaces and research projects.
- Document upload, ingestion, indexing, and reusable Knowledge Base content.
- Project-scoped document retrieval.

### Research experience

- Research composer and configurable execution settings.
- Live progress timelines and research history.
- Research cancellation, Edit Research, and eligible Resume Research workflows.

### Reports and evidence

- Structured reports with draft and polished versions.
- Citation exploration and source provenance.
- PDF and Markdown export, with research artifact downloads.

### Workspace intelligence

- Research analytics, workspace activity, and notifications.

### Authentication

- Email/password authentication and Google OAuth.
- Personal account, workspace, and project management.

## Engineering highlights

AXIOM combines product workflows with application and infrastructure mechanisms intended to make research execution traceable and manageable. These describe implemented architecture; they are not independent security certification or proof of production reliability.

| Engineering area | Implementation |
|---|---|
| Research orchestration | AXIOM Native Engine coordinates perspective discovery, planning, retrieval, evidence evaluation, synthesis, and optional gap backfilling. |
| Asynchronous execution | Celery workers execute research and document-processing jobs, with Redis used for task messaging and event streaming. |
| Durable dispatch | A transactional outbox records dispatch intent with application state; a separate dispatcher publishes eligible work to Celery. |
| Progress updates | Server-Sent Events deliver workspace-scoped progress through the backend and Next.js Backend-for-Frontend routes. |
| Evidence and retrieval | PostgreSQL stores application and document data; pgvector supports vector retrieval alongside lexical retrieval. |
| Workspace isolation | Workspace authorization, transaction-local context, and PostgreSQL Row-Level Security provide layered tenant boundaries. |
| Process separation | API, worker, dispatcher, and migration processes use separate database connection settings and roles. |
| Execution recovery | Checkpoints, bounded retry/recovery paths, cancellation handling, and worker capabilities support job lifecycle management. |
| Authentication | Password hashing, JWT access tokens, refresh-token handling, session management, and Google OAuth. |
| Evidence provenance | Reports associate findings with retrieved evidence and citation/source metadata where available. |
| Provider safeguards | Mock Mode and real-provider execution gates control whether external search and language-model providers may be used. |

## Research source modes

Combined is the default source mode for new research.

| Source mode | Evidence sources | Requirements |
|---|---|---|
| **Knowledge Base** | Eligible indexed local documents | At least one eligible indexed document |
| **Internet** | Public internet sources | No local documents required |
| **Combined** | Local documents and public internet sources | Local documents are optional |

At the implemented query-construction boundary, private document-derived content is excluded from external web-search queries. This does not mean that authorized online language-model processing never receives document content.

## Native Research workflow

The Native Research Engine follows a staged workflow. The precise path depends on the selected source mode, available evidence, and configured execution limits.

~~~mermaid
flowchart TD
  A[Research topic and configuration] --> B[Perspective discovery]
  B --> C[Research planning]
  C --> D{Selected source mode}
  D -->|Knowledge Base| E[Local document retrieval]
  D -->|Internet| F[Public web search]
  D -->|Combined| E
  D -->|Combined| F
  E --> G[Evidence evaluation]
  F --> G
  G --> H[Knowledge and claim synthesis]
  H --> I[Coverage and evidence-gap assessment]
  I --> J{Backfill needed and within limits?}
  J -->|Optional follow-up| K[Additional retrieval]
  K --> G
  J -->|No or not available| L[Structured report construction]
  L --> M[Citations and source provenance]
  M --> N[Report artifacts and exports]
~~~

The worker creates the research execution and invokes the Native Engine. The engine plans the investigation, retrieves and evaluates evidence, and synthesizes a report. When applicable and within execution limits, it can perform additional retrieval to address evidence gaps. Reports retain source provenance where supported by the available evidence and persistence paths.

**Mock Mode** bypasses live external search and LLM generation. It uses deterministic lexical retrieval rather than production semantic retrieval. An insufficient-evidence report is a workflow outcome, not a substantive research result.

## System architecture

The browser uses the Next.js application and its Backend-for-Frontend (BFF) routes to communicate with FastAPI. Research jobs are dispatched asynchronously; progress streams use a separate Redis event-stream path.

~~~mermaid
flowchart LR
  Browser[Browser] --> Next[Next.js frontend]
  Next --> BFF[Next.js BFF]
  BFF -->|Authenticated requests| API[FastAPI backend]
  API --> Auth[Authentication and workspace authorization]
  Auth --> API
  API -->|Application state and outbox transaction| PG[(PostgreSQL and pgvector)]
  Dispatcher[Outbox dispatcher] -->|Claims dispatchable events| PG
  Dispatcher -->|Celery messages| Broker[(Redis broker)]
  Broker --> Worker[Celery research worker]
  Worker -->|Authorized lifecycle and evidence persistence| PG
  Worker --> Engine[AXIOM Native Research Engine]
  Engine -->|Document access and artifacts| Storage[Document and artifact storage]
  Engine -->|When configured and authorized| Search[Web-search providers]
  Engine -->|When configured and authorized| LLM[LLM providers]
  Worker -->|Progress events| Stream[(Redis event stream)]
  Stream --> API
  API -->|SSE endpoint| BFF
  BFF -->|SSE proxy| Next
  Next --> Browser
~~~

PostgreSQL stores application state and outbox records. The dispatcher publishes eligible jobs to the Redis-backed Celery broker; workers run the research engine. Redis broker messaging and progress event streaming are distinct responsibilities, even when they use the same Redis service.

See the [architecture guide](docs/ARCHITECTURE.md) for more detail.

## Technology stack

| Category | Technologies and role |
|---|---|
| Frontend | Next.js 15.1.0, React 19, TypeScript 5.7, Tailwind CSS 3.4 |
| Backend | Python 3.12, FastAPI, SQLAlchemy 2.x, Alembic |
| Research and AI | AXIOM Native Research Engine; optional OpenAI and Tavily provider adapters |
| Database and retrieval | PostgreSQL 16 with pgvector; lexical and semantic document retrieval paths |
| Background processing | Celery 5.4, Redis 7, transactional outbox dispatcher |
| Authentication | Password hashing, JWT and refresh-token handling, Google OAuth |
| Infrastructure | Docker Compose for local PostgreSQL/pgvector, Redis, and application services |
| Development | pytest-based backend and frontend test suites; tests are not represented as runtime verification |

The frontend versions are declared in the frontend package manifest. Python and PostgreSQL versions above reflect the repository's container and local Compose configuration. FastAPI and other backend package versions are specified as ranges in the dependency manifest rather than as one resolved lockfile version.

The Tavily client is declared in the backend requirements. The OpenAI adapter imports the OpenAI SDK, but the backend requirements manifest does not directly declare that SDK; its installation contract remains unresolved.

## Application screenshots

These captures show the product interface. Signed-in screenshots use publication copies with opaque redactions over account details and private document names. The execution and report captures are Mock Mode demonstrations.

<table>
  <tr>
    <td width="50%">
      <h3>Workspace dashboard</h3>
      <img src="docs/screenshots/workspace-dashboard.png" alt="AXIOM workspace dashboard with account details redacted" width="100%">
      <p>Workspace overview, project activity, and a research entry point.</p>
    </td>
    <td width="50%">
      <h3>Knowledge Base</h3>
      <img src="docs/screenshots/knowledge-base.png" alt="AXIOM Knowledge Base with account and document names redacted" width="100%">
      <p>Indexed documents and their processing status; private document names are redacted.</p>
    </td>
  </tr>
  <tr>
    <td width="50%">
      <h3>Research composer</h3>
      <img src="docs/screenshots/research-composer.png" alt="AXIOM research composer with account details redacted" width="100%">
      <p>Project selection, source modes, and research topic configuration.</p>
    </td>
    <td width="50%">
      <h3>Research execution — Mock Mode</h3>
      <img src="docs/screenshots/research-execution.png" alt="AXIOM research execution timeline in Mock Mode with account details redacted" width="100%">
      <p>This capture demonstrates the local execution workflow; it does not establish live-provider research quality.</p>
    </td>
  </tr>
  <tr>
    <td width="50%">
      <h3>Report reader — Mock Mode, insufficient evidence</h3>
      <img src="docs/screenshots/research-report-reader.png" alt="AXIOM report reader showing Mock Mode and insufficient evidence" width="100%">
      <p>The report contains no substantive findings and is not presented as a successful research result.</p>
    </td>
    <td width="50%">
      <h3>Research analytics</h3>
      <img src="docs/screenshots/research-analytics.png" alt="AXIOM research analytics demonstration with account details redacted" width="100%">
      <p>Demonstration metrics illustrate the analytics interface and are not production performance benchmarks.</p>
    </td>
  </tr>
</table>

Browse the [complete 17-image screenshot gallery](docs/SCREENSHOTS.md) for the rest of the interface captures.

## Repository structure

~~~text
.
├── app/
│   ├── engine/native/       # AXIOM Native Research Engine
│   └── modules/             # API application modules
├── frontend/                # Next.js application and BFF routes
├── alembic/                 # Database migrations
├── tests/                   # Automated test source
├── docker/                  # Local database bootstrap
├── deploy/                  # Deployment configuration and templates
├── docs/                    # Architecture, setup, configuration, screenshots
├── experiments/             # Research and engineering experiments
├── assets/                  # AXIOM static project assets
├── THIRD_PARTY_LICENSES/    # Preserved license notice pending provenance review
│   └── Stanford-STORM-MIT-LICENSE.txt
├── requirements-backend.txt
├── constraints.txt
├── Dockerfile
├── docker-compose.yml
├── docker-compose.production.yml
├── ATTRIBUTION.md
└── LICENSE
~~~

## Getting started

AXIOM's local environment requires Python 3.12, Node.js 22, pnpm 9.15.2, PostgreSQL with pgvector, and Redis 7. Docker Compose is available for the local PostgreSQL and Redis services.

1. Review the [local setup guide](docs/SETUP.md) and [configuration reference](docs/CONFIGURATION.md).
2. Copy the public environment templates to local, untracked files and configure local values. Keep provider credentials unset for an offline demonstration.
3. Provision the database roles and permissions for the API, worker, dispatcher, and migration processes before applying migrations. The local Compose bootstrap runs only on a fresh data volume and is not a general production provisioning procedure.
4. Start the local PostgreSQL and Redis services after setting the required local worker database password:

   ~~~powershell
   docker compose up -d postgres redis
   ~~~

5. Create the backend environment and install dependencies:

   ~~~powershell
   py -3.12 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   python -m pip install -r requirements-backend.txt -c constraints.txt
   ~~~

6. After database roles and connection settings are prepared, apply migrations:

   ~~~powershell
   python -m alembic upgrade head
   ~~~

Use Mock Mode for an offline local demonstration by setting **STORM_MOCK_ENGINE=true** and **ALLOW_REAL_PROVIDER_EXECUTION=false** in the worker's effective environment, with provider credentials unset. For the exact process commands and prerequisites, follow the [setup guide](docs/SETUP.md).

## Environment configuration

The backend reads settings from its environment and the root environment file; the frontend uses its own local environment file. Configure the database connections separately for API, worker, dispatcher, and migration roles.

Important configuration groups include:

- **Database:** DATABASE_URL, MIGRATION_DATABASE_URL, WORKER_DATABASE_URL, and DISPATCHER_DATABASE_URL.
- **Authentication:** JWT_SECRET_KEY and refresh-token settings.
- **Google OAuth:** client ID, client secret, and an exact callback allowlist.
- **Redis and Celery:** Redis URL and Celery broker configuration.
- **Research providers:** optional OPENAI_API_KEY and TAVILY_API_KEY.
- **Execution controls:** STORM_MOCK_ENGINE and ALLOW_REAL_PROVIDER_EXECUTION.

For the initial local demonstration, keep **STORM_MOCK_ENGINE=true**, **ALLOW_REAL_PROVIDER_EXECUTION=false**, and real provider credentials unset. Never place private values in tracked files. See [configuration reference](docs/CONFIGURATION.md) for variable details and safe setup.

## Running AXIOM locally

The local topology uses PostgreSQL/pgvector and Redis, with separate processes for the FastAPI API, Celery research worker, transactional outbox dispatcher, and Next.js frontend. Review role configuration and the setup guide before starting them. Starting the worker and dispatcher can consume queued work already present in the configured database.

Typical application process commands, after following the setup prerequisites:

~~~powershell
# Backend API
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000

# Celery research worker
celery -A app.worker.celery_app:celery_app worker --loglevel=INFO --queues=research_jobs

# Transactional outbox dispatcher
python -m app.services.outbox_dispatcher

# Frontend, from the frontend directory
pnpm dev
~~~

The frontend is expected at http://localhost:3000 and the backend at http://127.0.0.1:8000 in this local configuration. The detailed setup guide is authoritative; these instructions have not been independently executed as part of this README update.

## Documentation

| Guide | Description |
|---|---|
| [Architecture](docs/ARCHITECTURE.md) | Component responsibilities, data flow, authorization boundaries, and known limits |
| [Local setup](docs/SETUP.md) | Role-aware development prerequisites and process startup |
| [Configuration](docs/CONFIGURATION.md) | Environment variables and provider execution controls |
| [Screenshot gallery](docs/SCREENSHOTS.md) | All 17 product screenshots with context |
| [Attribution](ATTRIBUTION.md) | AXIOM Native Engine provenance and preserved third-party notice |
| [License](LICENSE) | Apache License 2.0 for AXIOM-owned application code |

## Project status and limitations

AXIOM is an individual-user V1 research intelligence portfolio project. Its application and local workflows have been demonstrated in Mock Mode; live-provider behavior, substantive research quality, and production deployment have not received final acceptance.

- Mock Mode bypasses live external search and LLM generation and uses deterministic lexical retrieval rather than production semantic retrieval.
- Reports marked insufficient evidence do not represent successful substantive research findings.
- Enterprise SSO and team collaboration are outside the V1 scope. The SSO / Workspace button visible in the authentication screenshots is a UI placeholder.
- Some end-to-end workflows, historical report compatibility, and database-backed citation metadata remain unverified. Historical reports may lack a structured JSON fallback.
- The OpenAI adapter imports the OpenAI SDK, but requirements-backend.txt does not directly declare it; resolve this installation contract before enabling that provider.
- Production deployment and operational procedures have not received final acceptance. Some engineering and runtime verification remains deferred.
- The local Docker Compose configuration includes development-only bootstrap assumptions and credentials; do not reuse them outside an isolated development environment.

## Acknowledgments and attribution

AXIOM's active research execution uses the AXIOM Native Research Engine. The former Stanford STORM and Co-STORM source package, its examples, and its package-only demo are not included in this publication snapshot. Historical engine identifiers remain in application contracts for compatibility and are not executable research engines.

The complete Stanford MIT notice from the prior snapshot is preserved at [THIRD_PARTY_LICENSES/Stanford-STORM-MIT-LICENSE.txt](THIRD_PARTY_LICENSES/Stanford-STORM-MIT-LICENSE.txt) because that upstream package was previously included. Its preservation does not imply that the removed package is still distributed or that this notice applies to every AXIOM source file. See [ATTRIBUTION.md](ATTRIBUTION.md); this targeted update is not a comprehensive third-party licensing review.

## License

AXIOM-owned application code is licensed under the [Apache License 2.0](LICENSE), matching the license file in the existing GitHub repository. The prior Stanford MIT text remains available under `THIRD_PARTY_LICENSES/` while broader source provenance is reviewed. Retained third-party material, if any, remains subject to its applicable notices.