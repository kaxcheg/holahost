"""`DjangoDocumentsRepo` against a real Postgres — the same contract, case for case, as
`sqlalchemy/test_documents_repo.py` holds the SQLAlchemy adapter to.

Run on the database the FastAPI stack's migrations built and the Django stack took over
(`django_app`), under the unprivileged role. The adapter knows no owner: every transaction
here is scoped the way a use case scopes its own (`as_owner`), and what another owner can
and cannot reach is then Postgres row-level security's doing, not the adapter's. The scope
itself is `test_owner_scope.py`'s.

The adapters are imported inside fixtures rather than at the top: they import the ORM's
models, which exist only once Django is set up — and `django_app` is what sets it up.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

import pytest
from holahost_django import DjangoUnitOfWork
from holahost_http import ASGIApp
from tests._support.builders import make_chunk, make_document_with_chunks
from tests._support.db import (
    AsOwner,
    await_blocked_advisory_lock,
    build_test_uow,
    owner_transaction,
)

from application.exceptions import NotFoundError
from application.ports.exceptions import ConcurrentUpdateError, IntegrityError
from application.ports.repos import DocumentsRepo
from domain.entities.document import Document
from domain.value_objects.document_id import DocumentId
from domain.value_objects.document_name import DocumentName
from domain.value_objects.document_status import DocumentStatus
from domain.value_objects.indexing_failure import IndexingFailure
from domain.value_objects.mime_type import MimeType
from domain.value_objects.owner_subject import OwnerSubject

if TYPE_CHECKING:
    from infrastructure.db.django.documents_repo import DjangoDocumentsRepo

pytestmark = pytest.mark.integration


def _pending_document(*, owner: str) -> Document:
    """A new document, as the request that accepts an upload builds it: no chunks yet."""
    return Document.create(
        DocumentId.new(),
        OwnerSubject(owner),
        DocumentName("Guidebook.pdf"),
        MimeType("application/pdf"),
    )


@pytest.fixture
def uow(django_app: ASGIApp) -> DjangoUnitOfWork:
    """Shadows the suite's SQLAlchemy `uow` for this module: every test here runs on
    Django's connection."""
    del django_app  # depended on for what it sets up, not for the application
    return DjangoUnitOfWork()


@pytest.fixture
def as_owner(uow: DjangoUnitOfWork) -> AsOwner:
    """Shadows the suite's SQLAlchemy `as_owner`, as `uow` above does: the scope is bound
    through this stack's adapter, on Django's connection."""
    from infrastructure.db.django.owner_scope import DjangoOwnerScope

    scope = DjangoOwnerScope(uow)
    return lambda owner: owner_transaction(uow, scope, owner)


@pytest.fixture
def repo(django_app: ASGIApp) -> DjangoDocumentsRepo:
    """Takes no unit of work: the ORM runs on the thread's connection, in the transaction
    `as_owner` opens around each call."""
    del django_app  # depended on for what it sets up, not for the application
    from infrastructure.db.django.documents_repo import DjangoDocumentsRepo

    return DjangoDocumentsRepo()


def _chunk_count(uow: DjangoUnitOfWork, document_id: DocumentId) -> int:
    """Counts `chunks` rows directly, bypassing the repo's own queries. Inside a scoped
    transaction, like any other statement: RLS applies to this raw query too."""
    with uow.connection().cursor() as cursor:
        cursor.execute("SELECT count(*) FROM chunks WHERE document_id = %s", [document_id])
        row = cursor.fetchone()
    assert row is not None
    return int(row[0])


def test_add_then_get_roundtrips(
    uow: DjangoUnitOfWork, repo: DjangoDocumentsRepo, as_owner: AsOwner
) -> None:
    document = make_document_with_chunks(owner="user-1", chunk_count=2)
    with as_owner("user-1"):
        repo.add(document)
    with as_owner("user-1"):
        fetched = repo.get(document.id)
    assert fetched is not None
    assert fetched.id == document.id
    assert fetched.name.value == document.name.value
    assert fetched.mime_type == document.mime_type
    assert fetched.chunk_count == 2
    assert fetched.created_at == document.created_at
    assert fetched.updated_at == document.updated_at
    assert fetched.chunks is None  # a plain read never loads chunk contents back
    with as_owner("user-1"):
        assert _chunk_count(uow, document.id) == 2


