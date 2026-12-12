"""Criterion-specific semantic matching helpers for AXIOM comparative synthesis and coverage.

Separates application-level security, authorization, and multi-tenant data isolation
from database transaction isolation and concurrency-control mechanisms so generic
lexical overlap around tokens like "isolation" or "access" does not cross boundaries.
"""

import re
from typing import Iterable, Set, Tuple

# Dimension classifiers
_SECURITY_TENANT_DIM_KEYWORDS: Tuple[str, ...] = (
    "tenant",
    "access control",
    "rbac",
    "privilege",
    "authorization",
    "row-level security",
    "row security",
    "rls",
)

_SECURITY_ARCH_DIM_KEYWORDS: Tuple[str, ...] = (
    "privacy",
    "attack surface",
    "security architecture",
    "vulnerab",
    "encrypt",
    "failure mode",
)

_TRANSACTION_ACID_DIM_KEYWORDS: Tuple[str, ...] = (
    "acid",
    "transaction",
    "mvcc",
    "isolation level",
    "isolation levels",
)

# Application security, authorization, RBAC, RLS, and tenant-isolation phrases (Concept Group A)
SECURITY_TENANT_CONCEPT_PHRASES: Tuple[str, ...] = (
    "rls",
    "row-level security",
    "row level security",
    "row security",
    "enable row level security",
    "create policy",
    "security policy",
    "security policies",
    "rls policy",
    "rls policies",
    "access policy",
    "access policies",
    "rbac",
    "role-based access control",
    "role based access control",
    "access control",
    "access restriction",
    "access restrictions",
    "privilege",
    "privileges",
    "grant",
    "grants",
    "revoke",
    "revokes",
    "permission",
    "permissions",
    "user permission",
    "user permissions",
    "least privilege",
    "least-privilege",
    "authorization",
    "authentication",
    "client authentication",
    "pg_hba",
    "pguser",
    "credential",
    "credentials",
    "tenant",
    "tenants",
    "multi-tenant",
    "multitenant",
    "cross-tenant",
    "tenant isolation",
    "tenant-specific",
    "tenant boundary",
    "tenant boundaries",
    "tenant data",
    "tenant-data",
    "tenant access",
    "schema-level isolation",
    "schema isolation",
    "separate schema",
    "per-tenant schema",
    "database-level isolation",
    "database-level tenant isolation",
    "database isolation",
    "create role",
    "database role",
    "database roles",
    "user role",
    "user roles",
    "roles and privileges",
    "role privilege",
    "role privileges",
    "role membership",
    "set role",
)

# Security architecture, encryption, privacy, vulnerability & security-monitoring phrases
SECURITY_ARCHITECTURE_CONCEPT_PHRASES: Tuple[str, ...] = (
    "encrypt",
    "encryption",
    "encrypted",
    "decrypt",
    "aes",
    "aes256",
    "tls",
    "ssl",
    "openssl",
    "gssapi",
    "keyring",
    "keyring_hashicorp",
    "vault",
    "certificate",
    "certificates",
    "ca_path",
    "cipher",
    "ciphers",
    "pgcrypto",
    "cve",
    "man-in-the-middle",
    "buffer-stuffing",
    "attack",
    "attacks",
    "attack surface",
    "attack surfaces",
    "vulnerability",
    "vulnerabilities",
    "exploit",
    "exploits",
    "breach",
    "privacy",
    "data-at-rest",
    "data-in-transit",
    "in transit",
    "eavesdropping",
    "impersonation",
    "mitm",
    "security mistake",
    "security mistakes",
    "security flaw",
    "security hardening",
    "security monitoring",
    "security audit",
    "security auditing",
    "intrusion detection",
    "audit log",
    "audit logging",
    "pgaudit",
    "secure deployment",
    "hardening",
    "misuse",
)

# Transaction isolation & concurrency-control phrases (Concept Group B)
TRANSACTION_ISOLATION_CONCEPT_PHRASES: Tuple[str, ...] = (
    "acid",
    "atomicity",
    "consistency",
    "durability",
    "mvcc",
    "snapshot",
    "snapshot isolation",
    "transaction snapshot",
    "transaction snapshots",
    "serializable",
    "repeatable read",
    "read committed",
    "read uncommitted",
    "phantom",
    "phantom read",
    "dirty read",
    "non-repeatable read",
    "commit",
    "rollback",
    "fsync",
    "fdatasync",
    "wal",
    "redo log",
    "redo",
    "consistent read",
    "transaction isolation",
    "isolation level",
    "isolation levels",
    "write conflict",
    "write conflicts",
    "locking",
    "deadlock",
    "deadlocks",
    "concurrency control",
)

# Context words that disambiguate generic nouns ("role", "policy") in security/tenant prose
_SECURITY_CONTEXT_WORDS: Tuple[str, ...] = (
    "access control",
    "access restriction",
    "access restrictions",
    "access policy",
    "access policies",
    "security",
    "privilege",
    "privileges",
    "grant",
    "grants",
    "revoke",
    "permission",
    "permissions",
    "tenant",
    "tenants",
    "authorization",
    "authentication",
    "rls",
    "rbac",
    "row-level",
    "row level",
    "pg_hba",
)


