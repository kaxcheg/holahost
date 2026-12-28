"""`SqlAlchemyDocumentsRepo` against a real Postgres, under the unprivileged role.

The adapter knows no owner: every transaction here is scoped the way a use case scopes its
own (`as_owner`), and what another owner can and cannot reach is then Postgres row-level
security's doing, not the adapter's. The scope itself is `test_owner_scope.py`'s.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Literal

import pytest
from holahost_sqlalchemy import SqlAlchemyUnitOfWork
from sqlalchemy import event
from tests._support.builders import make_chunk, make_document_with_chunks
from tests._support.db import AsOwner, await_blocked_advisory_lock, build_test_uow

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
from infrastructure.db.sqlalchemy import documents_repo as documents_repo_module
from infrastructure.db.sqlalchemy import schema
from infrastructure.db.sqlalchemy.documents_repo import SqlAlchemyDocumentsRepo
from infrastructure.db.sqlalchemy.owner_scope import SqlAlchemyOwnerScope

pytestmark = pytest.mark.integration


@pytest.fixture
def repo(uow: SqlAlchemyUnitOfWork) -> SqlAlchemyDocumentsRepo:
    return SqlAlchemyDocumentsRepo(uow)


def _pending_document(*, owner: str) -> Document:
    """A new document, as the request that accepts an upload builds it: no chunks yet."""
    return Document.create(
        DocumentId.new(),
        OwnerSubject(owner),
        DocumentName("Guidebook.pdf"),
        MimeType("application/pdf"),
    )


def _replace_under_lock(repo: DocumentsRepo, document_id: DocumentId) -> None:
    """What a replacement does to a document inside its transaction: read it under lock,
    submit a new upload under a new name, write it back."""
    held = repo.get(document_id, lock=True)
    assert held is not None
    held.submit(DocumentName("Renamed.pdf"))
    repo.update(held)


def _chunk_rows(uow: SqlAlchemyUnitOfWork, document_id: DocumentId) -> list[object]:
    """Reads `chunks` rows directly, bypassing the repo's own SQL. Inside a scoped
    transaction, like any other statement: RLS applies to this raw query too."""
    return list(
        uow.connection()
        .execute(schema.chunks.select().where(schema.chunks.c.document_id == document_id))
        .mappings()
        .all()
    )


def test_add_then_get_roundtrips(
    uow: SqlAlchemyUnitOfWork, repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner
) -> None:
    document = make_document_with_chunks(owner="user-1", chunk_count=2)
    with as_owner("user-1"):
        repo.add(document)
    with as_owner("user-1"):
        fetched = repo.get(document.id)
    assert fetched is not None
    assert fetched.id == document.id
    assert fetched.name.value == document.name.value
    assert fetched.chunk_count == 2
    assert fetched.chunks is None  # a plain read never loads chunk contents back
    with as_owner("user-1"):
        assert len(_chunk_rows(uow, document.id)) == 2


def test_get_by_wrong_owner_returns_none(repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner) -> None:
    document = make_document_with_chunks(owner="user-1")
    with as_owner("user-1"):
        repo.add(document)

    with as_owner("someone-else"):
        fetched = repo.get(document.id)
    assert fetched is None


def test_a_pending_document_is_stored_with_no_chunks(
    uow: SqlAlchemyUnitOfWork, repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner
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
        assert _chunk_rows(uow, document.id) == []


def test_update_without_chunks_leaves_them_untouched(
    uow: SqlAlchemyUnitOfWork, repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner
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
        assert len(_chunk_rows(uow, document.id)) == 2


def test_update_replaces_chunks_when_given(
    uow: SqlAlchemyUnitOfWork, repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner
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
        assert len(_chunk_rows(uow, document.id)) == 3


@pytest.mark.parametrize(
    "failure",
    [
        IndexingFailure("TooManyChunksError", {"limit": 500, "actual": 731}),
        IndexingFailure("DocumentParseError"),  # no details: stored as '{}', not NULL
    ],
)
def test_a_failed_upload_roundtrips_with_its_reason(
    repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner, failure: IndexingFailure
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
    repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner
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
    uow: SqlAlchemyUnitOfWork,
    repo: SqlAlchemyDocumentsRepo,
    as_owner: AsOwner,
) -> None:
    """A batch far smaller than the document, so the last one is partial: five chunks in
    batches of two are three statements, and all five rows."""
    monkeypatch.setattr(documents_repo_module, "CHUNK_INSERT_BATCH", 2)
    document = make_document_with_chunks(owner="user-1", chunk_count=5)
    chunk_inserts: list[str] = []

    def record(
        conn: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        many: bool,
    ) -> None:
        if statement.startswith("INSERT INTO chunks"):
            chunk_inserts.append(statement)

    with as_owner("user-1"):
        connection = uow.connection()
        event.listen(connection, "before_cursor_execute", record)
        try:
            repo.add(document)
        finally:
            event.remove(connection, "before_cursor_execute", record)

    assert len(chunk_inserts) == 3
    with as_owner("user-1"):
        rows = _chunk_rows(uow, document.id)
    assert sorted(row["idx"] for row in rows) == [0, 1, 2, 3, 4]  # type: ignore[index]


def test_update_by_wrong_owner_raises_not_found(
    repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner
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
    repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner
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
    uow: SqlAlchemyUnitOfWork, repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner
) -> None:
    document = make_document_with_chunks(owner="user-1", chunk_count=2)
    with as_owner("user-1"):
        repo.add(document)
        repo.delete(document.id)

    with as_owner("user-1"):
        fetched = repo.get(document.id)
        assert len(_chunk_rows(uow, document.id)) == 0
    assert fetched is None


def test_lock_true_returns_the_document(repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner) -> None:
    document = make_document_with_chunks(owner="user-1")
    with as_owner("user-1"):
        repo.add(document)
    with as_owner("user-1"):
        fetched = repo.get(document.id, lock=True)
    assert fetched is not None


class TestTheLockIsOnTheDocumentSIdentifier:
    """`get(lock=True)` has to wait for a transaction that is still *creating* the
    document — whose row nobody else can see yet — so that what it then reads is final:
    the document, or the fact that there is none. A lock on the row alone cannot give
    that; there is no row to wait on. Two connections, because one cannot wait on itself.

    The same lock serves a document that exists: a locking read waits for the transaction
    holding it, and reads what that one committed — the lock is taken by a statement of its
    own, and under READ COMMITTED the read after it takes a snapshot of its own. No lock on
    the row is taken besides.
    """

    def _read_while(
        self,
        pg_dsn: str,
        document_id: DocumentId,
        *,
        first: Callable[[SqlAlchemyDocumentsRepo], None],
        then: Literal["commit", "rollback"],
    ) -> tuple[bool, list[Document | None], list[BaseException]]:
        """Do `first` in one transaction; while it is open, read the document under lock
        from another connection; then end the first — committing or rolling back.

        Returns whether the read came to wait for the first transaction (as Postgres
        itself reports it, not as a sleep suggests), what it read once it could, and what
        it raised if it could not.

        The first transaction is ended on every path out of here, a failed assertion
        included: left open, it would hold `documents` against the `TRUNCATE` the suite
        cleans up with, and that waits without a timeout.
        """
        holder = build_test_uow(pg_dsn, pool_size=1)
        result: list[Document | None] = []
        errors: list[BaseException] = []

        def read() -> None:
            reader = build_test_uow(pg_dsn, pool_size=1)
            try:
                with reader:
                    SqlAlchemyOwnerScope(reader).bind(OwnerSubject("user-1"))
                    result.append(SqlAlchemyDocumentsRepo(reader).get(document_id, lock=True))
            except Exception as error:  # handed to the test, which asserts on it
                errors.append(error)
            finally:
                reader.dispose()

        thread = threading.Thread(target=read)
        holder.__enter__()
        ended = False
        try:
            SqlAlchemyOwnerScope(holder).bind(OwnerSubject("user-1"))
            first(SqlAlchemyDocumentsRepo(holder))

            thread.start()
            waited = await_blocked_advisory_lock(pg_dsn)

            if then == "commit":
                holder.__exit__(None, None, None)
            else:
                boom = RuntimeError("the request failed after writing the document")
                holder.__exit__(RuntimeError, boom, None)
            ended = True
        finally:
            if not ended:
                aborted = RuntimeError("the test failed before ending the transaction")
                holder.__exit__(RuntimeError, aborted, None)
            if thread.ident is not None:
                thread.join(timeout=10)
            holder.dispose()

        assert not thread.is_alive()
        return waited, result, errors

    def test_a_locking_read_waits_for_the_creating_transaction_and_then_sees_the_document(
        self, pg_dsn: str
    ) -> None:
        document = _pending_document(owner="user-1")

        waited, result, errors = self._read_while(
            pg_dsn, document.id, first=lambda repo: repo.add(document), then="commit"
        )

        assert errors == []
        assert waited, "the read did not wait for the creating transaction"
        assert result[0] is not None
        assert result[0].id == document.id

    def test_a_locking_read_sees_no_document_once_the_creating_transaction_rolls_back(
        self, pg_dsn: str
    ) -> None:
        document = _pending_document(owner="user-1")

        waited, result, errors = self._read_while(
            pg_dsn, document.id, first=lambda repo: repo.add(document), then="rollback"
        )

        assert errors == []
        assert waited, "the read did not wait for the creating transaction"
        assert result == [None]

    def test_a_locking_read_that_outwaits_the_lock_wait_is_a_conflict(
        self, pg_dsn: str, repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner
    ) -> None:
        """`lock_timeout` cuts the wait short and rolls the reader back over a conflict:
        retried whole — never waited out as a database that is away."""
        document = make_document_with_chunks(owner="user-1")
        with as_owner("user-1"):
            repo.add(document)

        holder = build_test_uow(pg_dsn, pool_size=1)
        reader = build_test_uow(pg_dsn, pool_size=1)
        holder.__enter__()
        try:
            SqlAlchemyOwnerScope(holder).bind(OwnerSubject("user-1"))
            SqlAlchemyDocumentsRepo(holder).get(document.id, lock=True)
            with pytest.raises(ConcurrentUpdateError), reader:
                SqlAlchemyOwnerScope(reader).bind(OwnerSubject("user-1"))
                SqlAlchemyDocumentsRepo(reader).get(document.id, lock=True)
        finally:
            holder.__exit__(None, None, None)
            holder.dispose()
            reader.dispose()

    def test_another_owner_s_locking_read_of_the_identifier_does_not_wait(
        self, pg_dsn: str, repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner
    ) -> None:
        """The lock is the document's as its owner's transactions take it. Another owner
        who knows the identifier gets no document from row-level security — and no wait
        from the lock either: their read or delete neither waits on the owner's writes nor,
        holding the lock in turn, holds those up."""
        document = make_document_with_chunks(owner="user-1")
        with as_owner("user-1"):
            repo.add(document)

        holder = build_test_uow(pg_dsn, pool_size=1)
        stranger = build_test_uow(pg_dsn, pool_size=1)
        holder.__enter__()
        try:
            SqlAlchemyOwnerScope(holder).bind(OwnerSubject("user-1"))
            SqlAlchemyDocumentsRepo(holder).get(document.id, lock=True)
            with stranger:
                SqlAlchemyOwnerScope(stranger).bind(OwnerSubject("user-2"))
                seen = SqlAlchemyDocumentsRepo(stranger).get(document.id, lock=True)
        finally:
            holder.__exit__(None, None, None)
            holder.dispose()
            stranger.dispose()

        assert seen is None

    def test_a_locking_read_waits_for_the_holder_and_then_sees_what_it_committed(
        self, pg_dsn: str, repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner
    ) -> None:
        document = make_document_with_chunks(owner="user-1")
        with as_owner("user-1"):
            repo.add(document)

        waited, result, errors = self._read_while(
            pg_dsn,
            document.id,
            first=lambda held: _replace_under_lock(held, document.id),
            then="commit",
        )

        assert errors == []
        assert waited, "the read did not wait for the transaction holding the document"
        assert result[0] is not None
        assert (result[0].version, result[0].name) == (2, DocumentName("Renamed.pdf"))


def test_add_of_another_owner_s_document_raises_integrity_error(
    repo: SqlAlchemyDocumentsRepo, as_owner: AsOwner
) -> None:
    """The adapter has no owner to compare a document's with, so what refuses a document
    written into someone else's scope is the policy's `WITH CHECK`: a
    `psycopg.errors.InsufficientPrivilege`, which `translate_db_errors()` turns into
    `IntegrityError` — a defect, as the port declares, since a use case binds the very
    owner it builds the document for."""
    document = make_document_with_chunks(owner="someone-else")
    with pytest.raises(IntegrityError), as_owner("user-1"):
        repo.add(document)

    with as_owner("someone-else"):
        assert repo.get(document.id) is None
