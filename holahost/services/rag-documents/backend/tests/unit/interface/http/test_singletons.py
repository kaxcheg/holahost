"""Tests for the process-wide objects only the application is composed from, whichever web
stack serves it."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from holahost_http import RateLimitExceededError, Scope

from infrastructure.queue.indexing_queue import CeleryIndexingQueue
from interface import singletons as process_singletons
from interface.http import singletons
from interface.http.edge import STATUS_BUCKET

_ENV = {
    "ENV": "dev",
    "POSTGRES_USER": "user",
    "POSTGRES_PASSWORD": "pass",
    "POSTGRES_DB": "rag_documents",
    "EMBEDDING_MODEL": "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
    "EMBEDDING_CACHE_DIR": "/cache/fastembed",
    "CHUNK_WINDOW_TOKENS": "120",
    "CHUNK_OVERLAP_TOKENS": "16",
    "SEARCH_TOP_K": "5",
    "SIMILARITY_THRESHOLD": "0.30",
    "MAX_QUERY_LENGTH": "4000",
    "RATE_LIMIT_USER_INGEST": "60",
    "RATE_LIMIT_USER_READ": "600",
    "RATE_LIMIT_USER_STATUS": "1",
    "RATE_LIMIT_SERVICE_INGEST": "60",
    "RATE_LIMIT_SERVICE_READ": "600",
    "RATE_LIMIT_SERVICE_STATUS": "2",
    "BROKER_URL": "amqp://guest:guest@127.0.0.1:1//",
}


@pytest.fixture
def _settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name, value in _ENV.items():
        monkeypatch.setenv(name, value)
    _clear()
    yield
    _clear()


def _clear() -> None:
    process_singletons.get_settings.cache_clear()
    singletons.get_rate_limiter.cache_clear()
    singletons.get_task_app.cache_clear()


@pytest.mark.usefixtures("_settings")
class TestTheRateLimiter:
    def test_counts_reads_of_a_document_against_their_own_ceilings(self) -> None:
        limiter = singletons.get_rate_limiter()

        def check(is_service: bool) -> None:
            # A service token's subject is its own client id; a user's is the user.
            subject = "c" if is_service else "user-1"
            limiter.check(
                client_id="c", subject=subject, bucket=STATUS_BUCKET, is_service=is_service
            )

        check(is_service=False)
        with pytest.raises(RateLimitExceededError):
            check(is_service=False)
        check(is_service=True)
        check(is_service=True)
        with pytest.raises(RateLimitExceededError):
            check(is_service=True)


@pytest.mark.usefixtures("_settings")
class TestTheIndexingQueue:
    def test_is_built_per_request_around_one_task_app(self) -> None:
        scope: Scope = {"type": "http", "state": {"request_id": "req-7"}}

        first = singletons.indexing_queue_for(scope)
        second = singletons.indexing_queue_for(scope)

        assert isinstance(first, CeleryIndexingQueue)
        assert isinstance(second, CeleryIndexingQueue)
        assert first is not second
        assert first._app is second._app is singletons.get_task_app()
        assert first._request_id == "req-7"