def test_get_by_wrong_owner_returns_none(repo: DjangoDocumentsRepo, as_owner: AsOwner) -> None:
    document = make_document_with_chunks(owner="user-1")
    with as_owner("user-1"):
        repo.add(document)

    with as_owner("someone-else"):
        fetched = repo.get(document.id)
    assert fetched is None


def test_a_pending_document_is_stored_with_no_chunks(
    uow: DjangoUnitOfWork, repo: DjangoDocumentsRepo, as_owner: AsOwner
) -> None:
    document = _pending_document(owner="user-1")
    with as_owner("user-1"):
        repo.add(document)

    with as_owner("user-1"):
        fetched = repo.get(document.id)
        assert fetched is not None
        assert fetched.status is DocumentStatus.PENDING
        assert (fetched.version, fetched.attempts, fetched.chunk_count) == (1, 0, 0)
        assert fetched.failure is None
        assert _chunk_count(uow, document.id) == 0


def test_update_without_chunks_leaves_them_untouched(
    uow: DjangoUnitOfWork, repo: DjangoDocumentsRepo, as_owner: AsOwner
) -> None:
    document = make_document_with_chunks(owner="user-1", name="Original.pdf", chunk_count=2)
    with as_owner("user-1"):
        repo.add(document)

    with as_owner("user-1"):
        fetched = repo.get(document.id, lock=True)
        assert fetched is not None
        assert fetched.chunks is None  # what a read returns, and what `submit` leaves
        fetched.submit(DocumentName("Renamed.pdf"))
        repo.update(fetched)

    with as_owner("user-1"):
        refetched = repo.get(document.id)
        assert refetched is not None
        assert refetched.name.value == "Renamed.pdf"
        assert refetched.status is DocumentStatus.PENDING
        assert refetched.version == 2
        # What a search serves is as it was: the new upload has not been indexed.
        assert refetched.chunk_count == 2
        assert _chunk_count(uow, document.id) == 2


def test_update_replaces_chunks_when_given(
    uow: DjangoUnitOfWork, repo: DjangoDocumentsRepo, as_owner: AsOwner
) -> None:
    document = make_document_with_chunks(owner="user-1", chunk_count=2)
    with as_owner("user-1"):
        repo.add(document)

    new_chunks = [make_chunk(document_id=document.id, index=i) for i in range(3)]
    with as_owner("user-1"):
        fetched = repo.get(document.id, lock=True)
        assert fetched is not None
        fetched.submit()
        fetched.complete(fetched.version, MimeType("text/plain"), new_chunks)
        repo.update(fetched)

    with as_owner("user-1"):
        refetched = repo.get(document.id)
        assert refetched is not None
        assert refetched.status is DocumentStatus.INDEXED
        assert refetched.mime_type.value == "text/plain"
        assert refetched.chunk_count == 3
        assert _chunk_count(uow, document.id) == 3


@pytest.mark.parametrize(
    "failure",
    [
        IndexingFailure("TooManyChunksError", {"limit": 500, "actual": 731}),
        IndexingFailure("DocumentParseError"),  # no details: stored as '{}', not NULL
    ],
)
def test_a_failed_upload_roundtrips_with_its_reason(
    repo: DjangoDocumentsRepo, as_owner: AsOwner, failure: IndexingFailure
) -> None:
    document = _pending_document(owner="user-1")
    with as_owner("user-1"):
        repo.add(document)

    with as_owner("user-1"):
        fetched = repo.get(document.id, lock=True)
        assert fetched is not None
        fetched.start_attempt(fetched.version)
        fetched.fail(fetched.version, failure)
        repo.update(fetched)

    with as_owner("user-1"):
        refetched = repo.get(document.id)
    assert refetched is not None
    assert refetched.status is DocumentStatus.FAILED
    assert refetched.attempts == 1
    assert refetched.failure == failure


def test_a_new_upload_clears_the_stored_failure(
    repo: DjangoDocumentsRepo, as_owner: AsOwner
) -> None:
    document = _pending_document(owner="user-1")
    document.fail(document.version, IndexingFailure("EmptyDocumentError", {"min_chars": 200}))
    with as_owner("user-1"):
        repo.add(document)

    with as_owner("user-1"):
        fetched = repo.get(document.id, lock=True)
        assert fetched is not None
        fetched.submit()
        repo.update(fetched)

    with as_owner("user-1"):
        refetched = repo.get(document.id)
    assert refetched is not None
    assert refetched.status is DocumentStatus.PENDING
    assert refetched.failure is None


