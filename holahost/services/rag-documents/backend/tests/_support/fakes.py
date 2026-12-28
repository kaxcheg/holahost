"""Hand-written fakes for application-layer ports, used across use-case tests."""

from __future__ import annotations

from dataclasses import replace
from types import TracebackType

from holahost_http import RateLimitExceededError

from application.exceptions import IndexingUnavailableError
from application.ports.exceptions import IntegrityError
from application.ports.ingestion import TextFragment
from application.ports.sources import SourceFile
from application.ports.vector import SearchHit
from domain.entities.document import Document
from domain.value_objects.document_id import DocumentId
from domain.value_objects.embedding import Embedding
from domain.value_objects.mime_type import MimeType
from domain.value_objects.owner_subject import OwnerSubject

_DEFAULT_OWNER = OwnerSubject("user-123")  # matches every test command's owner in this suite


def _require_open_unit_of_work(port: str) -> None:
    """Fail loudly on a port call made outside an open ``UnitOfWork``.

    The rule these fakes exist to protect: every ``DocumentsRepo`` and ``VectorSearch``
    call runs inside an explicit ``with uow:``. Without this check a use case that
    dropped its ``with self.uow:`` would pass the whole unit suite and fail only against
    a real connection.
    """
    if not FakeUnitOfWork.any_open():
        raise AssertionError(
            f"{port} call outside an open UnitOfWork — every call must run "
            "inside an explicit `with uow:`"
        )


def _transaction_owner(port: str) -> OwnerSubject:
    """The owner the open transaction was scoped to — failing loudly when there is none.

    The second rule these fakes protect: a transaction is scoped with ``OwnerScope.bind``
    before anything in it touches a document, and scoped *again* in the next transaction.
    Against a real database a use case that forgot would fail closed — every document
    "not found" — which a unit suite built on fakes that knew the owner anyway would never
    notice.
    """
    _require_open_unit_of_work(port)
    owner = FakeUnitOfWork.scoped_owner()
    if owner is None:
        raise AssertionError(
            f"{port} call in a transaction no owner was bound to — every transaction "
            "begins with `owner_scope.bind(owner)`"
        )
    return owner


def _require_held(port: str, call: str, document_id: DocumentId) -> OwnerSubject:
    """The transaction's owner, once it is established that the transaction holds the
    document's lock — failing loudly when it does not.

    The third rule these fakes protect: a document is written — and its files touched —
    only by a transaction that took its lock, with `DocumentsRepo.get(..., lock=True)` or
    `DocumentsRepo.add`. The lock has to cover the read a write is decided on, so it is
    the reader's to take and no adapter checks it; a use case that decided on an unlocked
    read would pass a suite of fakes that did not check it either, and lose an update to
    the first concurrent request against a real database.
    """
    owner = _transaction_owner(port)
    if not FakeUnitOfWork.holds(document_id):
        raise AssertionError(
            f"{port}.{call}() of a document whose lock this transaction does not hold — "
            "a write follows `DocumentsRepo.get(..., lock=True)`, or `add`, in the same "
            "transaction"
        )
    return owner


def _count_unlocked_read(port: str) -> None:
    """Count one read made without a document's lock, failing loudly past what the open
    transaction accepts.

    The fourth rule these fakes protect: a transaction that holds no lock reads once. Under
    READ COMMITTED every statement takes a snapshot of its own, so two reads can disagree —
    a commit between them shows in the second only. A use case that accepts that says so
    where it opens the transaction (`FakeUnitOfWork(unlocked_reads=…)`); one that did it
    unawares would pass every test on fakes, which never commit in between.
    """
    if FakeUnitOfWork.holds_any():
        return
    if not FakeUnitOfWork.count_unlocked_read():
        raise AssertionError(
            f"{port}: a second read without a lock in one transaction — each sees a snapshot "
            "of its own; take the document's lock, or accept the difference with "
            "`FakeUnitOfWork(unlocked_reads=…)`"
        )


class FakeFileParser:
    """Returns a preset list of fragments, or raises a preset exception."""

    def __init__(
        self, fragments: list[TextFragment] | None = None, *, error: Exception | None = None
    ) -> None:
        self._fragments = fragments if fragments is not None else []
        self._error = error
        self.calls = 0

    def parse(self, content: bytes, mime_type: MimeType) -> list[TextFragment]:
        self.calls += 1
        if self._error is not None:
            raise self._error
        return self._fragments


class FakeTextChunker:
    """Returns its input fragments unchanged, unless a preset output is given."""

    def __init__(self, chunks: list[TextFragment] | None = None) -> None:
        self._chunks = chunks
        self.calls = 0

    def split(self, fragments: list[TextFragment]) -> list[TextFragment]:
        self.calls += 1
        return self._chunks if self._chunks is not None else fragments


class FakeEmbeddingModel:
    """Returns one preset embedding per input text, and for any query."""

    def __init__(self, embedding: Embedding) -> None:
        self._embedding = embedding
        # Call counters, so a test can assert an expensive port was never reached — the
        # only way to pin *ordering* rather than just the resulting exception.
        self.calls = 0

    def embed_texts(self, texts: list[str]) -> list[Embedding]:
        self.calls += 1
        return [self._embedding for _ in texts]

    def embed_query(self, text: str) -> Embedding:
        self.calls += 1
        return self._embedding


