# Test Evidence

**Final runner result:** PASS  
**Command:** `python experiments/pgsodium-ed25519-compatibility/run_experiment.py`  
**Exit code:** 0  
**PostgreSQL interoperability assertions:** 8 passed, 0 failed, 0 skipped.

## Environment

- Host OS: Microsoft Windows 11 Home Single Language, version 10.0.26300, 64-bit.
- Docker client/server: 29.7.2 / 29.7.2.
- Docker engine: Linux, x86_64, overlayfs.
- Docker Compose: 5.5.0.
- Docker Buildx: v0.36.1-desktop.1.
- Orchestration Python: 3.13.5; isolated client Python: 3.12.8.
- Base image: `pgvector/pgvector:pg16@sha256:0dd3149a06e4579a0d70d8fef9945636cd514005e7237deb27f9b67886f8dc4f`.
- Base PostgreSQL: 16.15 (`160015`); base vector control version: 0.8.7.
- Built libsodium: 1.0.22. `pgsodium.so` linked to `/usr/local/lib/libsodium.so.26`, `libc.so.6`, and the Linux loader; `ldd` reported no missing dependency.
- Python cryptography: 45.0.7. psycopg[binary]: 3.2.10.
- Exact installed direct build packages are listed in `BUILD_AND_REPRODUCTION_GUIDE.md`.

## Built artifacts

- PostgreSQL experiment image tag: `storm-ai-pgsodium-compat:b679d03225`.
- Image ID and local image digest: `sha256:b9a120b6517e40c87538de5bbf6f75f68653761469e9b07be039f7ef5125034a`.
- Python client image tag: `storm-ai-pgsodium-client:b679d03225`.
- Python client image digest: `sha256:eaf839917add41715bdb197da388ce62130272b7d985432aaa8d54073fd9891c`.
- Base PostgreSQL and Python image digests are recorded in the guide.

## Extension and API evidence

The SQL output from the disposable PostgreSQL database showed:

```text
server_version          = 16.15 (Debian 16.15-1.pgdg12+2)
server_version_num      = 160015
pgsodium                = 3.1.11
vector                  = 0.8.7

schema                  = pgsodium
function                = crypto_sign_verify_detached
identity arguments      = sig bytea, message bytea, key bytea
return type             = boolean
function owner          = postgres
```

Observed call ordering was `pgsodium.crypto_sign_verify_detached(signature, message, public_key)`. The function accepts/returns PostgreSQL `bytea`/`boolean` respectively. The Python client passed raw Python `bytes` using psycopg's parameterized binary `bytea` adaptation; it did not interpolate shell values or hex strings into SQL.

## Verification results

| Case | PostgreSQL observation | Result |
|---|---|---|
| RFC 8032 Ed25519 public fixture, original empty message | `true` | Passed |
| RFC fixture with one signature bit flipped | `false` | Passed |
| Python-generated ephemeral Ed25519 signature, original binary message | `true` | Passed |
| Same signature, one message byte changed | `false` | Passed |
| One signature byte changed | `false` | Passed |
| Original signature with independently generated wrong public key | `false` | Passed |
| Raw pgsodium call with 63-byte signature | `false` | Observed safely rejected |
| Raw pgsodium call with 31-byte public key | PostgreSQL `DataException`, SQLSTATE `22000`, “invalid public key” | Observed rejected by exception |
| Experiment SQL guard with malformed signature length | `false` (pgsodium call skipped) | Passed |
| Experiment SQL guard with malformed public-key length | `false` (pgsodium call skipped) | Passed |

The production candidate must retain explicit exact-length validation before calling the primitive. The experiment SQL uses a `CASE` guard requiring a 64-byte signature and 32-byte public key. The raw API observations are additional evidence; this experiment does not recommend exposing the raw pgsodium function directly to unvalidated token bytes.

## Deterministic fixture and private-key handling

`deterministic-test-vector.json` contains the public RFC 8032 test vector (empty message, 32-byte public key, 64-byte signature) and one-bit mutation expectation. Python cryptography validates the vector, and PostgreSQL independently verifies it. The corresponding private seed is intentionally omitted and is not stored in this workspace. A second keypair is generated ephemerally at runtime; its private key remains only in Python memory. Evidence includes only the generated public key, message, and signature.

Sample runtime evidence from the runner (random ephemeral signature values vary per run):

```json
{
  "result": "PASS",
  "postgres": {"version": "16.15 (Debian 16.15-1.pgdg12+2)", "version_num": "160015"},
  "extensions": [{"name": "pgsodium", "version": "3.1.11"}, {"name": "vector", "version": "0.8.7"}],
  "function": {"schema": "pgsodium", "name": "crypto_sign_verify_detached", "identity_arguments": "sig bytea, message bytea, key bytea", "return_type": "boolean"},
  "passed": 8,
  "failed": 0,
  "skipped": 0
}
```

## Isolation and cleanup evidence

- Before creating resources, Docker inventory showed the existing three stopped Phase 4 PostgreSQL containers and their named volumes. Generated experiment names were checked for collision.
- The experiment PostgreSQL container had a fresh unique named volume, private internal Docker network, and no `-p`/published port. The client joined only that network.
- Runner removed only the uniquely generated experiment container, volume, and network after capturing sanitized output. Existing Phase 4 containers/volumes were not touched. Newly built experiment images were retained.
- Local PostgreSQL on host port 5432 and the Storm development database were not contacted.
- Container logs contain extension startup and one expected invalid-public-key error from the negative test; no private key or database password was logged.

## Git preservation discrepancy

Initial Git status listed six untracked root report files: `STORM_AI_PHASE_5_ARCHITECTURE_CORRECTION_REPORT.md`, `STORM_AI_PHASE_5_FINAL_CONTRACT_RECONCILIATION_REPORT.md`, `STORM_AI_PHASE_5_FRONTEND_ARCHITECTURE_PLAN.md`, `STORM_AI_WORKSPACE_CAPABILITY_DESIGN_REFINEMENT.md`, `STORM_AI_WORKSPACE_CAPABILITY_FINAL_DESIGN_DECISION.md`, and `STORM_AI_WORKSPACE_ISOLATION_SECURITY_ASSESSMENT.md`. Final path checks and a workspace-local filename search found none of them; they were not ignored. No experiment operation intentionally targeted those paths, and they were not recreated. Their disappearance is unexplained and is a worktree preservation discrepancy. The six modified tracked `knowledge_storm` files remain modified; branch/HEAD unchanged, no staged files or commits.

## Reproducibility limitation

Base image, Python image, source archive versions/checksums, direct apt package versions, and Python packages are pinned. Apt repositories are Debian Bookworm and PGDG but their index snapshots and transitive apt dependency closure are not locked to immutable repository snapshots. The tested image digest is exact; byte-for-byte rebuild reproducibility across later repository state is not claimed.