def test_chunks_are_inserted_in_batches_and_none_is_lost(
    monkeypatch: pytest.MonkeyPatch,
    uow: DjangoUnitOfWork,
    repo: DjangoDocumentsRepo,
    as_owner: AsOwner,
) -> None:
    """A batch far smaller than the document, so the last one is partial: five chunks in
    batches of two are three statements, and all five rows."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from infrastructure.db.django import documents_repo as documents_repo_module

    monkeypatch.setattr(documents_repo_module, "CHUNK_INSERT_BATCH", 2)
    document = make_document_with_chunks(owner="user-1", chunk_count=5)

    with as_owner("user-1"), CaptureQueriesContext(connection) as queries:
        repo.add(document)

    chunk_inserts = [q for q in queries.captured_queries if 'INSERT INTO "chunks"' in q["sql"]]
    assert len(chunk_inserts) == 3
    with as_owner("user-1"), uow.connection().cursor() as cursor:
        cursor.execute("SELECT idx FROM chunks WHERE document_id = %s", [document.id])
        indexes = sorted(row[0] for row in cursor.fetchall())
    assert indexes == [0, 1, 2, 3, 4]


def test_update_by_wrong_owner_raises_not_found(
    repo: DjangoDocumentsRepo, as_owner: AsOwner
) -> None:
    """The `WHERE id = ...` matches 0 rows in a transaction scoped to a different owner —
    proving the block is Postgres's, not a pre-check the caller could have skipped."""
    victim_document = make_document_with_chunks(owner="victim", name="Original.pdf")
    with as_owner("victim"):
        repo.add(victim_document)

    forged = Document.from_repo(
        id=victim_document.id,
        owner=OwnerSubject("attacker"),
        name=DocumentName("Hacked.pdf"),
        mime_type=victim_document.mime_type,
        chunk_count=victim_document.chunk_count,
        status=victim_document.status,
        failure=victim_document.failure,
        version=victim_document.version,
        attempts=victim_document.attempts,
        created_at=victim_document.created_at,
        updated_at=victim_document.updated_at,
    )
    with pytest.raises(NotFoundError), as_owner("attacker"):
        repo.update(forged)

    with as_owner("victim"):
        fetched = repo.get(victim_document.id)
    assert fetched is not None
    assert fetched.name.value == "Original.pdf"


def test_delete_by_wrong_owner_raises_not_found(
    repo: DjangoDocumentsRepo, as_owner: AsOwner
) -> None:
    document = make_document_with_chunks(owner="user-1")
    with as_owner("user-1"):
        repo.add(document)

    with pytest.raises(NotFoundError), as_owner("someone-else"):
        repo.delete(document.id)

    with as_owner("user-1"):
        fetched = repo.get(document.id)
    assert fetched is not None


def test_delete_by_owner_removes_it_and_cascades_chunks(
    uow: DjangoUnitOfWork, repo: DjangoDocumentsRepo, as_owner: AsOwner
) -> None:
    """The cascade is the database's: the adapter issues one DELETE on `documents`, and
    the model tells the ORM to leave the chunks alone (`DO_NOTHING`)."""
    document = make_document_with_chunks(owner="user-1", chunk_count=2)
    with as_owner("user-1"):
        repo.add(document)
        repo.delete(document.id)

    with as_owner("user-1"):
        fetched = repo.get(document.id)
        assert _chunk_count(uow, document.id) == 0
    assert fetched is None


def test_lock_true_returns_the_document(repo: DjangoDocumentsRepo, as_owner: AsOwner) -> None:
    document = make_document_with_chunks(owner="user-1")
    with as_owner("user-1"):
        repo.add(document)
    with as_owner("user-1"):
        fetched = repo.get(document.id, lock=True)
    assert fetched is not None


