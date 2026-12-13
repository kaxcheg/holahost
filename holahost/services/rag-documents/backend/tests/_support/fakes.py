"""Hand-written fakes for application-layer ports, used across use-case tests."""

from __future__ import annotations

from types import TracebackType

from holahost_http import RateLimitExceededError

from application.ports.ingestion import TextFragment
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
        self._by_id[document.id] = document
        self.added.append(document)

    def get(self, document_id: DocumentId, *, lock: bool = False) -> Document | None:
        owner = _transaction_owner("DocumentsRepo")
        document = self._by_id.get(document_id)
        if document is None or document.owner != owner:
            return None
        return document

    def update(self, document: Document) -> None:
        owner = _transaction_owner("DocumentsRepo")
        assert document.owner == owner, "update() of another owner's document"
        self._by_id[document.id] = document
        self.updated.append(document)

    def delete(self, document_id: DocumentId) -> None:
        _transaction_owner("DocumentsRepo")
        self._by_id.pop(document_id, None)
        self.deleted.append(document_id)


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
    rollback — so that a second transaction has to be scoped again.
    """

    _open = 0
    _scoped_owner: OwnerSubject | None = None

    def __init__(self) -> None:
        self.commits = 0
        self.rollbacks = 0

    @classmethod
    def any_open(cls) -> bool:
        return cls._open > 0

    @classmethod
    def scope_to(cls, owner: OwnerSubject) -> None:
        cls._scoped_owner = owner

    @classmethod
    def scoped_owner(cls) -> OwnerSubject | None:
        return cls._scoped_owner

    def __enter__(self) -> FakeUnitOfWork:
        FakeUnitOfWork._open += 1
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        FakeUnitOfWork._open -= 1
        FakeUnitOfWork._scoped_owner = None
        if exc_type is None:
            self.commits += 1
        else:
            self.rollbacks += 1

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1
