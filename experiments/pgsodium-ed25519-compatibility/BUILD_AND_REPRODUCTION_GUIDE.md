# Isolated pgsodium / Ed25519 Compatibility Experiment

## Scope

This experiment proves only that a Python Ed25519 signature can be verified by a real PostgreSQL 16 pgsodium function while pgvector is installed in the same database. It does not implement or validate workspace authorization, RLS, capability issuance, or Phase 4 behavior.

## Pinned inputs

| Component | Pin / observed value |
|---|---|
| PostgreSQL + pgvector base | `pgvector/pgvector:pg16@sha256:0dd3149a06e4579a0d70d8fef9945636cd514005e7237deb27f9b67886f8dc4f` |
| PostgreSQL | 16.15 (`16.15-1.pgdg12+2`) |
| pgvector | 0.8.7 |
| pgsodium source | 3.1.11, archive SHA-256 `c8fef093d6d3afe859b03abcf7f598e9fce4298f7bfff283434bc300cba203ab` |
| libsodium source | 1.0.22, tarball SHA-256 `adbdd8f16149e81ac6078a03aca6fc03b592b89ef7b5ed83841c086191be3349` |
| Python runner base | `python:3.12.8-slim-bookworm@sha256:2199a62885a12290dc9c5be3ca0681d367576ab7bf037da120e564723292a2f0` |
| Python | 3.12.8 |
| cryptography | 45.0.7 |
| psycopg[binary] | 3.2.10 |

Direct apt packages are explicitly version-pinned in the PostgreSQL Dockerfile: build-essential 12.9; ca-certificates 20250419~deb12u2; curl 7.88.1-10+deb12u15; pkg-config 1.8.1-1; postgresql-server-dev-16 16.15-1.pgdg12+2; unzip 6.0-28+deb12u1. Repositories are Debian Bookworm and PostgreSQL PGDG. The base image and source archives are digest/checksum pinned. Apt repository metadata and every transitive package are not snapshot-locked, so a future rebuild may need package repository pinning if byte-for-byte reproducibility is required. The built image ID/digest in `TEST_EVIDENCE.md` identifies the exact tested artifact.

The project Compose file was inspected read-only; it uses the floating `pgvector/pgvector:pg16` tag. This experiment instead used the locally verified immutable digest above. No existing Compose file, Dockerfile, volume, or database was used or changed.

## Run

From the repository root, on a host with Docker Desktop Linux engine access:

```powershell
python experiments/pgsodium-ed25519-compatibility/run_experiment.py
```

The host Python is orchestration-only and uses the standard library. The test dependencies are installed in a separately built Python 3.12.8 container from `requirements-experiment.txt`; the application `.venv` is not used.

The runner creates collision-checked, random-suffix image tags, one private Docker network, one new named PostgreSQL volume, and one container. PostgreSQL and the Python client have no host-published ports. The runtime Docker network is `--internal`. Docker build uses host networking only because apt downloads failed under Docker's build network; the PostgreSQL runtime and client remain isolated. The runner generates a one-run random database password, does not print it, and removes only its own container/volume/network after capturing evidence. It does not remove images. Any collision with a generated name makes the runner abort rather than reuse it.

The runner returns non-zero unless every required client assertion passes. It writes `test-summary.json` with sanitized test output and no database password or private key.

## Manual checks from the built image

The runner already performs these checks, but they can be repeated with a new unique image tag:

1. `pg_config --version` and vector extension control file version.
2. `ldd /usr/lib/postgresql/16/lib/pgsodium.so`; build fails if any dependency is missing.
3. Verify installed pgsodium control/SQL files.
4. Run `CREATE EXTENSION vector; CREATE EXTENSION pgsodium;` in a new throwaway database.
5. Inspect `pg_extension`, `pg_proc`, `pg_get_function_identity_arguments`, and function return type.
6. Run `verify_ed25519.py` using parameterized psycopg `bytea` parameters over the private Docker network.

Do not point the runner at an existing Storm database, mount an existing volume, publish a host port, or place private signing keys in an environment variable/file/database.

