"""Generate Ed25519 signatures in Python and verify them in live PostgreSQL."""

import json
import sys
from pathlib import Path

import psycopg
import cryptography
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey


VERIFY_SQL = (
    "SELECT CASE WHEN octet_length(%s::bytea) = 64 AND octet_length(%s::bytea) = 32 "
    "THEN pgsodium.crypto_sign_verify_detached(%s::bytea, %s::bytea, %s::bytea) "
    "ELSE false END"
)
RAW_VERIFY_SQL = "SELECT pgsodium.crypto_sign_verify_detached(%s::bytea, %s::bytea, %s::bytea)"
VECTOR = json.loads((Path(__file__).parent / "deterministic-test-vector.json").read_text(encoding="utf-8"))
RFC_PUBLIC = bytes.fromhex(VECTOR["public_key_hex"])
RFC_SIGNATURE = bytes.fromhex(VECTOR["signature_hex"])
RFC_MESSAGE = bytes.fromhex(VECTOR["message_hex"])


def raw_public(private_key: Ed25519PrivateKey) -> bytes:
    return private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )


def pg_verify(connection: psycopg.Connection, signature: bytes, message: bytes, public_key: bytes):
    try:
        with connection.cursor() as cursor:
            cursor.execute(VERIFY_SQL, (signature, public_key, signature, message, public_key))
            return {"result": cursor.fetchone()[0], "sqlstate": None, "error": None}
    except psycopg.Error as exc:
        return {"result": None, "sqlstate": exc.sqlstate, "error": exc.__class__.__name__}


def pg_verify_raw(connection: psycopg.Connection, signature: bytes, message: bytes, public_key: bytes):
    try:
        with connection.cursor() as cursor:
            cursor.execute(RAW_VERIFY_SQL, (signature, message, public_key))
            return {"result": cursor.fetchone()[0], "sqlstate": None, "error": None}
    except psycopg.Error as exc:
        return {"result": None, "sqlstate": exc.sqlstate, "error": exc.__class__.__name__}


def require_denied(name: str, outcome: dict, results: list) -> None:
    # NULL is also non-authorizing under PostgreSQL's three-valued boolean rules.
    rejected = outcome["result"] is not True or outcome["sqlstate"] is not None
    results.append({"test": name, "passed": rejected, **outcome})
    if not rejected:
        raise AssertionError(f"{name} was not rejected")


def main() -> None:
    tests = []

    # RFC 8032 public vector: never persist its corresponding private seed.
    Ed25519PublicKey.from_public_bytes(RFC_PUBLIC).verify(RFC_SIGNATURE, RFC_MESSAGE)
    assert len(RFC_PUBLIC) == 32 and len(RFC_SIGNATURE) == 64

    # Independently generated ephemeral keypair and exact binary message.
    ephemeral_private = Ed25519PrivateKey.generate()
    ephemeral_public = raw_public(ephemeral_private)
    message = b"Storm AI pgsodium Ed25519 compatibility v1\x00binary\xffpayload"
    signature = ephemeral_private.sign(message)
    wrong_public = raw_public(Ed25519PrivateKey.generate())
    assert len(ephemeral_public) == 32 and len(signature) == 64

    # Empty conninfo deliberately uses libpq's PGHOST/PGPASSWORD environment values.
    with psycopg.connect("", autocommit=True) as connection:
        version = connection.execute(
            "SELECT current_setting('server_version'), current_setting('server_version_num')"
        ).fetchone()
        extensions = connection.execute(
            "SELECT extname, extversion FROM pg_catalog.pg_extension "
            "WHERE extname IN ('vector', 'pgsodium') ORDER BY extname"
        ).fetchall()
        api = connection.execute(
            "SELECT ns.nspname, p.proname, pg_catalog.pg_get_function_identity_arguments(p.oid), "
            "pg_catalog.pg_get_function_result(p.oid) "
            "FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace ns ON ns.oid=p.pronamespace "
            "WHERE ns.nspname='pgsodium' AND p.proname='crypto_sign_verify_detached'"
        ).fetchall()

        assert version[0].startswith("16.")
        assert {row[0] for row in extensions} == {"pgsodium", "vector"}
        assert len(api) == 1 and api[0][0:2] == ("pgsodium", "crypto_sign_verify_detached")
        assert api[0][2] == "sig bytea, message bytea, key bytea"
        assert api[0][3] == "boolean"

        rfc_result = pg_verify(connection, RFC_SIGNATURE, RFC_MESSAGE, RFC_PUBLIC)
        assert rfc_result["result"] is True, rfc_result
        tests.append({"test": "RFC8032 public deterministic vector", "passed": True, **rfc_result})
        rfc_bad_signature = bytes([RFC_SIGNATURE[0] ^ 1]) + RFC_SIGNATURE[1:]
        require_denied("RFC8032 vector signature mutation", pg_verify(connection, rfc_bad_signature, RFC_MESSAGE, RFC_PUBLIC), tests)

        positive = pg_verify(connection, signature, message, ephemeral_public)
        assert positive["result"] is True, positive
        tests.append({"test": "Python ephemeral signature accepted", "passed": True, **positive})

        require_denied("modified message", pg_verify(connection, signature, message[:-1] + b"!", ephemeral_public), tests)
        modified_signature = bytes([signature[0] ^ 1]) + signature[1:]
        require_denied("modified signature", pg_verify(connection, modified_signature, message, ephemeral_public), tests)
        require_denied("wrong public key", pg_verify(connection, signature, message, wrong_public), tests)
        raw_short_signature = pg_verify_raw(connection, signature[:-1], message, ephemeral_public)
        raw_short_public_key = pg_verify_raw(connection, signature, message, ephemeral_public[:-1])
        require_denied("guarded malformed signature length", pg_verify(connection, signature[:-1], message, ephemeral_public), tests)
        require_denied("guarded malformed public key length", pg_verify(connection, signature, message, ephemeral_public[:-1]), tests)

        summary = {
            "result": "PASS",
            "python": {"version": sys.version.split()[0], "cryptography": cryptography.__version__, "psycopg": psycopg.__version__},
            "postgres": {"version": version[0], "version_num": version[1]},
            "extensions": [{"name": row[0], "version": row[1]} for row in extensions],
            "function": {
                "schema": api[0][0],
                "name": api[0][1],
                "identity_arguments": api[0][2],
                "return_type": api[0][3],
            },
            "raw_api_malformed_length_observations": {
                "63_byte_signature": raw_short_signature,
                "31_byte_public_key": raw_short_public_key,
            },
            "encoding": {
                "python": "cryptography Ed25519PrivateKey.sign(bytes)",
                "public_key": "Encoding.Raw/PublicFormat.Raw; 32 bytes",
                "signature": "detached raw bytes; 64 bytes",
                "postgres": "psycopg binary parameters -> bytea; no text/hex conversion",
                "message_hex": message.hex(),
                "public_key_hex": ephemeral_public.hex(),
                "signature_hex": signature.hex(),
                "rfc8032_message_hex": RFC_MESSAGE.hex(),
                "rfc8032_public_key_hex": RFC_PUBLIC.hex(),
                "rfc8032_signature_hex": RFC_SIGNATURE.hex(),
            },
            "tests": tests,
            "passed": sum(bool(test["passed"]) for test in tests),
            "failed": sum(not test["passed"] for test in tests),
            "skipped": 0,
        }
        print(json.dumps(summary, sort_keys=True, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(json.dumps({"result": "FAIL", "error": type(exc).__name__, "message": str(exc)}, sort_keys=True))
        sys.exit(1)

