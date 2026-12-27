"""The process-wide objects both of the image's processes are composed from — the
application (`api`) and the worker (`worker`) alike.

`@lru_cache` getters are true process-wide singletons and must not be rebuilt per request
or per run: the validated settings, the embedding model, the parser and the chunker. None
of them knows a web stack, an HTTP request or a task — nothing here imports FastAPI, Django,
Celery or a database driver.

One set of getters for both processes, so that the model a search embeds a query with is
built exactly as the one the worker embedded the document with: vectors from two models
are not comparable, and nothing would fail — searches would return confident nonsense.
What is only the application's — the rate limiter, the authentication config, the
publisher of tasks — is `interface/http/singletons.py`.
"""

from __future__ import annotations

from functools import lru_cache
from typing import cast

from application.ports.embedding import EmbeddingModel
from application.ports.ingestion import FileParser, TextChunker
from config.settings import Settings
from infrastructure.embedding.fastembed_embedding_model import FastembedEmbeddingModel
from infrastructure.ingestion.composite_file_parser import CompositeFileParser
from infrastructure.ingestion.recursive_text_chunker import RecursiveTextChunker


@lru_cache
def get_settings() -> Settings:
    return Settings.from_env()


@lru_cache
def get_embedding_model() -> EmbeddingModel:
    settings = get_settings()
    return FastembedEmbeddingModel(settings.embedding_model, settings.embedding_cache_dir)


@lru_cache
def get_parser() -> FileParser:
    return CompositeFileParser()


@lru_cache
def get_chunker() -> TextChunker:
    settings = get_settings()
    # cast, not assert: get_embedding_model() only ever constructs FastembedEmbeddingModel
    # (the sole EmbeddingModel implementation); count_tokens/max_input_tokens are its own
    # extra methods, deliberately not part of the EmbeddingModel Protocol.
    model = cast(FastembedEmbeddingModel, get_embedding_model())
    return RecursiveTextChunker(
        length_function=model.count_tokens,
        chunk_window=settings.chunk_window_tokens,
        chunk_overlap=settings.chunk_overlap_tokens,
        max_input_tokens=model.max_input_tokens(),
    )
