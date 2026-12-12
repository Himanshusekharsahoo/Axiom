"""Regression coverage for workspace-aware association relationship ownership."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from sqlalchemy import inspect
from sqlalchemy.sql import operators, visitors
from sqlalchemy.sql.elements import BinaryExpression

from app.db.models.documents import Document, DocumentProjectAssociation


def _equality_column_pairs(expression):
    pairs = set()
    for element in visitors.iterate(expression):
        if isinstance(element, BinaryExpression) and element.operator is operators.eq:
            left, right = element.left, element.right
            if hasattr(left, "table") and hasattr(right, "table"):
                pairs.add(frozenset(((left.table.name, left.key), (right.table.name, right.key))))
    return pairs


def test_association_relationships_have_explicit_workspace_sync_ownership():
    association_mapper = inspect(DocumentProjectAssociation)
    project_relationship = association_mapper.relationships.project
    document_relationship = association_mapper.relationships.document
    document_collection = inspect(Document).relationships.project_associations

    assert {(source.key, destination.key) for source, destination in project_relationship.synchronize_pairs} == {
        ("id", "project_id"),
    }
    assert {(source.key, destination.key) for source, destination in document_relationship.synchronize_pairs} == {
        ("workspace_id", "workspace_id"),
        ("id", "document_id"),
    }
    assert {(source.key, destination.key) for source, destination in document_collection.synchronize_pairs} == {
        ("workspace_id", "workspace_id"),
        ("id", "document_id"),
    }


def test_project_relationship_join_keeps_workspace_and_project_identity():
    join_pairs = _equality_column_pairs(
        inspect(DocumentProjectAssociation).relationships.project.primaryjoin
    )

    assert frozenset((("projects", "workspace_id"), ("document_project_associations", "workspace_id"))) in join_pairs
    assert frozenset((("projects", "id"), ("document_project_associations", "project_id"))) in join_pairs


def test_model_import_has_no_document_association_overlap_warning():
    script = """
import warnings
from sqlalchemy.exc import SAWarning
from sqlalchemy.orm import configure_mappers

with warnings.catch_warnings(record=True) as captured:
    warnings.simplefilter("always", SAWarning)
    import app.db.models.documents
    configure_mappers()
    overlap_warnings = [
        str(item.message)
        for item in captured
        if issubclass(item.category, SAWarning)
        and "DocumentProjectAssociation" in str(item.message)
        and "workspace_id" in str(item.message)
    ]
assert not overlap_warnings, overlap_warnings
"""
    repository_root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=repository_root,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