class TestTheLockIsOnTheDocumentSIdentifier:
    """`get(lock=True)` has to wait for a transaction that is still *creating* the
    document, so that what it then reads is final — and, for a document that exists, for
    the transaction holding it, reading what that one committed (see the SQLAlchemy peer of
    this class).

    Here each test crosses the stacks — one creates, the other reads — because that is
    the case the lock is for: an upload one stack's application accepted is indexed by
    whichever stack's worker picks the task up, and the two wait on each other only if
    they derive the same lock from the same identifier.
    """

    def test_a_sqlalchemy_read_waits_for_a_document_django_is_creating(
        self, uow: DjangoUnitOfWork, repo: DjangoDocumentsRepo, pg_dsn: str
    ) -> None:
        from infrastructure.db.django.owner_scope import DjangoOwnerScope
        from infrastructure.db.sqlalchemy.documents_repo import SqlAlchemyDocumentsRepo
        from infrastructure.db.sqlalchemy.owner_scope import SqlAlchemyOwnerScope

        document = _pending_document(owner="user-1")
        result: list[Document | None] = []
        errors: list[BaseException] = []

        def read() -> None:
            reader = build_test_uow(pg_dsn, pool_size=1)
            try:
                with reader:
                    SqlAlchemyOwnerScope(reader).bind(OwnerSubject("user-1"))
                    result.append(SqlAlchemyDocumentsRepo(reader).get(document.id, lock=True))
            except Exception as error:  # handed to the test, which asserts on it
                errors.append(error)
            finally:
                reader.dispose()

        thread = threading.Thread(target=read)
        uow.__enter__()
        ended = False
        try:
            DjangoOwnerScope(uow).bind(OwnerSubject("user-1"))
            repo.add(document)

            thread.start()
            # As Postgres itself reports it, not as a sleep suggests.
            waited = await_blocked_advisory_lock(pg_dsn)

            uow.__exit__(None, None, None)  # commit
            ended = True
        finally:
            # Ended on every path: left open, it would hold `documents` against the
            # `TRUNCATE` the suite cleans up with, which waits without a timeout.
            if not ended:
                aborted = RuntimeError("the test failed before ending the transaction")
                uow.__exit__(RuntimeError, aborted, None)
            if thread.ident is not None:
                thread.join(timeout=10)

        assert not thread.is_alive()
        assert errors == []
        assert waited, "the read did not wait for the creating transaction"
        assert result[0] is not None
        assert result[0].id == document.id

    def test_a_django_read_waits_for_a_document_sqlalchemy_is_creating(
        self, repo: DjangoDocumentsRepo, pg_dsn: str
    ) -> None:
        from django.db import connection

        from infrastructure.db.django.owner_scope import DjangoOwnerScope
        from infrastructure.db.sqlalchemy.documents_repo import SqlAlchemyDocumentsRepo
        from infrastructure.db.sqlalchemy.owner_scope import SqlAlchemyOwnerScope

        document = _pending_document(owner="user-1")
        result: list[Document | None] = []
        errors: list[BaseException] = []

        def read() -> None:
            # A thread of its own has a Django connection of its own, and has to give it
            # back when it is done.
            reader = DjangoUnitOfWork()
            try:
                with reader:
                    DjangoOwnerScope(reader).bind(OwnerSubject("user-1"))
                    result.append(repo.get(document.id, lock=True))
            except Exception as error:  # handed to the test, which asserts on it
                errors.append(error)
            finally:
                connection.close()

        thread = threading.Thread(target=read)
        creator = build_test_uow(pg_dsn, pool_size=1)
        creator.__enter__()
        ended = False
        try:
            SqlAlchemyOwnerScope(creator).bind(OwnerSubject("user-1"))
            SqlAlchemyDocumentsRepo(creator).add(document)

            thread.start()
            # As Postgres itself reports it, not as a sleep suggests.
            waited = await_blocked_advisory_lock(pg_dsn)

            creator.__exit__(None, None, None)  # commit
            ended = True
        finally:
            if not ended:
                aborted = RuntimeError("the test failed before ending the transaction")
                creator.__exit__(RuntimeError, aborted, None)
            if thread.ident is not None:
                thread.join(timeout=10)
            creator.dispose()

        assert not thread.is_alive()
        assert errors == []
        assert waited, "the read did not wait for the creating transaction"
        assert result[0] is not None
        assert result[0].id == document.id

    def test_a_django_read_that_outwaits_the_lock_wait_is_a_conflict(
        self, repo: DjangoDocumentsRepo, as_owner: AsOwner, pg_dsn: str
    ) -> None:
        """`lock_timeout` cuts the wait short and rolls the reader back over a conflict,
        as under the SQLAlchemy stack."""
        from infrastructure.db.django.owner_scope import DjangoOwnerScope
        from infrastructure.db.sqlalchemy.documents_repo import SqlAlchemyDocumentsRepo
        from infrastructure.db.sqlalchemy.owner_scope import SqlAlchemyOwnerScope

        document = make_document_with_chunks(owner="user-1")
        with as_owner("user-1"):
            repo.add(document)

        holder = build_test_uow(pg_dsn, pool_size=1)
        holder.__enter__()
        try:
            SqlAlchemyOwnerScope(holder).bind(OwnerSubject("user-1"))
            SqlAlchemyDocumentsRepo(holder).get(document.id, lock=True)
            reader = DjangoUnitOfWork()
            with pytest.raises(ConcurrentUpdateError), reader:
                DjangoOwnerScope(reader).bind(OwnerSubject("user-1"))
                repo.get(document.id, lock=True)
        finally:
            holder.__exit__(None, None, None)
            holder.dispose()

    def test_another_owner_s_django_read_does_not_wait_for_what_sqlalchemy_holds(
        self, repo: DjangoDocumentsRepo, as_owner: AsOwner, pg_dsn: str
    ) -> None:
        """The lock is the document's as its owner's transactions take it, on either
        stack: another owner who knows the identifier gets no document and no wait."""
        from infrastructure.db.django.owner_scope import DjangoOwnerScope
        from infrastructure.db.sqlalchemy.documents_repo import SqlAlchemyDocumentsRepo
        from infrastructure.db.sqlalchemy.owner_scope import SqlAlchemyOwnerScope

        document = make_document_with_chunks(owner="user-1")
        with as_owner("user-1"):
            repo.add(document)

        holder = build_test_uow(pg_dsn, pool_size=1)
        holder.__enter__()
        try:
            SqlAlchemyOwnerScope(holder).bind(OwnerSubject("user-1"))
            SqlAlchemyDocumentsRepo(holder).get(document.id, lock=True)
            stranger = DjangoUnitOfWork()
            with stranger:
                DjangoOwnerScope(stranger).bind(OwnerSubject("user-2"))
                seen = repo.get(document.id, lock=True)
        finally:
            holder.__exit__(None, None, None)
            holder.dispose()

        assert seen is None

    def test_a_sqlalchemy_read_waits_for_a_document_django_holds(
        self, uow: DjangoUnitOfWork, repo: DjangoDocumentsRepo, as_owner: AsOwner, pg_dsn: str
    ) -> None:
        from infrastructure.db.django.owner_scope import DjangoOwnerScope
        from infrastructure.db.sqlalchemy.documents_repo import SqlAlchemyDocumentsRepo
        from infrastructure.db.sqlalchemy.owner_scope import SqlAlchemyOwnerScope

        document = make_document_with_chunks(owner="user-1")
        with as_owner("user-1"):
            repo.add(document)
        result: list[Document | None] = []
        errors: list[BaseException] = []

        def read() -> None:
            reader = build_test_uow(pg_dsn, pool_size=1)
            try:
                with reader:
                    SqlAlchemyOwnerScope(reader).bind(OwnerSubject("user-1"))
                    result.append(SqlAlchemyDocumentsRepo(reader).get(document.id, lock=True))
            except Exception as error:  # handed to the test, which asserts on it
                errors.append(error)
            finally:
                reader.dispose()

        thread = threading.Thread(target=read)
        uow.__enter__()
        ended = False
        try:
            DjangoOwnerScope(uow).bind(OwnerSubject("user-1"))
            _replace_under_lock(repo, document.id)

            thread.start()
            waited = await_blocked_advisory_lock(pg_dsn)

            uow.__exit__(None, None, None)  # commit
            ended = True
        finally:
            if not ended:
                aborted = RuntimeError("the test failed before ending the transaction")
                uow.__exit__(RuntimeError, aborted, None)
            if thread.ident is not None:
                thread.join(timeout=10)

        assert not thread.is_alive()
        assert errors == []
        assert waited, "the read did not wait for the transaction holding the document"
        assert result[0] is not None
        assert (result[0].version, result[0].name) == (2, DocumentName("Renamed.pdf"))

    def test_a_django_read_waits_for_a_document_sqlalchemy_holds(
        self, repo: DjangoDocumentsRepo, as_owner: AsOwner, pg_dsn: str
    ) -> None:
        from django.db import connection

        from infrastructure.db.django.owner_scope import DjangoOwnerScope
        from infrastructure.db.sqlalchemy.documents_repo import SqlAlchemyDocumentsRepo
        from infrastructure.db.sqlalchemy.owner_scope import SqlAlchemyOwnerScope

        document = make_document_with_chunks(owner="user-1")
        with as_owner("user-1"):
            repo.add(document)
        result: list[Document | None] = []
        errors: list[BaseException] = []

        def read() -> None:
            # A thread of its own has a Django connection of its own, and has to give it
            # back when it is done.
            reader = DjangoUnitOfWork()
            try:
                with reader:
                    DjangoOwnerScope(reader).bind(OwnerSubject("user-1"))
                    result.append(repo.get(document.id, lock=True))
            except Exception as error:  # handed to the test, which asserts on it
                errors.append(error)
            finally:
                connection.close()

        thread = threading.Thread(target=read)
        holder = build_test_uow(pg_dsn, pool_size=1)
        holder.__enter__()
        ended = False
        try:
            SqlAlchemyOwnerScope(holder).bind(OwnerSubject("user-1"))
            _replace_under_lock(SqlAlchemyDocumentsRepo(holder), document.id)

            thread.start()
            waited = await_blocked_advisory_lock(pg_dsn)

            holder.__exit__(None, None, None)  # commit
            ended = True
        finally:
            if not ended:
                aborted = RuntimeError("the test failed before ending the transaction")
                holder.__exit__(RuntimeError, aborted, None)
            if thread.ident is not None:
                thread.join(timeout=10)
            holder.dispose()

        assert not thread.is_alive()
        assert errors == []
        assert waited, "the read did not wait for the transaction holding the document"
        assert result[0] is not None
        assert (result[0].version, result[0].name) == (2, DocumentName("Renamed.pdf"))


