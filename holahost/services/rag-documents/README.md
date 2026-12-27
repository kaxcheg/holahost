# rag-documents

A Resource Service that turns an uploaded document into searchable fragments and answers similarity
queries over them. It is the retrieval half of any Holahost feature that has to ground an answer in
a specific property's own material — a house manual, a guidebook, a set of rules — rather than in a
model's general knowledge.

Upload a PDF, DOCX, Markdown or plain-text file; the service stores it and queues its indexing, and a
worker parses it, splits it into overlapping token windows, embeds each window locally and stores the
vectors in Postgres. A search embeds the query and returns the closest fragments of one document,
with the page they came from.

See the platform contract in [`../../README.md`](../../README.md).

## API

Base path `/api/rag-documents`. Every route but health requires `Authorization: Bearer <jwt>`.
The full contract is [`docs/openapi.json`](docs/openapi.json).

| Method and path | Purpose | Success |
|---|---|---|
| `POST /documents` | create a document (`multipart/form-data`: `file`, `name`) — accepted, indexed afterwards | `202` |
| `PUT /documents/{id}` | replace its content, keeping the id — accepted, indexed afterwards | `202` |
| `POST /documents/{id}/search` | find fragments; `409` while nothing of it has been indexed | `200` |
| `GET /documents/{id}` | metadata, with the last upload's `status` and `failure` | `200` |
| `DELETE /documents/{id}` | delete it, its fragments and its files | `204` |
| `GET /health` | readiness — database reachable and model loaded | `200` / `503` |

An upload is two-phase. The request stores the file and queues its indexing, and answers `202` with
`status: "pending"`; the caller reads the document — 1 s apart, doubling to 10 s — until it is
`indexed` or `failed`, and a refusal of the file (unparsable, no text, too long) arrives in
`failure` with the identity and `details` an error would have carried. While the task queue is
unreachable an upload answers `503 IndexingUnavailableError` and stores nothing. A replacement leaves
the previous content searchable until the new one is indexed, and after it fails.

Search is a `POST`: the query runs to thousands of characters and has no business appearing in a URL
or in a proxy log. Replace is a `PUT` on an existing id, so consumers' references never go stale.

## Domain

**`Document`** — `id`, `owner`, `name`, `mime_type`, `chunk_count`, `created_at`, `updated_at`, and
the state of its last upload: `status` (`pending`, `indexed`, `failed`), `failure`, `version`,
`attempts`. The owner is the `sub` of the token that created it and never changes. `status` and
`failure` describe the last upload; `mime_type`, `chunk_count` and the chunks describe what a search
serves — `0` chunks until the first upload is indexed.

**`Chunk`** — `id`, `document_id`, `index`, `text`, `embedding`, `page`. Subordinate to the document
aggregate: it has no repository of its own, is immutable, and is born and destroyed only with its
document. A chunk never crosses a page boundary, so its provenance is unambiguous.

The source file is kept, in the database, under the same row-level security as the chunks cut from
it — one file per upload that is still of use (the served one, and the one being indexed), addressed
by the document and the upload's version. The worker reads it from there; it is kept to index the
document again, not to serve it back: no route returns a file.

## Parameters

| Parameter | Value | Why |
|---|---|---|
| `ALLOWED_MIME_TYPES` | PDF, DOCX, Markdown, plain text | the formats a parser exists for; no OCR |
| `MAX_UPLOAD_SIZE` | 8 MiB | below the gateway's payload ceiling |
| `EMBEDDING_MODEL` | `paraphrase-multilingual-MiniLM-L12-v2` | multilingual, 384 dimensions, runs on CPU |
| `CHUNK_WINDOW_TOKENS` / overlap | 120 / 16 | the window must stay under the model's 128-token input, or the embedder silently truncates |
| `MAX_CHUNKS_PER_DOCUMENT` | 500 | caps both ingest time and per-document search cost |
| `SEARCH_TOP_K` | 5 | as many fragments as fit a caller's prompt without crowding out the instruction |
| `SIMILARITY_THRESHOLD` | 0.30 | a starting value, meant to be calibrated on real documents |
| `ACCEPT_P95_BUDGET` | 2 s | an upload request only stores the file and queues its task |
| `INDEXING_TIME_LIMIT` / `MAX_INDEXING_ATTEMPTS` | 10 min / 3 | a run past the limit, or an upload whose runs keep being killed, ends `failed` with the reason |
| Rate limits | 60/h ingest, 600/h read, 3,600/h status | an upload costs the worker two orders of magnitude more than a search; reading a document is what callers repeat while it is pending |

## Design decisions