def _compile_phrase_pattern(phrases: Iterable[str]) -> re.Pattern[str]:
    ordered = sorted(set(phrases), key=len, reverse=True)
    joined = "|".join(re.escape(p) for p in ordered)
    return re.compile(rf"\b(?:{joined})\b", re.IGNORECASE)


_SECURITY_TENANT_RE = _compile_phrase_pattern(SECURITY_TENANT_CONCEPT_PHRASES)
_SECURITY_ARCH_RE = _compile_phrase_pattern(SECURITY_ARCHITECTURE_CONCEPT_PHRASES)
_TRANSACTION_ISOLATION_RE = _compile_phrase_pattern(TRANSACTION_ISOLATION_CONCEPT_PHRASES)
_SECURITY_CONTEXT_RE = _compile_phrase_pattern(_SECURITY_CONTEXT_WORDS)
_ROLE_OR_POLICY_RE = re.compile(r"\b(?:roles?|polic(?:y|ies))\b", re.IGNORECASE)
_SECURITY_RISK_RE = re.compile(
    r"\b(?:vulnerabilit\w*|exploits?|attacks?|attack surface|breaches?|misconfigur\w*|"
    r"insecure|compromis\w*|unauthori[sz]ed|privilege escalation|injection|data leaks?|"
    r"security (?:weakness|flaw|failure|misconfiguration)|authentication failure|"
    r"authorization failure|access[- ]control bypass|tenant[- ]isolation failure|"
    r"cross[- ]tenant (?:access|exposure|leak))\b",
    re.IGNORECASE,
)


def is_security_tenant_criterion(dim_name: str) -> bool:
    """Return True if the criterion evaluates application security, RBAC/RLS, or tenant isolation."""
    low = (dim_name or "").lower()
    return any(k in low for k in _SECURITY_TENANT_DIM_KEYWORDS)


def is_security_architecture_criterion(dim_name: str) -> bool:
    """Return True if the criterion evaluates encryption, attack surfaces, or security hardening."""
    low = (dim_name or "").lower()
    return any(k in low for k in _SECURITY_ARCH_DIM_KEYWORDS)


def is_security_vulnerability_criterion(dim_name: str) -> bool:
    """Identify criteria requiring concrete security-risk or failure-mode evidence."""
    low = (dim_name or "").lower()
    return "vulnerab" in low or "failure mode" in low


def has_security_vulnerability_evidence(text: str) -> bool:
    """Require a concrete security risk in an individual sentence, not elsewhere in a chunk."""
    if not text:
        return False
    sentences = re.split(r"(?<=[.!?;])\s+", text)
    return any(_SECURITY_RISK_RE.search(sentence) for sentence in sentences)


def is_transaction_acid_criterion(dim_name: str) -> bool:
    """Return True if the criterion evaluates ACID transactions or SQL transaction isolation levels."""
    low = (dim_name or "").lower()
    if any(k in low for k in _TRANSACTION_ACID_DIM_KEYWORDS):
        return True
    # Only treat bare "isolation" as transaction isolation when not a security/tenant dimension.
    return "isolation" in low and not is_security_tenant_criterion(low) and "security" not in low


def has_security_tenant_concept(text: str) -> bool:
    """Return True when text establishes application security, authorization, RBAC/RLS, or tenant boundaries.

    Bare "isolation", "access", "control", "role", or "policy" alone does not qualify.
    """
    if not text:
        return False
    if _SECURITY_TENANT_RE.search(text):
        return True
    if _ROLE_OR_POLICY_RE.search(text) and _SECURITY_CONTEXT_RE.search(text):
        return True
    return False


def has_security_architecture_concept(text: str) -> bool:
    """Return True when text establishes encryption, attack surfaces, vulnerabilities, or security auditing/monitoring.

    Transaction serialization-failure monitoring, deadlocks, and concurrency blocking do NOT qualify.
    """
    if not text:
        return False
    return bool(_SECURITY_ARCH_RE.search(text))


def has_transaction_isolation_concept(text: str) -> bool:
    """Return True when text discusses transaction isolation levels, MVCC, snapshots, or locking."""
    if not text:
        return False
    return bool(_TRANSACTION_ISOLATION_RE.search(text))


def security_tenant_excluded_direct_tokens() -> Set[str]:
    """Tokens in security/tenant criterion names that are too ambiguous for unguarded token matching."""
    return {"isolation", "access", "control", "role", "roles", "policy", "policies"}


def security_architecture_excluded_direct_tokens() -> Set[str]:
    """Tokens in security-architecture criterion names too ambiguous without explicit security context."""
    return {"security", "architecture", "privacy", "failure", "failures", "mode", "modes", "surface", "surfaces", "monitoring"}
