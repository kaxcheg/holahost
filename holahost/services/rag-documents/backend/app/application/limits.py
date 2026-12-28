"""Domain parameters the application layer needs.

Bare module constants rather than injected configuration, matching the domain layer's own
precedent (`MAX_CHUNKS_PER_DOCUMENT` in `domain.entities.document`): these are properties
of the ingestion pipeline itself, not knobs an environment turns.
"""

from __future__ import annotations

MAX_UPLOAD_SIZE = 8 * 1024 * 1024  # 8 MiB
MIN_EXTRACTED_TEXT_CHARS = 200
MAX_PARSED_TEXT_LENGTH = 200_000

# The worker's. A run is counted before its work starts, so a process killed under it —
# out of memory, the hard time limit, a rollout — is a spent start; past the cap the
# upload ends `failed` rather than being delivered and killed without end.
MAX_INDEXING_ATTEMPTS = 3
# The run checks it itself, between steps and between embedding batches; nothing
# interrupts it from outside. The pool's hard limit, a minute above, is the backstop for a
# call that never returns.
INDEXING_TIME_LIMIT_SECONDS = 600
# The embedder is called a batch at a time, so the time limit is checked every few seconds
# of embedding rather than once after all of it, and the worker's peak memory does not
# grow with the document. It grows with the batch: measured on the worker, 0.96 GiB at 32,
# 1.22 at 64, 1.78 at 128 and 2.85 at 256, at a throughput within a tenth across them —
# so the smallest batch that keeps it.
EMBEDDING_BATCH_SIZE = 64

# MAX_QUERY_LENGTH / SEARCH_TOP_K / SIMILARITY_THRESHOLD are deliberately absent: all
# three are environment configuration, injected into `SearchDocumentUseCase` from
# `Settings` by the composition root. Repeating them here as constants would shadow the
# settings outright and leave the `.env` values decorative.
