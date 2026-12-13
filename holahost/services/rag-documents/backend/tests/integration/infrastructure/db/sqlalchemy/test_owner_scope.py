"""`SqlAlchemyOwnerScope` against a real Postgres, under the unprivileged role: what a
transaction scoped through it reaches, and what one that was never scoped cannot.

Asked in raw SQL wherever the point is that the block is Postgres row-level security and
not something a repository does.
"""

from __future__ import annotations

import pytest
from holahost_sqlalchemy import SqlAlchemyUnitOfWork
from sqlalchemy import create_engine
from tests._support.builders import make_document_with_chunks
from tests._support.db import AsOwner

from application.ports.exceptions import IntegrityError
from domain.value_objects.document_id import DocumentId
from infrastructure.db.sqlalchemy import schema
from infrastructure.db.sqlalchemy.documents_repo import SqlAlchemyDocumentsRepo

pytestmark = pytest.mark.integration


@pytest.fixture
def repo(uow: SqlAlchemyUnitOfWork) -> SqlAlchemyDocumentsRepo:
    return SqlAlchemyDocumentsRepo(uow)


def _is_visible(uow: SqlAlchemyUnitOfWork, document_id: DocumentId) -> bool:
    """Whether the open transaction can see the document's row — a raw `SELECT`, with no
    repository method in the way."""
    row = (
        uow.connection()
        .execute(schema.documents.select().where(schema.documents.c.id == document_id))
        .mappings()
        .one_or_none()
    )
    return row is not None


def test_a_scoped_transaction_sees_its_owner_s_rows(
    uow: SqlAlchemyUnitOfWork, repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner
) -> None:
    document = make_document_with_chunks(owner="victim")
    with as_owner("victim"):
        repo.add(document)

    with as_owner("victim"):
        assert _is_visible(uow, document.id)


def test_another_owner_s_row_is_invisible_even_via_raw_sql(
    uow: SqlAlchemyUnitOfWork, repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner
) -> None:
    """Proves the block is Postgres RLS, not something living in a repository's code: a
    raw `SELECT` bypassing every repository method cannot see another owner's row once the
    transaction is scoped to a different owner."""
    document = make_document_with_chunks(owner="victim")
    with as_owner("victim"):
        repo.add(document)

    with as_owner("attacker"):
        assert not _is_visible(uow, document.id)


def test_an_unscoped_transaction_sees_no_rows(
    uow: SqlAlchemyUnitOfWork, repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner
) -> None:
    """Fails closed: a transaction that never binds an owner sees nothing at all, not
    everything — what a use case that forgot `owner_scope.bind(...)` gets.

    The transaction right after a scoped one, on the pool's same connection: the scope
    was that transaction's, and went with its commit."""
    document = make_document_with_chunks(owner="victim")
    with as_owner("victim"):
        repo.add(document)

    with uow:
        assert not _is_visible(uow, document.id)
        assert uow.connection().execute(schema.documents.select()).mappings().all() == []


def test_an_unscoped_transaction_can_write_nothing(
    repo: SqlAlchemyDocumentsRepo, uow: SqlAlchemyUnitOfWork, as_owner: AsOwner
) -> None:
    """The other half of failing closed: with no owner bound the policy's `WITH CHECK`
    has nothing a new row's owner could equal."""
    document = make_document_with_chunks(owner="victim")
    with pytest.raises(IntegrityError), uow:
        repo.add(document)

    with as_owner("victim"):
        assert repo.get(document.id) is None


def test_the_scope_ends_with_a_transaction_that_was_rolled_back(
    uow: SqlAlchemyUnitOfWork, repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner
) -> None:
    """Why a retried transaction binds again: the rollback took the scope with it."""
    document = make_document_with_chunks(owner="victim")
    with as_owner("victim"):
        repo.add(document)

    with pytest.raises(RuntimeError, match="boom"), as_owner("victim"):
        raise RuntimeError("boom")

    with uow:
        assert not _is_visible(uow, document.id)


def test_superuser_connection_bypasses_rls(
    repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner, superuser_dsn: str
) -> None:
    """The one thing RLS cannot close, `FORCE` included: a true
    superuser connection sees every row regardless of policy. This is why
    integration tests run as the unprivileged `rag_documents_app` role (conftest.py)
    — proving the boundary is real, not assumed, and confirming why it matters that
    the deployed app role must never be a superuser."""
    document = make_document_with_chunks(owner="victim")
    with as_owner("victim"):
        repo.add(document)

    engine = create_engine(superuser_dsn)
    with engine.connect() as conn:
        # No owner bound at all — a superuser doesn't need one.
        row = (
            conn.execute(schema.documents.select().where(schema.documents.c.id == document.id))
            .mappings()
            .one_or_none()
        )
    engine.dispose()
    assert row is not None
