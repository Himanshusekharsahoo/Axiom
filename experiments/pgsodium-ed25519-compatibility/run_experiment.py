"""Build and run an isolated, non-published PostgreSQL compatibility experiment."""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import time
import traceback
from pathlib import Path


ROOT = Path(__file__).resolve().parent
BASE_IMAGE = (
    "pgvector/pgvector:pg16@sha256:"
    "0dd3149a06e4579a0d70d8fef9945636cd514005e7237deb27f9b67886f8dc4f"
)
PYTHON_BASE = (
    "python:3.12.8-slim-bookworm@sha256:"
    "2199a62885a12290dc9c5be3ca0681d367576ab7bf037da120e564723292a2f0"
)
PGSODIUM_SHA256 = "c8fef093d6d3afe859b03abcf7f598e9fce4298f7bfff283434bc300cba203ab"


def run(args: list[str], *, input_text: str | None = None, timeout: int = 1800) -> str:
    result = subprocess.run(
        args,
        input=input_text,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    if result.returncode:
        # Never print command arguments (which include the throwaway DB password).
        raise RuntimeError(f"command failed with exit {result.returncode}: {result.stdout[-8000:]}")
    return result.stdout


def inspect_absent(kind: str, name: str) -> None:
    if kind == "container":
        output = run(["docker", "ps", "-a", "--filter", f"name=^{name}$", "--format", "{{.Names}}"])
    elif kind == "volume":
        output = run(["docker", "volume", "ls", "--filter", f"name=^{name}$", "--format", "{{.Name}}"])
    else:
        output = run(["docker", "network", "ls", "--filter", f"name=^{name}$", "--format", "{{.Name}}"])
    if output.strip():
        raise RuntimeError(f"refusing to reuse pre-existing Docker {kind}: {name}")


def main() -> None:
    suffix = secrets.token_hex(5)
    tag = f"storm-ai-pgsodium-compat:{suffix}"
    client_tag = f"storm-ai-pgsodium-client:{suffix}"
    container = f"storm-ai-pgsodium-compat-{suffix}"
    network = f"storm-ai-pgsodium-net-{suffix}"
    volume = f"storm-ai-pgsodium-data-{suffix}"
    for kind, name in (("container", container), ("network", network), ("volume", volume)):
        inspect_absent(kind, name)

    created_network = created_volume = created_container = False
    evidence: dict[str, object] = {
        "result": "FAIL",
        "docker_client_server": run(["docker", "version", "--format", "{{.Client.Version}}|{{.Server.Version}}"]).strip(),
        "docker_engine": run(["docker", "info", "--format", "{{.OSType}}|{{.Architecture}}|{{.Driver}}"]).strip(),
        "base_image": BASE_IMAGE,
        "python_base": PYTHON_BASE,
        "experiment_names": {"image": tag, "container": container, "network": network, "volume": volume},
    }
    try:
        build_log = run(
            [
                "docker", "build", "--pull=false", "--network=host", "--tag", tag,
                "--build-arg", f"PGSODIUM_SHA256={PGSODIUM_SHA256}",
                "--file", str(ROOT / "Dockerfile"), str(ROOT),
            ],
            timeout=2400,
        )
        evidence["build_tail"] = build_log[-12000:]
        image_info = json.loads(run(["docker", "image", "inspect", tag]))[0]
        evidence["experiment_image"] = {
            "id": image_info["Id"],
            "repo_digests": image_info.get("RepoDigests", []),
            "platform": f"{image_info['Os']}/{image_info['Architecture']}",
        }

        client_build_log = run(
            ["docker", "build", "--pull=false", "--tag", client_tag,
             "--file", str(ROOT / "Python.Dockerfile"), str(ROOT)],
            timeout=900,
        )
        evidence["client_build_tail"] = client_build_log[-4000:]
        py_info = json.loads(run(["docker", "image", "inspect", client_tag]))[0]
        evidence["python_image_digest"] = py_info.get("RepoDigests", [])

        run(["docker", "network", "create", "--internal", network])
        created_network = True
        run(["docker", "volume", "create", volume])
        created_volume = True
        password = secrets.token_urlsafe(32)
        run(
            [
                "docker", "run", "--detach", "--name", container,
                "--network", network, "--network-alias", "pgcompat",
                "--mount", f"type=volume,source={volume},target=/var/lib/postgresql/data",
                "--env", "POSTGRES_USER=postgres", "--env", f"POSTGRES_PASSWORD={password}",
                "--env", "POSTGRES_DB=compatibility", tag,
            ]
        )
        created_container = True

        ready = False
        for _ in range(60):
            probe = subprocess.run(
                ["docker", "exec", container, "pg_isready", "-U", "postgres", "-d", "compatibility"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )
            if probe.returncode == 0:
                ready = True
                break
            time.sleep(2)
        if not ready:
            raise RuntimeError("isolated PostgreSQL did not become ready")

        sql_output = run(
            ["docker", "exec", "-i", container, "psql", "-X", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "compatibility", "-f", "-"],
            input_text=(ROOT / "extension-verification.sql").read_text(encoding="utf-8"),
        )
        evidence["extension_sql_output"] = sql_output

        dsn_env = [
            "--env", "PGHOST=pgcompat", "--env", "PGPORT=5432",
            "--env", "PGUSER=postgres", "--env", "PGDATABASE=compatibility",
            "--env", f"PGPASSWORD={password}",
        ]
        client_output = run(
            [
                "docker", "run", "--rm", "--network", network,
                "--mount", f"type=bind,source={ROOT},target=/experiment,readonly",
                "--workdir", "/experiment", *dsn_env, client_tag,
                "python", "verify_ed25519.py",
            ],
            timeout=900,
        )
        evidence["client_json"] = json.loads(client_output)
        evidence["python_version"] = run(
            ["docker", "run", "--rm", client_tag, "python", "--version"]
        ).strip()
        evidence["result"] = evidence["client_json"]["result"]
        evidence["test_exit_code"] = 0
        evidence["skipped"] = 0
        evidence["failed"] = evidence["client_json"]["failed"]
    except Exception as exc:
        evidence["error"] = f"{type(exc).__name__}: {exc}"
        evidence["traceback"] = traceback.format_exc()
        evidence["test_exit_code"] = 1
    finally:
        # Stop/delete only this run's container and volume, created after explicit collision checks.
        if created_container:
            log_result = subprocess.run(
                ["docker", "logs", container], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                encoding="utf-8", errors="replace", check=False,
            )
            evidence["postgres_logs_tail"] = log_result.stdout[-6000:]
            subprocess.run(["docker", "stop", container], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run(["docker", "rm", container], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if created_volume:
            subprocess.run(["docker", "volume", "rm", volume], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if created_network:
            subprocess.run(["docker", "network", "rm", network], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    output = json.dumps(evidence, sort_keys=True, indent=2)
    (ROOT / "test-summary.json").write_text(output + "\n", encoding="utf-8")
    print(output)
    sys.exit(0 if evidence["result"] == "PASS" else 1)


if __name__ == "__main__":
    main()