- **Indexing runs in a worker.** A second container of the same image, started with Celery's command,
  takes tasks from RabbitMQ — the service's own broker, on its compose project's network only. The
  request publishes the task inside the transaction that stores the upload, before the commit, and
  waits for the broker's confirmation, so there is no table of tasks and no accepted upload without
  one. The worker counts each start of a run in the database and checks, under the document's lock,
  that the upload it indexes is still the last one: a superseded, repeated or orphaned task does
  nothing. A run the database was away for is retried by Celery, the task whole, after a pause spent
  in RabbitMQ — 1 s doubling to a minute, for as long as it takes. A task the worker cannot run at
  all — a release's defect — is kept by RabbitMQ in a dead-letter queue (`indexing.dead`) for an
  operator to replay, not dropped. The cost: every caller polls, and the service has two more
  containers to run.
- **READ COMMITTED is enough** (set on every session by the platform: `holahost_db.TRANSACTION_ISOLATION`).
  A read sees a change between two of its statements only if someone commits a change to the same
  rows in between. Every change to a document, its chunks and its files is made under the
  document's lock, taken first by the transaction that makes it — so after the lock nothing it
  reads changes until it commits. Between the worker's two transactions the upload may change:
  each re-checks, under the lock, that it is still the last one. A read of a document is one
  statement. A search is two — the ownership check, then the vector query — and a document
  deleted between them answers an empty list instead of `404`: accepted, rather than a second
  isolation level for reads. Each condition is checked: the test database refuses a write without
  its document's lock (`tests/_support/lock_invariant.py`), the unit-test fakes refuse a use case's
  write without it and a second read without it — search declares its two — and the entity refuses
  a transition of an upload that is not the last.
- **Vectors live in Postgres via `pgvector`**, and similarity is computed by the database. Embeddings
  never travel into the application or occupy process memory.
- **No ANN index.** A search is always scoped to one document, so a btree on `chunks(document_id)`
  narrows the set to at most a few hundred rows and exact cosine distance is both faster and exactly
  recallable. An approximate index earns its keep only with multi-document search.
- **Embeddings are computed in-process**, not through `llm-client`: the model is local, so routing it
  through a service facade would add a network hop per chunk and buy nothing.
- **Owner isolation is enforced by row-level security**, not by repository filters — and the
  application refuses to start if it ever connects as a role that can bypass RLS.
- **Another owner's document answers `404`, never `403`.** A `403` confirms that an id exists, which
  turns id enumeration into reconnaissance.
- **Replace is one atomic operation.** Assembled by the caller from delete + create it would leave a
  window with no document, lose data if the second call failed, and change the id.
- **Two web stacks, one contract.** The service is served by FastAPI over SQLAlchemy and Alembic, or
  by Django REST Framework over Django ORM and Django's migrations, as equals — the same ports, use
  cases, database and published schema behind both, so a caller cannot tell which answered. Each has
  the same parts under the same names (`interface/fastapi` and `interface/django`,
  `infrastructure/db/sqlalchemy` and `infrastructure/db/django`, `scripts/bootstrap_fastapi.py`
  and `scripts/bootstrap_django.py`, `scripts/worker_fastapi.py` and `scripts/worker_django.py`),
  and what belongs to neither is written once (`interface/http`, `interface/worker`,
  `interface/singletons.py`, `infrastructure/queue`).
  An image is built for one (`WEB_STACK`) and carries nothing of the other; the stack is chosen
  once, and its tool migrates the database for its whole life: see
  [the runbook](docs/runbook.md#web-stack).
- **Two processes, each with its own interface.** The image runs as the compose file's `api` and
  `worker`. The application serves HTTP through `interface/http` and a stack's binding; the
  worker runs tasks through `interface/worker`, entered by `scripts/worker.py` as the application
  is by `scripts/asgi.py`. Neither imports the other's interface — the worker loads nothing of
  the HTTP side — and what both take from the process (the settings, the model, the parser, the
  chunker) is `interface/singletons.py`, so the model a search embeds a query with is the one the
  worker embedded the document with. What the two meet in — the queue and the message — is
  `infrastructure/queue`; how the worker consumes is its own (`interface/worker/app.py`).

## Running it locally

```bash
make dev-up      # build, migrate, start the app, its worker, RabbitMQ and Postgres — on the stack the Dockerfile names
make dev-up WEB_STACK=django   # the same, on a stack named here: fastapi or django
make dev-logs
make dev-down-v  # stop and wipe volumes — needed before `dev-up` on the other stack
```

Configuration comes from `infra/envs/dev/.env`, a local copy of the committed `.env.example`.
Operating it on staging and prod — first deploy, verification, upgrade, rollback, secret rotation —
is [`docs/runbook.md`](docs/runbook.md). The design in full — the domain, the schema, the error
contract and the decisions behind them — is
[`docs/rag_documents_spec.md`](docs/rag_documents_spec.md).

```bash
make test        # unit tests
make test-int    # integration tests (needs Docker: Postgres, and RabbitMQ for the worker's)
make ci-local    # what CI runs: hooks, the full suite, the OpenAPI contract check
```