class FakeOwnerScope:
    """``OwnerScope`` fake: scopes the open ``FakeUnitOfWork`` and records every binding.

    ``bound`` has one entry per transaction a use case scoped, in order — which is how a
    test pins that a second transaction, or a retried one, was bound again.
    """

    def __init__(self) -> None:
        self.bound: list[OwnerSubject] = []

    def bind(self, owner: OwnerSubject) -> None:
        _require_open_unit_of_work("OwnerScope")
        FakeUnitOfWork.scope_to(owner)
        self.bound.append(owner)


class FakeDocumentsRepo:
    """In-memory ``DocumentsRepo``. Knows no owner, like the real adapters: every method
    acts within the owner the open transaction was scoped to, and refuses to run in one
    that was never scoped (``_transaction_owner``).

    No real RLS to simulate — the methods filter against the transaction's owner directly.
    """

    def __init__(self, documents: list[Document] | None = None) -> None:
        self._by_id: dict[DocumentId, Document] = {d.id: d for d in (documents or [])}
        self.added: list[Document] = []
        self.updated: list[Document] = []
        self.deleted: list[DocumentId] = []

    def add(self, document: Document) -> None:
        owner = _transaction_owner("DocumentsRepo")
        assert document.owner == owner, "add() of another owner's document"
        FakeUnitOfWork.hold(document.id)
        self._by_id[document.id] = document
        self.added.append(document)

    def get(self, document_id: DocumentId, *, lock: bool = False) -> Document | None:
        owner = _transaction_owner("DocumentsRepo")
        if lock:
            # Whether or not the document is there to read, as the real lock is on the
            # identifier: what follows may be a write of a document someone just created.
            FakeUnitOfWork.hold(document_id)
        else:
            _count_unlocked_read("DocumentsRepo.get")
        document = self._by_id.get(document_id)
        if document is None or document.owner != owner:
            return None
        # A copy, and without the chunks — what a real read returns. Handing out the
        # stored object itself would keep whatever a use case did to it in a transaction
        # that then rolled back, and its retry would start from there.
        return replace(document, chunks=None)

    def update(self, document: Document) -> None:
        owner = _require_held("DocumentsRepo", "update", document.id)
        assert document.owner == owner, "update() of another owner's document"
        self._by_id[document.id] = document
        self.updated.append(document)

    def delete(self, document_id: DocumentId) -> None:
        _require_held("DocumentsRepo", "delete", document_id)
        self._by_id.pop(document_id, None)
        self.deleted.append(document_id)


class FakeDocumentSources:
    """In-memory ``DocumentSources``. Knows no owner, like the real adapters: every method
    acts within the owner the open transaction was scoped to, and refuses to run in one
    that was never scoped, or that does not hold the document's lock (``_require_held``) —
    the port takes no lock of its own and is ordered by the document's.

    ``files`` is what is stored, by ``(document_id, version)`` — read directly by a test
    to pin what a use case left behind, with no transaction needed.
    """

    def __init__(self) -> None:
        self.files: dict[tuple[DocumentId, int], SourceFile] = {}
        self._owners: dict[tuple[DocumentId, int], OwnerSubject] = {}

    def seed(
        self,
        document_id: DocumentId,
        version: int,
        source: SourceFile,
        *,
        owner: OwnerSubject = _DEFAULT_OWNER,
    ) -> None:
        """A file stored before the test starts — a test's arrangement, as the documents
        handed to `FakeDocumentsRepo` are: no transaction, no lock, nothing a use case
        could do."""
        self.files[(document_id, version)] = source
        self._owners[(document_id, version)] = owner

    def put(self, document_id: DocumentId, version: int, source: SourceFile) -> None:
        owner = _require_held("DocumentSources", "put", document_id)
        if (document_id, version) in self.files:
            # The table's primary key, for the real adapters.
            raise IntegrityError
        self.files[(document_id, version)] = source
        self._owners[(document_id, version)] = owner

    def get(self, document_id: DocumentId, version: int) -> SourceFile | None:
        owner = _require_held("DocumentSources", "get", document_id)
        if self._owners.get((document_id, version)) != owner:
            return None
        return self.files[(document_id, version)]

    def delete(self, document_id: DocumentId, version: int) -> None:
        owner = _require_held("DocumentSources", "delete", document_id)
        self._drop(owner, [(document_id, version)])

    def delete_others(self, document_id: DocumentId, version: int) -> None:
        owner = _require_held("DocumentSources", "delete_others", document_id)
        others = [key for key in self.files if key[0] == document_id and key[1] != version]
        self._drop(owner, others)

    def versions(self, document_id: DocumentId) -> list[int]:
        """The versions a file is stored for, ascending — a test's view, no transaction."""
        return sorted(version for stored_id, version in self.files if stored_id == document_id)

    def _drop(self, owner: OwnerSubject, keys: list[tuple[DocumentId, int]]) -> None:
        for key in keys:
            if self._owners.get(key) == owner:
                del self.files[key]
                del self._owners[key]