def _replace_under_lock(repo: DocumentsRepo, document_id: DocumentId) -> None:
    """What a replacement does to a document inside its transaction: read it under lock,
    submit a new upload under a new name, write it back."""
    held = repo.get(document_id, lock=True)
    assert held is not None
    held.submit(DocumentName("Renamed.pdf"))
    repo.update(held)


def test_add_of_another_owner_s_document_raises_integrity_error(
    repo: DjangoDocumentsRepo, as_owner: AsOwner
) -> None:
    """The adapter has no owner to compare a document's with, so what refuses a document
    written into someone else's scope is the policy's `WITH CHECK`: a
    `psycopg.errors.InsufficientPrivilege` behind a `django.db.ProgrammingError`, which
    `translate_db_errors()` turns into `IntegrityError` — a defect, as the port declares,
    since a use case binds the very owner it builds the document for."""
    document = make_document_with_chunks(owner="someone-else")
    with pytest.raises(IntegrityError), as_owner("user-1"):
        repo.add(document)

    with as_owner("someone-else"):
        assert repo.get(document.id) is None


def test_what_one_stack_wrote_the_other_reads(
    repo: DjangoDocumentsRepo, as_owner: AsOwner, pg_dsn: str
) -> None:
    """The two adapters share the rows, not just the table definitions: a document the
    Django adapter stored is the same document to the SQLAlchemy one."""
    from infrastructure.db.sqlalchemy.documents_repo import SqlAlchemyDocumentsRepo
    from infrastructure.db.sqlalchemy.owner_scope import SqlAlchemyOwnerScope

    document = make_document_with_chunks(owner="user-1", chunk_count=2)
    with as_owner("user-1"):
        repo.add(document)

    other_uow = build_test_uow(pg_dsn)
    try:
        with owner_transaction(other_uow, SqlAlchemyOwnerScope(other_uow), "user-1"):
            fetched = SqlAlchemyDocumentsRepo(other_uow).get(document.id)
    finally:
        other_uow.dispose()

    assert fetched is not None
    assert fetched.name == document.name
    assert fetched.chunk_count == 2
    assert fetched.created_at == document.created_at
