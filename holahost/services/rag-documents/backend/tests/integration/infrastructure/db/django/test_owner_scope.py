"""`DjangoOwnerScope` against a real Postgres, under the unprivileged role — the same
cases as `sqlalchemy/test_owner_scope.py` holds the SQLAlchemy adapter to: what a
transaction scoped through it reaches, and what one that was never scoped cannot.

Asked in raw SQL wherever the point is that the block is Postgres row-level security and
not something a repository does.

The adapters are imported inside fixtures rather than at the top: they import the ORM's
models, which exist only once Django is set up — and `django_app` is what sets it up.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from holahost_django import DjangoUnitOfWork
from holahost_http import ASGIApp
from sqlalchemy import create_engine
from tests._support.builders import make_document_with_chunks
from tests._support.db import AsOwner, owner_transaction

from application.ports.exceptions import IntegrityError
from domain.value_objects.document_id import DocumentId
from domain.value_objects.owner_subject import OwnerSubject
from infrastructure.db.sqlalchemy import schema

if TYPE_CHECKING:
    from infrastructure.db.django.documents_repo import DjangoDocumentsRepo

pytestmark = pytest.mark.integration


@pytest.fixture
def uow(django_app: ASGIApp) -> DjangoUnitOfWork:
    """Shadows the suite's SQLAlchemy `uow` for this module: every test here runs on
    Django's connection."""
    del django_app  # depended on for what it sets up, not for the application
    return DjangoUnitOfWork()


@pytest.fixture
def as_owner(uow: DjangoUnitOfWork) -> AsOwner:
    """Shadows the suite's SQLAlchemy `as_owner`, as `uow` above does."""
    from infrastructure.db.django.owner_scope import DjangoOwnerScope

    scope = DjangoOwnerScope(uow)
    return lambda owner: owner_transaction(uow, scope, owner)


@pytest.fixture
def repo(django_app: ASGIApp) -> DjangoDocumentsRepo:
    del django_app  # depended on for what it sets up, not for the application
    from infrastructure.db.django.documents_repo import DjangoDocumentsRepo

    return DjangoDocumentsRepo()


def _is_visible(uow: DjangoUnitOfWork, document_id: DocumentId) -> bool:
    """Whether the open transaction can see the document's row — a raw `SELECT`, with no
    repository method and no ORM in the way."""
    with uow.connection().cursor() as cursor:
        cursor.execute("SELECT count(*) FROM documents WHERE id = %s", [document_id])
        row = cursor.fetchone()
    assert row is not None
    return int(row[0]) > 0


def test_a_scoped_transaction_sees_its_owner_s_rows(
    uow: DjangoUnitOfWork, repo: DjangoDocumentsRepo, as_owner: AsOwner
) -> None:
    document = make_document_with_chunks(owner="victim")
    with as_owner("victim"):
        repo.add(document)

    with as_owner("victim"):
        assert _is_visible(uow, document.id)


def test_another_owner_s_row_is_invisible_even_via_raw_sql(
    uow: DjangoUnitOfWork, repo: DjangoDocumentsRepo, as_owner: AsOwner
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
    uow: DjangoUnitOfWork, repo: DjangoDocumentsRepo, as_owner: AsOwner
) -> None:
    """Fails closed: a transaction that never binds an owner sees nothing at all, not
    everything — what a use case that forgot `owner_scope.bind(...)` gets.

    The transaction right after a scoped one: the scope was that transaction's, and went
    with its commit."""
    document = make_document_with_chunks(owner="victim")
    with as_owner("victim"):
        repo.add(document)

    with uow:
        assert not _is_visible(uow, document.id)


def test_an_unscoped_transaction_can_write_nothing(
    repo: DjangoDocumentsRepo, uow: DjangoUnitOfWork, as_owner: AsOwner
) -> None:
    """The other half of failing closed: with no owner bound the policy's `WITH CHECK`
    has nothing a new row's owner could equal."""
    document = make_document_with_chunks(owner="victim")
    with pytest.raises(IntegrityError), uow:
        repo.add(document)

    with as_owner("victim"):
        assert repo.get(document.id) is None


def test_the_scope_ends_with_a_transaction_that_was_rolled_back(
    uow: DjangoUnitOfWork, repo: DjangoDocumentsRepo, as_owner: AsOwner
) -> None:
    """Why a retried transaction binds again: the rollback took the scope with it."""
    document = make_document_with_chunks(owner="victim")
    with as_owner("victim"):
        repo.add(document)

    with pytest.raises(RuntimeError, match="boom"), as_owner("victim"):
        raise RuntimeError("boom")

    with uow:
        assert not _is_visible(uow, document.id)


def test_binding_outside_a_unit_of_work_is_refused(uow: DjangoUnitOfWork) -> None:
    """Outside `with uow:` there is no transaction for a scope to belong to: on Django's
    autocommit connection the setting would be bound and dropped in one statement."""
    from infrastructure.db.django.owner_scope import DjangoOwnerScope

    with pytest.raises(RuntimeError, match="no active transaction"):
        DjangoOwnerScope(uow).bind(OwnerSubject("victim"))


def test_superuser_connection_bypasses_rls(
    repo: DjangoDocumentsRepo, as_owner: AsOwner, superuser_dsn: str
) -> None:
    """The one thing RLS cannot close, `FORCE` included: a true superuser connection sees
    every row regardless of policy — which is why the application must never be one."""
    document = make_document_with_chunks(owner="victim")
    with as_owner("victim"):
        repo.add(document)

    engine = create_engine(superuser_dsn)
    with engine.connect() as conn:
        row = (
            conn.execute(schema.documents.select().where(schema.documents.c.id == document.id))
            .mappings()
            .one_or_none()
        )
    engine.dispose()
    assert row is not None