class FakeIndexingQueue:
    """``IndexingQueue`` fake: records each task, or refuses as an unreachable broker does.

    Takes a task only inside an open unit of work — the port's contract is a publish
    before the commit. ``tasks`` is what the broker holds, in order, and like the broker
    it keeps a task whose transaction then rolled back.
    """

    def __init__(self, *, unavailable: bool = False) -> None:
        self.unavailable = unavailable
        self.tasks: list[tuple[DocumentId, int, OwnerSubject]] = []

    def enqueue(self, document_id: DocumentId, version: int, owner: OwnerSubject) -> None:
        _require_open_unit_of_work("IndexingQueue")
        if self.unavailable:
            raise IndexingUnavailableError
        self.tasks.append((document_id, version, owner))


class FakeVectorSearch:
    """Returns a preset list of hits in a transaction scoped to the owner they were
    registered under (``owner``), and nothing in anyone else's: hits returned whatever the
    scope would make the isolation contract unfalsifiable.

    Records every call, so a test can pin what the use case actually asked for —
    ``document_id``, ``k`` and ``threshold`` included."""

    def __init__(
        self,
        hits: list[SearchHit] | None = None,
        *,
        owner: OwnerSubject = _DEFAULT_OWNER,
    ) -> None:
        self._hits = hits if hits is not None else []
        self._hits_owner = owner
        self.calls: list[tuple[DocumentId, int, float]] = []

    def top_k(
        self, document_id: DocumentId, query: Embedding, k: int, threshold: float
    ) -> list[SearchHit]:
        owner = _transaction_owner("VectorSearch")
        _count_unlocked_read("VectorSearch.top_k")
        self.calls.append((document_id, k, threshold))
        if owner != self._hits_owner:
            # What RLS does in production: another subject's chunks are simply not
            # visible, and an empty result is a valid, non-error outcome.
            return []
        return self._hits


class FakeRateLimiter:
    """``holahost_http.RateLimiter`` fake — trips on demand, not on real counting."""

    def __init__(self, *, should_raise: bool = False, retry_after: int = 30) -> None:
        self.should_raise = should_raise
        self.retry_after = retry_after
        self.calls: list[tuple[str, str, str, bool]] = []

    def check(self, *, client_id: str, subject: str, bucket: str, is_service: bool) -> None:
        self.calls.append((client_id, subject, bucket, is_service))
        if self.should_raise:
            raise RateLimitExceededError(retry_after=self.retry_after)


class FakeUnitOfWork:
    """A real context manager: records commits/rollbacks, does not swallow exceptions.

    Also tracks, class-wide, how many of these are currently open — which is what
    ``_require_open_unit_of_work`` reads. Class-wide rather than per instance because
    the rule is "no repository call outside a transaction", not "inside this
    particular object": a unit test has exactly one unit of work in play, and keying
    the check on identity would mean threading it through all ~40 fake constructions
    to assert something none of them is actually about.

    The owner a transaction was scoped to is kept the same way and for the same reason,
    and is dropped when the transaction ends — as the real scope is, by the commit or
    rollback — so that a second transaction has to be scoped again. So are the documents
    whose lock it took (``hold``), as the real lock ends with the transaction too, and the
    reads it may still make without one.

    :param unlocked_reads: The reads each of this unit's transactions may make without a
        document's lock (``_count_unlocked_read``): one, unless a use case accepts that its
        reads see different snapshots — and its tests say so here.
    """

    _open = 0
    _scoped_owner: OwnerSubject | None = None
    _held: frozenset[DocumentId] = frozenset()
    _unlocked_reads_left = 0

    def __init__(self, *, unlocked_reads: int = 1) -> None:
        self.commits = 0
        self.rollbacks = 0
        self._unlocked_reads = unlocked_reads

    @classmethod
    def any_open(cls) -> bool:
        return cls._open > 0

    @classmethod
    def scope_to(cls, owner: OwnerSubject) -> None:
        cls._scoped_owner = owner

    @classmethod
    def scoped_owner(cls) -> OwnerSubject | None:
        return cls._scoped_owner

    @classmethod
    def hold(cls, document_id: DocumentId) -> None:
        cls._held = cls._held | {document_id}

    @classmethod
    def holds(cls, document_id: DocumentId) -> bool:
        return document_id in cls._held

    @classmethod
    def holds_any(cls) -> bool:
        return bool(cls._held)

    @classmethod
    def count_unlocked_read(cls) -> bool:
        """Count one read made without a lock; `False` once the transaction's are spent."""
        if cls._unlocked_reads_left <= 0:
            return False
        cls._unlocked_reads_left -= 1
        return True

    def __enter__(self) -> FakeUnitOfWork:
        FakeUnitOfWork._open += 1
        FakeUnitOfWork._unlocked_reads_left = self._unlocked_reads
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        FakeUnitOfWork._open -= 1
        FakeUnitOfWork._scoped_owner = None
        FakeUnitOfWork._held = frozenset()
        FakeUnitOfWork._unlocked_reads_left = 0
        if exc_type is None:
            self.commits += 1
        else:
            self.rollbacks += 1

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1
