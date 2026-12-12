"""Unit tests for Research Phase 3 — Workstream P3-D: Residual Evidence Hygiene."""

from app.engine.native.evidence.semantics import (
    has_scope_or_qualifier_mismatch,
    is_non_propositional_or_walkthrough,
    verify_sentence_opposition,
)
from app.engine.native.synthesis.claim_extractor import (
    NativeClaimExtractor,
    _is_meaningful_claim_sentence,
)
from app.engine.native.evidence.models import EvidencePassage, EvidenceSource, SourceType
from app.engine.native.synthesis.text_preprocessor import preprocess_evidence_text


def test_engine_scope_guards_cover_blackhole_example_and_federated() -> None:
    """BLACKHOLE, EXAMPLE, and FEDERATED engine references prevent cross-engine false contradictions."""
    assert has_scope_or_qualifier_mismatch(
        "The BLACKHOLE storage engine acts as a black hole that discards written rows.",
        "InnoDB supports ACID transactions with full redo logging.",
    )
    assert has_scope_or_qualifier_mismatch(
        "The EXAMPLE storage engine serves as a stub template that accepts zero data.",
        "InnoDB writes rows to tablespace pages on disk.",
    )
    assert has_scope_or_qualifier_mismatch(
        "The FEDERATED storage engine accesses data from a remote MySQL server without local storage.",
        "MyISAM stores non-transactional tables directly in local MYD files.",
    )


def test_show_engines_kv_noise_stripped_and_rejected() -> None:
    """SHOW ENGINES key-value table noise is stripped in preprocessing and rejected from claims/opposition."""
    raw = (
        "*************************** 7. row ***************************\n"
        "Engine: BLACKHOLE\n"
        "Support: YES\n"
        "Comment: /dev/null storage engine (anything you write to it disappears)\n"
        "Transactions: NO\n"
        "XA: NO\n"
        "Savepoints: NO\n"
        "Support: YES Comment: /dev/null storage engine (anything you write to it disappears) Transactions: NO XA: NO Savepoints: NO\n"
        "PostgreSQL MVCC ensures readers do not block writers and writers do not block readers.\n"
    )
    cleaned = preprocess_evidence_text(raw)
    assert "Savepoints: NO" not in cleaned.cleaned_text
    assert "/dev/null storage engine" not in cleaned.cleaned_text
    assert "PostgreSQL MVCC ensures readers do not block writers" in cleaned.cleaned_text

    kv_line = "Support: YES Comment: /dev/null storage engine (anything you write to it disappears) Transactions: NO XA: NO Savepoints: NO"
    assert is_non_propositional_or_walkthrough(kv_line) is True


def test_anaphoric_alternative_engine_negation_not_false_contradiction() -> None:
    """Anaphoric indefinite negations ('Some other ... do not support it.') do not trigger false opposition."""
    opp, _reason = verify_sentence_opposition(
        "InnoDB supports savepoints and multi-version row transactions.",
        "Some other database products, and some other MySQL storage engines, do not support it.",
    )
    assert opp is False

    # Genuine same-subject contradiction MUST remain detected
    genuine, _ = verify_sentence_opposition(
        "InnoDB supports ACID transactions and crash recovery.",
        "InnoDB does not support ACID transactions or crash recovery.",
    )
    assert genuine is True

    genuine_ant, _ = verify_sentence_opposition(
        "PostgreSQL increases concurrent read throughput with snapshot isolation.",
        "PostgreSQL decreases concurrent read throughput under excessive contention.",
    )
    assert genuine_ant is True


def test_residual_pdf_fragments_filtered_while_valid_claims_preserved() -> None:
    """Residual FAQ answers, T1/T2 walkthroughs, NP-only bullets, and long Section A.2 pointers are excluded."""
    noisy_fragments = [
        "No. InnoDB is the default storage engine for new tables in MySQL 8.4.",
        "T1 acquires an exclusive row lock while T2 waits for transaction commit.",
        "Transaction two is now waiting for the row lock held by transaction one.",
        "In the example above, the second query remains blocked until rollback.",
        "Optional disk-backed operation for data durability.",
        "For answers to common questions about InnoDB transactions and table locking behavior across workloads, see Section A.2, MySQL 8.4 Reference Manual.",
    ]
    for frag in noisy_fragments:
        assert _is_meaningful_claim_sentence(frag) is False, f"Expected noise filtered: {frag}"
        if "Optional disk-backed" not in frag:
            assert is_non_propositional_or_walkthrough(frag) is True

    valid_claims = [
        "InnoDB maintains a buffer pool that caches table and index data in main memory to accelerate read operations.",
        "PostgreSQL supports Multiversion Concurrency Control (MVCC) so consistent snapshot reads avoid blocking concurrent writes.",
    ]
    for vc in valid_claims:
        assert _is_meaningful_claim_sentence(vc) is True, f"Valid claim falsely filtered: {vc}"
        assert is_non_propositional_or_walkthrough(vc) is False

    extractor = NativeClaimExtractor(is_offline=True)
    passage = EvidencePassage(
        evidence_id="ev_mix_hygiene",
        text="\n\n".join(noisy_fragments + valid_claims),
        source=EvidenceSource(source_type=SourceType.LOCAL_DOCUMENT, title="MySQL Manual", domain="local_vault"),
        query="storage engine transactions",
    )
    claims = extractor.extract_claims([passage])
    texts = [c.claim_text for c in claims]
    assert any("buffer pool" in t for t in texts)
    assert any("Multiversion Concurrency Control" in t for t in texts)
    assert not any("Optional disk-backed" in t for t in texts)
    assert not any("Transaction two is now waiting" in t for t in texts)
    assert not any("In the example above" in t for t in texts)
    assert not any("see Section A.2" in t for t in texts)
