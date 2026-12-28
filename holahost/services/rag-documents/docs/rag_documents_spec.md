# rag-documents — technical specification of the microservice

> A **Resource Service** of the Holahost platform (see `holahost/docs/holahost_frame.md`). It owns the
> **Document + Chunk** domain.
>
> **Path convention:** `backend/…`, `infra/…`, `docs/…` are relative to the service's root
> (`holahost/services/rag-documents/`); "the repository root" means the root of the monorepo.
>
> **Self-containedness:** this document reads without the specifications of other services.
> Everything shared platform-wide is in the framework specification, and that is what is referenced.
>
> **Dynamic sections** at the end of the document: "Deferred decisions", "Extensions", "Draft ADRs".

---

## Stage 1. Problem Statement + Opportunity Brief + User journey map

### 1.1 Problem Statement

The reason to build this: any Holahost product that answers a guest or prompts a host needs facts
about a specific property — Wi-Fi, check-in, parking, house rules, the neighbourhood. Those facts live
in the host's documents (PDF/DOCX/MD/TXT).

### 1.2 Opportunity Brief

We are building a Resource Service with one resource — `Document`, and its derived `Chunk`s — and one
substantive operation: "given a query text, return the top-K relevant fragments of a document".
Inside: parsing the supported formats, token-aware chunking, a local embedding model (there is no
external provider) and vector search in Postgres. Outward: no LLM, no prompts, no product logic — the
service does not know who is searching or why. That removes the pain once and for every consumer: the
pipeline is implemented in one place, the embedding model and the chunking parameters change in one
place, and the rights over a document are checked in one place.

How it joins the product: `rag-documents` is Holahost's first Resource Service. Together with
`llm-client` and the `guest-reply` CLI it forms the platform's first vertical slice, on which the
framework specification's topology is checked: the `backbone` network, offline JWT validation, layered
rate limiting, independent deployment of a service. This specification's scope additionally includes
the shared `holahost-auth` library — the offline JWT validation middleware, built here in the minimum
necessary form and consumed by `llm-client` (ADR A-5).

**The iteration's success criterion** (an infrastructure service has no product metrics — recorded
deliberately): `guest-reply ask --file <guidebook> "<guest message>"` works end to end against the
local dev stack, while updating `rag-documents` does not touch `llm-client`. The technical metrics —
what exactly is measured in the code and the infrastructure — are settled in **Stage 8**.

### 1.3 User journey map

The service has no direct human users. The actor is a calling client with an s2s token; in this
iteration the only client is the `guest-reply` CLI, and the future ones are Orchestration Services and
the frontend. The map is the `Document` resource's lifecycle.

#### 1.3.1 State machine of the `Document` resource

```mermaid
stateDiagram-v2
    [*] --> absent
    absent --> pending: create (a file + a name) — stored and queued

    pending --> indexed: the worker — parse -> chunk -> embed -> persist
    pending --> failed: the worker — the file is refused, or indexing gave up
    pending --> pending: replace (the newer upload supersedes the queued one)

    indexed --> pending: replace (a new file, the same document_id)
    failed --> pending: replace

    indexed --> indexed: search / get
    pending --> pending: get
    failed --> failed: get

    pending --> absent: delete
    indexed --> absent: delete (cascading the chunks and the stored files)
    failed --> absent: delete

    absent --> [*]
```

Ingest is **asynchronous** (ADR A-17): the request stores the upload and queues its indexing, and a
worker indexes it afterwards. The state above is the document's `status`, and it describes the
**last upload**. What a search serves is a separate fact: the last upload that reached `indexed`. It
stays served while a newer upload is `pending` and after a newer one `failed`.

Replacement is **a separate atomic operation of the service** (ADR A-6): the `document_id` is
preserved while the content and the chunks are replaced whole. A caller sees either the previous
content or the new one, never a mixture.

#### 1.3.2 Transitions and events

| State | Event | Next state | What the caller sees |
|---|---|---|---|
| `absent` | create: a valid upload | `pending` | 202 + `document_id` |
| `absent` | create: the MIME type is outside the whitelist | `absent` | 415 `UnsupportedMediaTypeError` |
| `absent` | create: the size exceeds the limit | `absent` | 413 `UploadTooLargeError` |
| any | create or replace: the task queue is unreachable | unchanged | 503 `IndexingUnavailableError`; nothing is stored |
| `pending` | the worker indexed the upload | `indexed` | `get`: `status: "indexed"`; search serves the new content |
| `pending` | the worker: the file cannot be parsed, has no text, has too much text or too many chunks | `failed` | `get`: `status: "failed"` and the refusal in `failure` |
| `pending` | the worker: indexing ran out of time or of attempts | `failed` | the same |
| `pending`, `indexed`, `failed` | replace: a valid upload | `pending` | 202 + the same `document_id`; search keeps serving the last indexed content |
| any | replace: a refusal the request itself finds (type, size, name) | unchanged | the same code `create` would give for that error |
| any, something was indexed | search: there are chunks above the threshold | unchanged | 200 + the top-K |
| any, something was indexed | search: there are no chunks above the threshold | unchanged | 200 + an empty list |
| `pending` or `failed`, nothing was ever indexed | search | unchanged | 409 `DocumentNotReadyError` |
| any | get | unchanged | 200 + the metadata, `status` and `failure` among it |
| any | delete | `absent` | 204 (idempotent); a queued indexing of that document becomes a no-op |
| any | any operation with another `sub` | unchanged | 404 (the existence of someone else's document is not disclosed) |
| `absent` | search/get/delete by an unknown id | `absent` | 404 `NotFoundError` |
| any | no JWT, an invalid one, or the wrong `aud` | unchanged | 401 |
| any | the token is valid, the rights are not there | unchanged | 403 |
| any | the per-service rate limit was exceeded | unchanged | 429 + `Retry-After` |

The concrete limit values, the similarity threshold and K are Stage 3. The full error contract and the
error body's format are Stage 7.

#### 1.3.3 Ownership and visibility

A document's owner is the `sub` from the token (for an s2s client `sub == client_id`, see the
framework specification, "Claims"). In this iteration the **owner-only** rule applies: only the owner
can see, search and delete a document, and local grants to other subjects are not introduced. One
owner may have several documents; a search runs **against a single `document_id`** — multi-document
search is not provided for.

#### 1.3.4 Entry points

| Caller | Token | Operations | In this iteration |
|---|---|---|---|
| the `guest-reply` CLI | s2s, `client_credentials` | create / search / get / delete | yes |
| an Orchestration Service (e.g. a chat assistant) | s2s or exchanged (on-behalf-of-user) | search | no (an extension point) |
| the frontend directly from a browser | a user token | create / get / delete | no (the platform-wide extension S-4) |

---

## Stage 2. User Stories + Acceptance Criteria

The roles:
- **Owner** — the token's subject (`sub`) on whose behalf a document was created; in this iteration
  that is the `guest-reply-cli` s2s client, and in future an Orchestration Service or a frontend user.
- **Consumer** — the caller performing a search. In this iteration it coincides with the Owner (the
  owner-only rule, §1.3.3).
- **Operator** — whoever deploys the service and checks that it works.

The acceptance criteria reference parameters by symbolic name; the values are fixed in Stage 3.

### 2.0 Parameter table

| Parameter | Purpose |
|---|---|
| `ALLOWED_MIME_TYPES` | the whitelist of formats for an uploaded file |
| `MAX_UPLOAD_SIZE` | the maximum file size |
| `MAX_DOCUMENT_NAME_LENGTH` | the maximum length of a document's display name |
| `MIN_EXTRACTED_TEXT_CHARS` | the minimum text extracted after parsing |
| `MAX_PARSED_TEXT_LENGTH` | the maximum length of the text after parsing |
| `CHUNK_WINDOW_TOKENS`, `CHUNK_OVERLAP_TOKENS` | the chunking window and overlap, in the model's tokens |
| `MAX_CHUNKS_PER_DOCUMENT` | the maximum number of chunks per document |
| `EMBEDDING_MODEL`, `EMBEDDING_DIM` | the embedding model and the vector's dimensionality |
| `SEARCH_TOP_K` | how many chunks a search returns |
| `SIMILARITY_THRESHOLD` | the minimum similarity below which a chunk is not returned |
| `MAX_QUERY_LENGTH` | the maximum length of a search query |
| `ACCEPT_P95_BUDGET` | the target p95 of the time an upload request takes |
| `INGEST_P95_BUDGET` | the target p95 of the time from an upload's acceptance to its document being searchable |
| `INDEXING_TIME_LIMIT` | how long one indexing run may take before the upload is given up on |
| `MAX_INDEXING_ATTEMPTS` | how many times the indexing of one upload may start |
| `STATUS_POLL_INTERVAL` | how often a caller may read the status of a pending upload |
| `SEARCH_P95_BUDGET` | the target p95 of search time |
| `RATE_LIMIT_DEFAULT`, `RATE_LIMIT_INGEST`, `RATE_LIMIT_STATUS` | the per-service limits per `client_id`+`sub` pair: for search and deletion, for uploads, for reading a document |
| `JWT_CLOCK_SKEW` | the clock-skew allowance when checking `exp`/`iat` |
| `code` | an error's identity — the exception class's name; the contract and the body are Stage 7 |

### US-R01: Creating a document

> As an Owner, I want to upload a file in one call and have it indexed afterwards, so that a large document does not have to fit into one request.

**AC:**
- The request takes a file and a display name; on success, `202`, a `document_id` and
  `status: "pending"`.
- The created document's owner is recorded as the `sub` from the token; the owner cannot be passed in
  the request — there is no such field in the contract.
- The request itself checks only what is cheap, and a refusal there stores nothing:
  - a file whose MIME type is outside `ALLOWED_MIME_TYPES` → `415 UnsupportedMediaTypeError`, with
    the supported formats listed in the message;
  - a file larger than `MAX_UPLOAD_SIZE` → `413 UploadTooLargeError`, with the actual limit in
    `details`;
  - an empty name, or one longer than `MAX_DOCUMENT_NAME_LENGTH` → `422 InvalidPayloadError` naming
    the field.
- The task queue is unreachable → `503 IndexingUnavailableError`: neither the document nor the file
  is stored, and repeating the request is safe.
- Everything from parsing on happens after the response. What it refuses arrives in the document's
  `failure` (US-R12), with the identity and the `details` an error response would have carried:
  - the file cannot be parsed → `DocumentParseError`;
  - fewer than `MIN_EXTRACTED_TEXT_CHARS` extracted → `EmptyDocumentError`;
  - text longer than `MAX_PARSED_TEXT_LENGTH` after parsing → `ParsedTextTooLargeError`;
  - more than `MAX_CHUNKS_PER_DOCUMENT` chunks produced → `TooManyChunksError`.
- A document whose first upload failed stays, with `status: "failed"` and nothing to search, until
  its owner replaces or deletes it.
- The request's time is within `ACCEPT_P95_BUDGET` (p95) for a file at the upper bound of
  `MAX_UPLOAD_SIZE`; the time from acceptance to a searchable document — the wait in the queue and
  every run included — is within `INGEST_P95_BUDGET` (p95).
- Chunks are cut with a `CHUNK_WINDOW_TOKENS` window and `CHUNK_OVERLAP_TOKENS` overlap, measured by
  `EMBEDDING_MODEL`'s tokenizer; a chunk does not exceed the model's maximum input length, or the
  embedder would silently truncate the text.
- For a PDF a chunk does not cross a page boundary and keeps its page number; for formats without
  pages the number is empty.
- Every chunk is stored with an L2-normalized vector of dimensionality `EMBEDDING_DIM`.

### US-R02: Atomic replacement of a document

> As an Owner, I want to replace a document's content in one call, so that consumers never observe a gap or a half-indexed state.

**AC:**
- The replacement is performed against an existing `document_id`; on success, `202`,
  `status: "pending"`, and the `document_id` does not change.
- Until the new upload is indexed, a search returns the previous content. Once it is, all the
  document's previous chunks are replaced by new ones; none from the previous version remain (the
  document's chunk count equals the number produced from the new file).
- A search running concurrently with the swap returns either only the old chunks or only the new
  ones — a mixture of versions is not permissible.
- A refusal the request itself finds, and a failure of the indexing afterwards (the same identities
  as in US-R01), both leave the previous content untouched: a later search returns it. After a
  failed indexing the document reads `status: "failed"` while its previous content is still served.
- A replacement accepted while an earlier upload is still pending supersedes it: only the newest
  upload is indexed.
- Replacing a document that belongs to someone else, or does not exist → `404 NotFoundError`.
- The document's name is updated at once if one was passed; otherwise the previous one is kept.
- The time budgets are those of US-R01.

### US-R03: Searching for relevant fragments

> As a Consumer, I want the top-K relevant chunks of a document for a query text, so that I can build a grounded prompt without knowing how retrieval works.

**AC:**
- The request takes a `document_id` and a query text; the response is a list of chunks sorted by
  descending similarity.
- At most `SEARCH_TOP_K` chunks are returned; chunks with a similarity below `SIMILARITY_THRESHOLD`
  are not returned.
- If there are no suitable chunks — `200` with an empty list, not an error.
- Every element of the response carries the chunk's text, its similarity score and its provenance (the
  page number, where known).
- A query longer than `MAX_QUERY_LENGTH` → `422 InvalidPayloadError`.
- An empty query → `422 InvalidPayloadError`.
- A search against someone else's `document_id`, or one that does not exist → `404 NotFoundError`.
- A search against a document none of whose uploads has been indexed → `409 DocumentNotReadyError`,
  with the document's `status` in `details`. A document that was indexed once is always searchable:
  a pending or failed replacement does not take its content away.
- A search does not change the document's state: an identical repeat request gives an identical
  answer.
- Similarity is cosine over L2-normalized vectors; the query is embedded by the same `EMBEDDING_MODEL`
  as the chunks.
- The response time is within `SEARCH_P95_BUDGET` (p95).
- Grounding (a regression guard on retrieval): for a document with a unique sentinel fact, a query
  about that fact returns a chunk containing the sentinel.

### US-R04: A document's metadata

> As an Owner, I want to read a document's metadata, so that I can confirm what is stored without downloading it.

**AC:**
- The response contains the `document_id`, the name, the format, the chunk count, the creation time,
  the time of the last change, and the last upload's `status` and `failure` (US-R12).
- Neither the source file nor the document's full text is returned: the service keeps the file to
  index it again, not to serve it back.
- A document that belongs to someone else, or does not exist → `404 NotFoundError`.

### US-R05: Deleting a document

> As an Owner, I want to delete a document, so that its content stops being retrievable.

**AC:**
- A successful deletion → `204`; the chunks and the stored files are deleted along with the
  document, in any `status`. An indexing of it that is still queued or running writes nothing.
- A later search or `get` by that `document_id` → `404 NotFoundError`.
- Deleting the same `document_id` again → `404` (the operation is idempotent by observable effect: the
  document is not there).
- Deleting someone else's document → `404`, and that document stays untouched.

### US-R06: Isolation between owners

> As an Owner, I want other subjects to be unable to see or touch my documents, so that a shared service does not leak my data.

**AC:**
- Any operation (`get`, `search`, `replace`, `delete`) on a document whose `owner` ≠ the calling
  token's `sub` → `404 NotFoundError`; `403` is not used in that case, and the existence of someone
  else's document is not disclosed.
- The owner is determined solely from the token; a header or body field setting the owner is absent
  from the contract and is ignored if sent.
- A list of documents, if implemented, contains only the documents of the calling `sub`.

### US-R07: Authentication and authorization

> As an Operator, I want every route except health to require a valid token, so that the service is safe to expose behind the platform gateway.

**AC:**
- The `holahost-auth` middleware (a shared library, ADR A-5) is mounted on every route except
  `GET /api/rag-documents/health`.
- A missing `Authorization` header, or a scheme other than `Bearer` → `401`.
- A JWT that does not parse, an `alg` other than the expected one (notably `none` and HS*), or an
  invalid signature → `401`; the expected `alg` comes from the service's config, not from the token.
- An expired `exp` (with the `JWT_CLOCK_SKEW` allowance), a foreign `iss`, or an `aud` without
  `rag-documents` → `401`.
- An unknown `kid` triggers one JWKS re-fetch; if the key is still not found after it → `401`.
- A `401` body does not carry the reason for the refusal; the reason goes to the log.
- `403` is returned only when the token is valid but the rights for the operation are absent.
- Validation never reaches `auth`, except for the JWKS re-fetch.
- `GET /api/rag-documents/health` answers without a token.

### US-R08: Rate limiting

> As an Operator, I want per-caller limits inside the service, so that one client cannot exhaust it.

**AC:**
- The limit is applied after `holahost-auth` and before the handler; the key is the `client_id`+`sub`
  pair from the token.
- Exceeding it → `429` with a `Retry-After` header.
- The defaults are `RATE_LIMIT_DEFAULT`, with `RATE_LIMIT_INGEST` for uploads and
  `RATE_LIMIT_STATUS` for reading a document; an override per `client_id` is set by the service's
  config.
- After a container restart the current window's counter starts again (a consequence of A-8).

### US-R09: The error contract

> As a Consumer, I want a single machine-readable error shape, so that I can react without parsing prose.

**AC:**
- Any error's body is `{ error: { code, message, details } }`; `code` is the error's identity from the
  service's contract.
- The same error class always returns the same `code` and the same set of fields in `details`.
- An error message contains no stack trace, no file paths and no document content.
- Every error in the contract has retry semantics attached (retry / do not retry) — Stage 7.

### US-R10: Health and smoke

> As an Operator, I want a health endpoint, so that deploys can be verified automatically.

**AC:**
- `GET /api/rag-documents/health` is reachable without authorization and answers `200` when the
  service is ready to take requests. It is under the service's base path, like every other route (the
  framework specification): the gateway does not rewrite the path, so a bare `/health` is unreachable
  from outside and the deploy's smoke check would never get to it.
- The response confirms that the database is reachable and the embedding model is loaded; either of
  them not being ready → a non-`200`. The task queue is not part of readiness: search and reading
  work without it, and an upload says so itself (`503`, US-R01).
- The container listens on port 8080 and is attached to the `backbone` network; the port is not
  published outside.

### US-R11: Logs without sensitive data

> As an Operator, I want logs that never contain document content, so that observability does not become a data leak.

**AC:**
- What never reaches the logs: the document's text, the chunks' text, the search query's text, a
  token's body.
- What does reach the logs: `X-Request-ID`, `client_id`, `sub`, `document_id`, error codes, the stage
  durations, the chunk count.
- The incoming request's `X-Request-ID` is logged and propagated into every outgoing call.
- The logs are structured (JSON) and the set of fields is governed by an allowlist.

### US-R12: Following an upload to its outcome

> As an Owner, I want to see whether my upload was indexed or why it was not, so that I can act without guessing.

**AC:**
- A document's metadata carries `status` — `pending`, `indexed` or `failed` — and `failure`, which is
  `null` unless the status is `failed`.
- `failure` is `{ code, details }` and obeys the rule of the error contract (US-R09): `code` is the
  refusal's identity, and one identity always has the same set of keys in `details`.
- `status` and `failure` describe the last upload. The chunk count, the format and the time of the
  last change describe the content a search serves; a chunk count of `0` means nothing is
  searchable yet.
- An accepted upload always ends `indexed` or `failed`:
  - restarting the worker or the task queue in between does not lose it;
  - an indexing that keeps dying ends `failed` after `MAX_INDEXING_ATTEMPTS` starts;
  - an indexing longer than `INDEXING_TIME_LIMIT` ends `failed`.
- A caller reads the status of one document no more often than `STATUS_POLL_INTERVAL`. Reads of a
  document have a limit of their own, `RATE_LIMIT_STATUS` (US-R08), so that following uploads does
  not spend what a caller has for searching; a caller following many uploads at once spaces its
  reads to fit it.

### 2.12 Coverage of the user journey map (§1.3)

| Transition on the map | Covered by |
|---|---|
| `absent → pending` (create) | US-R01 |
| `pending → indexed`, `pending → failed` (the worker) | US-R01, US-R12 |
| `indexed → pending`, `failed → pending`, `pending → pending` (replace) | US-R02 |
| search, with and without indexed content | US-R03 |
| get, in every state | US-R04, US-R12 |
| `pending → absent`, `indexed → absent`, `failed → absent` (delete) | US-R05 |
| Operations with another `sub` → 404 | US-R06 |
| 401 / 403 on any operation | US-R07 |
| 429 on any operation | US-R08 |
| Every error branch | US-R09 |

---

## Stage 3. Tech Constraints Doc

### 3.1 System architecture

A self-contained deploy unit per the framework specification, in its own compose project: the
application container on the `backbone` network (external), and three containers only the project
itself reaches — Postgres, the task queue's broker, and the worker that indexes uploads (framework
specification, "Brief: work outside the request"). It is deployed to every platform environment
(dev / staging / prod, Stage 11), but the entry path differs.

```mermaid
flowchart LR
    subgraph SP [staging / prod]
        ORC[a platform caller] -->|HTTPS| GW[API Gateway]
        GW -->|x-origin-secret| NX[nginx of the platform compose project<br/>per-IP limit_req, X-Request-ID]
        NX -->|/rag-documents/*| API1[rag-documents:8080<br/>the port is not published]
    end
    subgraph DEV [dev]
        CLI[guest-reply or another CLI tool] -->|HTTP to localhost:port| API2[rag-documents<br/>the port is published on the developer's host]
    end
    subgraph PRJ [the service's compose project — the same in every environment]
        API[the application] -->|the upload, in one transaction| PG[(Postgres 16 + pgvector)]
        API -->|a task: identifiers only| MQ[(RabbitMQ)]
        MQ --> WRK[the worker<br/>the same image, another command]
        WRK -->|the file out, the chunks in| PG
    end
    API1 -.-> API
    API2 -.-> API
```

| Environment | Entry | Who calls |
|---|---|---|
| staging / prod | API Gateway → the platform compose project's nginx → service:8080 (the port is not published) | the platform's services |
| dev | straight to the container's published port, with no gateway and no nginx | a developer's CLI tools |

The service behaves **identically** in both paths and compensates for the absent perimeter in no way:
it has no branching on environment, generates no missing headers, and holds no fallback checks.
`X-Request-ID` is set by the caller — nginx on staging and prod, a CLI tool on dev (a thin dev
orchestrator). `x-origin-secret` and the per-IP `limit_req` are simply absent on dev; the service's
protection is the same in both paths — offline JWT validation and its own per-caller limit (US-R07,
US-R08).

The service makes no inter-service calls: it calls nobody, it is called. The only possible outgoing
request is a JWKS re-fetch on an unknown `kid`. The task queue is not an exception: the broker is the
service's own container, and nothing outside the compose project publishes to it or reads from it.

| Component | Choice | Purpose |
|---|---|---|
| Application | a Python 3.12 container, uvicorn, port 8080 | the service's HTTP API: it accepts uploads and answers searches |
| Worker | a second container of the same image, started with Celery's command instead of uvicorn's; one process, one task at a time | indexing: parse → chunk → embed → persist |
| Task queue | RabbitMQ, the official image, a container in the service's compose project, with a named volume and a fixed hostname | holds the indexing tasks between acceptance and the worker; identifiers only |
| Database | `pgvector/pgvector:pg16`, a container in the service's compose project, with a named volume | documents, chunks, vectors, the uploaded files |
| Embedding model | loaded into memory at process start, in the application and in the worker alike | embedding on search and on indexing |
| Entry | the platform compose project's nginx (`/rag-documents/*`) | checking `x-origin-secret`, the per-IP `limit_req`, setting `X-Request-ID` |
| Tokens | the dev minter (ADR C-4), with JWKS cached in the process | offline JWT validation |

### 3.2 Code architecture

Clean architecture, with the layers and import rules enforced by `import-linter`, contract
`layers = ["interface", "infrastructure", "application", "domain"]`, `config` as a leaf exception and
`scripts/` outside the contract. The interface and storage adapters exist twice, once per web stack —
FastAPI over SQLAlchemy, and Django REST Framework over Django ORM — behind the same ports, as equals:
each stack has the same parts under the same names, what belongs to neither is written once, and three
more `import-linter` contracts keep the two apart — what both stacks share imports neither, and
neither imports the other (ADR A-16; framework specification, "Two web stacks behind one contract").

```
backend/
  app/
    config/                 # typed settings, logging
    domain/
      entities/             # identifiable objects with a lifecycle
      value_objects/        # frozen dataclasses with invariants, and ID classes
      exceptions.py
    application/
      dto/                  # use-case commands and results, primitives only
      ports/                # Protocols for external dependencies, by group: parsing and chunking,
                            # embeddings, vector search, repositories, the stored files, the
                            # indexing queue, the owner scope, rate limit, unit of work
      use_cases/            # orchestration on top of the ports
      exceptions/
    infrastructure/
      db/                   # the storage, once per stack: two folders of one shape
        sqlalchemy/         # SQLAlchemy Core: the tables, the repositories, the owner scope,
                            # Alembic's migrations
        django/             # Django ORM: the models, the repositories, the owner scope,
                            # Django's migrations
      embedding/            # fastembed
      vector/               # pgvector queries, one adapter per stack: sqlalchemy_vector_search,
                            # django_vector_search
      ingestion/            # pymupdf / python-docx / plain-text parsers, the chunker
      queue/                # the task queue as both processes meet in it, written once for both
                            # stacks: the wire contract (the task's name, the queue, the
                            # dead-letter queue, the message's headers), the publisher's Celery
                            # application and the adapter that publishes a task
    interface/
      singletons.py         # the process-wide objects both processes are built from: the
                            # settings, the embedding model, the parser, the chunker
      http/                 # what both stacks share, with no framework in it: the base path, the
                            # edge's values, the error contract, the request side's singletons,
                            # what each route does once its request is parsed
      worker/               # the worker-side peer of http/, written once for both stacks: the
                            # worker's Celery application (app.py — how it acknowledges, retries,
                            # dead-letters and starts a child) and what a task does once its
                            # message is read (index_document.py)
      fastapi/              # the FastAPI binding: the router, request/response schemas, the
                            # published error models, the composition of the SQLAlchemy-side adapters
      django/               # the Django REST Framework binding: views, serializers, URL patterns,
                            # the composition of the Django-side adapters
    scripts/                # the composition root: an entry point per web stack for the
                            # application (bootstrap_fastapi, bootstrap_django) and for the worker
                            # (worker_fastapi, worker_django), each migration tool's command line
                            # (alembic_manage, django_manage), and the three commands that name no
                            # stack — the ASGI target, the Celery target and the migration step
```

Dependencies are injected into a use case's constructor as Protocol types from `application/ports/`;
the concrete implementations are assembled in `scripts/` once at process start (the embedding model
and the connection pool live as long as the process does).

The application and the worker are two processes over one code base. They share everything inside
the ports and each stack's storage adapters; what differs is the interface that calls a use case — a
route in `interface/http/`, a task in `interface/worker/` — and the entry point that starts the
process. The task layer obeys the same import contracts as the route layer: it names neither stack,
and each stack's worker entry point hands it that stack's composition of the adapters. Two more
contracts keep the two interfaces apart — the worker imports nothing of the HTTP side, and the
HTTP side nothing of the worker — so each process loads only its own.

Not everything in this tree belongs to the service. `config/logging.py` declares only the service's own
event fields; `application/ports/{exceptions,uow}.py` re-export platform types; `infrastructure/db/`
holds, per stack, the schema and the repository — and for the SQLAlchemy stack one local
`sqlalchemy/engine.py` (the platform's engine factory plus the `pgvector` codec; the Django stack
needs no counterpart, its `pgvector.django` field converts by itself) — while the UoW, the translation of driver errors and
RLS binding come from the stack's binding of `holahost-db` (`holahost-sqlalchemy`, `holahost-django`);
`interface/http/errors.py` is a status table rather than a handler. What lives where is in the
framework specification, "Reusable shared entities".

### 3.3 Domain modelling

Lightweight DDD: `domain/entities/` with the `create()` and `from_repo()` factory methods,
`domain/value_objects/` as frozen dataclasses with invariants in `__post_init__`, and ID classes over
`uuid.UUID` with `new()`/`from_str()`. Domain services, aggregates and factories are not used;
repositories are Protocols in `application/ports/`, not in `domain/`. There are no `Clock` or
`IdGenerator` ports: `datetime.now(tz=UTC)` inline, and identifiers are self-generating.

### 3.4 Technology stack

| Layer | Choice |
|---|---|
| Language | Python 3.12 |
| HTTP | FastAPI + uvicorn (one server process), with **synchronous** `def` endpoints; or Django REST Framework on Django's ASGI handler under the same uvicorn, with synchronous views (ADR A-16) |
| Concurrency model | sync handlers run in a threadpool; a database write occupies a pool thread rather than the event loop; no async stack is introduced — ADR A-9 |
| Background work | Celery ≥ 5.7 over RabbitMQ 4: one durable quorum queue behind a topic exchange, with the broker's own delivery limit switched off and a dead-letter queue for a task the worker cannot run; publisher confirms; acknowledgement after the task; the worker runs the prefork pool with one child process. Celery retries a task the database was away for, the pause spent in RabbitMQ's delayed delivery — ADR A-18, A-20, A-21 |
| Chunking | the `langchain` stack is used throughout: here `langchain-text-splitters`, while the chat models of the same stack live in `llm-client` |
| Database | Postgres 16 with the `pgvector` extension |
| Database access | SQLAlchemy Core 2.0 over `psycopg[binary,pool]` (psycopg 3), no ORM; or Django ORM 5.2 over the same driver and its pool, with models that are rows rather than entities (ADR A-16). On both stacks the server binds a statement's values: an uploaded file or a chunk's text never becomes part of a statement's text, which Postgres shows of a session to others and writes whole to its log when the statement fails |
| Migrations | Alembic (DDL from the same `MetaData`); or Django's migrations. Every schema change is written for both and declared as a pair, and the two build the same catalog (§6) |
| Embeddings | `fastembed` (onnxruntime), the `paraphrase-multilingual-MiniLM-L12-v2` model, 384 dimensions |
| Chunking | `RecursiveCharacterTextSplitter` (`langchain-text-splitters`), with the same model's tokenizer as the `length_function` |
| Parsers | `pymupdf` (PDF), `python-docx` (DOCX), `bytes.decode("utf-8")` (MD/TXT) |
| Validation | Pydantic v2; on the Django stack, DRF serializers over the platform's strict fields, refusing what Pydantic refuses and for the same `details.field` |
| Authorization | the shared `holahost-auth` library (ADR A-5) |
| The platform's shared libraries | `holahost-observability` (the JSON logger and the allowlist), `holahost-http` (the error envelope, the edge's middleware and their order, the exception → answer mapping), `holahost-auth` (JWT validation and its config, which reads the environment itself), `holahost-db` (the storage-failure contract, the UoW port, the Postgres settings, role provisioning) — none of which knows a web framework or an ORM — and their bindings to each stack under the same names: `holahost-fastapi` and `holahost-sqlalchemy`, `holahost-django` — framework specification, "Reusable shared entities" |
| Tests | pytest, with fakes for the ports; Postgres and RabbitMQ as containers the suite starts itself |
| Logs | structured JSON on stdout, with a field allowlist |

### 3.5 Data storage and lifecycle

| Data | Where | Lifecycle |
|---|---|---|
| A document's metadata | Postgres | until an explicit `delete`; there is no TTL |
| Chunks and vectors | Postgres, a `vector(384)` column | together with the document, by cascade |
| The source file | Postgres, a `bytea` column of a table of its own | as long as the content it produced is served; a file that was superseded or failed is deleted at once. Together with the document, by cascade |
| An indexing task | RabbitMQ, a durable queue on a named volume | from acceptance until the worker finishes with it; it holds identifiers, never content |
| Rate-limit counters | process memory | until a restart (US-R08) |
| The JWKS cache | process memory | until a restart, or an unknown `kid` |

The source file is kept (ADR A-19), for two reasons. The worker needs it after the request has
answered, and indexing a document again — after a change of the parser, the chunking or the
embedding model — needs it for as long as the document lives; a file that was not kept cannot be
asked back from its owner afterwards. The service still does not serve it: there is no route that
returns a file. A document holds at most two files at a time: the one whose content is served, and
the one being indexed.

Nothing but the file and the chunks is content. A task's message carries the document's identifier,
the upload's version and the owner — so that a broker that lost its volume, or one that someone read,
gave away no document.

### 3.6 Vector search

An ANN index (HNSW/IVFFlat) is **not created** — ADR A-7. The search: a btree index on
`chunks(document_id)` narrows the set to one document's chunks (at most
`MAX_CHUNKS_PER_DOCUMENT`), and exact cosine distance is computed within it by a `pgvector` operator.
Recall is 100 %, the query plan is predictable, and there are no index parameters to tune.

### 3.7 Domain parameters and limits (numbers)

| Parameter | Value | Rationale |
|---|---|---|
| `ALLOWED_MIME_TYPES` | `application/pdf`, `application/vnd.openxmlformats-officedocument.wordprocessingml.document`, `text/markdown`, `text/plain` | the formats a parser exists for; no OCR is applied |
| `MAX_UPLOAD_SIZE` | 8 MiB | nginx's `client_max_body_size` is set to the same value; below the API Gateway's payload ceiling (10 MB), which moving indexing out of the request does not lift — a larger file needs an upload path that goes around the gateway (E-4) |
| `MAX_DOCUMENT_NAME_LENGTH` | 200 characters | a display name, not an identifier |
| `MIN_EXTRACTED_TEXT_CHARS` | 200 | cuts off empty and image-only PDFs |
| `MAX_PARSED_TEXT_LENGTH` | 200,000 characters | together with the chunking window, about 500 chunks — a document of 70–110 pages, several times a host's guidebook. Measured: 330–420 characters a chunk, the fewer for text dense in identifiers, which then meets the chunk limit first. A document of several hundred pages was measured and left out ("Deferred decisions") |
| `CHUNK_WINDOW_TOKENS` | 120 | must be ≤ 128, MiniLM-L12's maximum input, or the embedder silently truncates the chunk |
| `CHUNK_OVERLAP_TOKENS` | 16 | preserves the context at a window boundary |
| `MAX_CHUNKS_PER_DOCUMENT` | 500 | the ceiling on indexing time and on the volume an exact search scans per document (A-7) |
| `EMBEDDING_MODEL` | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` | multilingual (guidebooks are not only in English), 384 dimensions, runs on CPU; the fully-qualified name is mandatory — `fastembed`'s model registry rejects the short one |
| `EMBEDDING_DIM` | 384 | the model's dimensionality |
| `SEARCH_TOP_K` | 5 | as many fragments as fit a caller's prompt without crowding out the instruction |
| `SIMILARITY_THRESHOLD` | 0.30 (cosine) | a starting value, calibrated on real guidebooks; set by config rather than in code |
| `MAX_QUERY_LENGTH` | 4000 characters | the length of a guest message from which a query is built |
| `ACCEPT_P95_BUDGET` | 2 s | reading the body, one transaction that writes the file, and one confirmed publish; far under the integration ceiling (30 s), which an upload no longer approaches |
| `INGEST_P95_BUDGET` | 5 min | from the upload's acceptance to its document being searchable — the wait in the queue, every run and every retry's pause included: what a caller polling the document actually waits. Half of the time limit below, so that the alarm on it fires before uploads start failing. Measured on the dev stack (6 cores): embedding takes 62–68 ms a chunk, so a document at the limit is indexed in ~40 s once it is taken; what the budget leaves is the wait behind other uploads on the one worker |
| `INDEXING_TIME_LIMIT` | 10 min | the run checks it itself — after each stage and between embedding batches — and past it ends the upload `failed`; some fifteen times the measured time of a document at the limit, which leaves room for an instance slower than the one measured |
| `INDEXING_HARD_TIME_LIMIT` | 11 min | the backstop for a run stuck inside one call, where its own check cannot happen: the pool kills the process and the task is delivered again. Under RabbitMQ's acknowledgement timeout (30 min), past which the broker would take the task back by itself |
| `MAX_INDEXING_ATTEMPTS` | 3 | starts of the indexing of one upload, counted in the database; a process killed mid-run — out of memory, the hard limit, a rollout — is a spent start. Past it the upload ends `failed` |
| Embedding batch | 64 chunks | the embedder is called a batch at a time, so the time limit is checked every ~4 s of embedding rather than once after all of it, and the worker's peak memory does not grow with the document. It grows with the batch — measured on the worker: 0.96 GiB at 32 chunks, 1.22 at 64, 1.78 at 128, 2.85 at 256, at a throughput within a tenth across them |
| Pause while the database is unreachable | 1 s, doubling, at most 60 s, each drawn at random up to its bound | Celery retries the task whole (`autoretry_for`) and spends the pause in RabbitMQ's delayed-delivery queues, not in the worker, which takes the next task meanwhile; the random draw keeps the tasks of one outage from all coming back at once. No count limit: nothing can be recorded while the database is away, and indexing resumes by itself once it is back |
| `INDEXING_PUBLISH_TIMEOUT` | 2 s | the publish runs inside the request's transaction, which holds the document's lock; a broker that does not confirm in this time is an unreachable one. A publish that finds its pooled connection closed by the broker meanwhile (a restart of the broker alone) is made once more, at once, on a new connection — so a silent broker costs at most three such waits: the publish and two tries to connect |
| Chunk insert batch | 500 rows per statement | a document at the limit is one statement. The batch keeps a higher limit from making one statement past the query timeout below — measured, 5,000 rows took 2.5–4.7 s in ten — while a statement per row would hold the document's lock for a round trip per chunk |
| `STATUS_POLL_INTERVAL` | 1 s, doubling, at most 10 s, per document | a caller's side of the contract: a typical document is indexed in seconds, a large one in minutes |
| `SEARCH_P95_BUDGET` | 500 ms | embedding the query plus one database query |
| `RATE_LIMIT_DEFAULT` (search/delete) | 600 req/hour per `client_id`+`sub` pair | the default from the framework specification |
| `RATE_LIMIT_INGEST` (create/replace) | 60 req/hour on the same pair | an accepted upload is cheap for the request and expensive for the worker; the limit bounds how fast one caller fills the queue. A bulk upload beyond it is a config override for that caller, not a change of the default |
| `RATE_LIMIT_STATUS` (get) | 3,600 req/hour on the same pair | reading a document is one row, the cheapest request there is, and it is what the two-phase contract makes callers repeat: at `STATUS_POLL_INTERVAL` one pending document costs up to 360 reads an hour. A bucket of its own keeps that from being paid out of the search limit; it covers ten documents followed at once |
| `JWT_CLOCK_SKEW` | 30 s | from the framework specification |
| Database query timeout | 5 s | keeps a hung query from holding a thread of the application, or the worker's one run |
| Database lock wait timeout | 2 s | how long a transaction waits for a document another one holds before it gives up: a request answers `500` and its caller repeats it, a task is retried by Celery (§8.7) |
| Transaction isolation | READ COMMITTED, named on every session | the platform's (`holahost_db.TRANSACTION_ISOLATION`); why it is enough for this service is §8.0, "The document's lock" |

A constraint on replicas: the limit counters live in process memory, so the service is designed for **a
single instance**; when it is scaled, the limit is either divided by N or moved to shared storage
(US-R08). The worker is likewise designed as **one process**: a second one corrupts nothing — every
write re-checks the upload's version under the document's lock — but it doubles the memory the
embedding model takes, and two uploads of one document can then be indexed at once, the older one
for nothing (E-3).

### 3.8 Security

| Aspect | Decision |
|---|---|
| Authentication | JWT offline through `holahost-auth` on every route except `GET /api/rag-documents/health`; a fixed `alg` from the config |
| Authorization | owner-only by `sub`; someone else's resource → `404`, and its existence is not disclosed |
| Database roles | two, and this is a precondition for isolation working at all: the database container's **bootstrap superuser** (created by initdb, applies the migrations, owns the tables) and the **application role** (created by the deploy's provisioning step as `NOSUPERUSER NOBYPASSRLS`, granted DML only, owning no tables). Owner isolation rests entirely on RLS, which a superuser bypasses unconditionally — if the application connects as a superuser there is no isolation on any route. The application refuses to start if its role can bypass RLS |
| Secrets (dev) | both database passwords — the application role's and the bootstrap superuser's — come from the dev environment's `.env`; only `.env.example` reaches git |
| Secrets (staging / prod) | AWS Secrets Manager, **two** secrets: `db-password` (the application role) and `db-superuser-password` (the database container's bootstrap superuser). They are created by the service's own Terraform root (framework specification, "A microservice's infrastructure and CI/CD") with values filled in by hand once; they are not baked into the image and are not stored in the compose file's env. The values are required to differ — see "Database roles" above. Rotating `db-password` completes on the **next rollout**, not on a restart: the role's password is changed by the provisioning step, while the postgres image sets it only at initdb |
| Input | the body size is bounded by nginx and re-checked by the application; the MIME type is determined from the content rather than from the client's header |
| Parsing | no external utilities are invoked; no OCR and no execution of embedded content. It runs in the worker, a process that serves no request: a file that crashes or exhausts the parser takes down one indexing run, not the API |
| The stored file | in the database, under the same row-level security as the chunks cut from it (A-19) — the same content in another form, so it adds a table but no new class of data, no bucket and no second isolation mechanism. No route returns it. Its bytes on disk are the database volume's; whether that volume is encrypted is a property of the host. Before it is stored, Starlette spools an upload's body into an anonymous temporary file (no name in the filesystem, with the blocks freed by the kernel when the descriptor closes, including on a process crash), and whatever sits in process memory can reach disk through swap or a core dump — host properties again, settled where the instance is defined |
| The task queue | on the compose project's own network only, never on `backbone`, with no port published. Its credentials are fixed and not secret, deliberately: a message holds identifiers, and nothing can reach the broker that is not already inside one of the service's containers, where the database password is. A forged or replayed message makes the worker re-check a document it may index anyway; a purged queue leaves uploads `pending` — a loss of availability, not of data. A secret here would cost a resource per environment and a rotation procedure, and protect nothing |
| SQL | parameterised SQLAlchemy Core queries only; there is no SQL concatenation |
| Responses | errors carry no stack trace, no paths and no document content; `401` carries no reason |
| CORS | not configured: in this iteration no browser reaches the service — the frontend works through an Orchestration Service. That is a constraint of the iteration rather than a prohibition; direct browser access is the platform-wide extension S-4, and it requires an edit to the framework specification's `auth` client registry |
| Prompt injection | not applicable: the service does not call an LLM, and a document's content is handed out as data |

### 3.9 Out of scope for this iteration

- Files larger than `MAX_UPLOAD_SIZE` (extension E-4) and indexing the stored corpus again
  (extension E-5).
- More than one worker process, priorities between tasks.
- Multi-document search and an ANN index.
- Local grants and access by a non-owner.
- Serving source files back.
- OCR and image-only PDFs; extracting text from DOCX tables.
- Hybrid search (BM25 + vector) and a reranker.
- Versioning documents and a change history.
- Multi-tenancy beyond owner-only, and quotas per owner.

### 3.10 Happy path at component level

```mermaid
sequenceDiagram
    participant CLI as guest-reply
    participant NX as nginx
    participant API as rag-documents
    participant MQ as RabbitMQ
    participant WRK as the worker
    participant EMB as the embedding model (in each process)
    participant PG as Postgres+pgvector

    CLI->>NX: create document (the file, a name, Bearer)
    NX->>API: proxying + X-Request-ID
    API->>API: holahost-auth -> rate limit -> size and MIME validation
    API->>PG: transaction: the document (pending) + the file
    API->>MQ: the task (document_id, version, owner)
    MQ-->>API: confirmed
    API->>PG: commit
    API-->>CLI: 202 document_id, status pending

    MQ->>WRK: the task
    WRK->>PG: transaction: count the attempt, read the file
    WRK->>WRK: parsing -> chunking
    WRK->>EMB: embedding the chunks
    EMB-->>WRK: the vectors
    WRK->>PG: transaction: the chunks, status indexed
    WRK-->>MQ: acknowledged

    CLI->>NX: get document (polling)
    NX->>API: proxying + X-Request-ID
    API-->>CLI: 200 status indexed

    CLI->>NX: search (document_id, the query text, Bearer)
    NX->>API: proxying + X-Request-ID
    API->>API: holahost-auth -> rate limit -> the ownership check
    API->>EMB: embedding the query
    EMB-->>API: the vector
    API->>PG: top-K by document_id with a similarity threshold
    PG-->>API: the chunks + their scores
    API-->>CLI: 200 the list of fragments
```

---

## Stage 4. Domain Entities

The values of the parameters the invariants reference are in §3.7.

### 4.1 Value objects

| VO | Based on | Invariants |
|---|---|---|
| `DocumentId` | `uuid.UUID` | generated by its own `new()`, parsed from a string; never assigned from outside |
| `ChunkId` | `uuid.UUID` | the same |
| `OwnerSubject` | `str` | non-empty after `strip`; taken from the token's `sub` and never from the request body; compared for exact equality |
| `DocumentName` | `str` | 1…`MAX_DOCUMENT_NAME_LENGTH` characters after `strip`; control characters are forbidden |
| `MimeType` | `str` | only a value from `ALLOWED_MIME_TYPES` |
| `ChunkIndex` | `int` | ≥ 0; unique within a document and without gaps |
| `PageNumber` | `int \| None` | if set, ≥ 1; `None` for formats without pages |
| `Embedding` | `tuple[float, ...]` | length = `EMBEDDING_DIM`; every value finite (no `NaN`/`inf`); L2 norm = 1 within a tolerance of 1e-6 |
| `DocumentStatus` | an enumeration | `pending`, `indexed`, `failed` — the state of the last upload (§1.3.1) |
| `IndexingFailure` | `(code: str, details: mapping)` | `code` is non-empty — the identity of what refused the upload (§7.6); `details` holds only JSON scalars |

Normalising an `Embedding` is an invariant rather than an operation for the caller: the constructor
accepts an already-normalized vector and rejects the rest, so cosine in a search reduces to a dot
product and "forgetting to normalise" is impossible.

`TextFragment` and `SimilarityScore` are not on this list — both turned out to belong to the
application layer rather than the domain. The test is simple: does the value become a field of
`Document` or `Chunk`? Neither does: `TextFragment (text, page)` only carries data through the
pipeline between `FileParser` and `TextChunker` (§8.0), and `Chunk` stores `text` and `page` as
separate fields rather than as a nested `TextFragment`; `SimilarityScore` is explicitly not a field of
an entity (§4.4). Both are defined in `application/ports/` next to their ports.

### 4.2 `Document`

| Field | Type | Note |
|---|---|---|
| `id` | `DocumentId` | |
| `owner` | `OwnerSubject` | assigned at creation |
| `name` | `DocumentName` | a label: changed by a replacement that passes one, at once and whatever becomes of the upload |
| `mime_type` | `MimeType` | the format of the content a search serves; until something is indexed, the format of the first upload |
| `chunk_count` | `int` | 0…`MAX_CHUNKS_PER_DOCUMENT`; the chunks a search serves |
| `status` | `DocumentStatus` | the state of the last upload |
| `failure` | `IndexingFailure \| None` | why the last upload failed |
| `version` | `int` | the number of the last upload: 1 at creation, +1 with every replacement |
| `attempts` | `int` | how many times the indexing of the last upload has started |
| `created_at` | `datetime` (UTC, aware) | |
| `updated_at` | `datetime` (UTC, aware) | ≥ `created_at` |

The fields fall into two groups, and the split is what a caller reads (US-R12). `status`, `failure`,
`version` and `attempts` describe the **last upload**. `mime_type`, `chunk_count` and the chunks
describe **what a search serves** — the last upload that was indexed — and a pending or failed
upload does not touch them.

**Invariants:** `owner` is immutable after creation — transferring ownership is not provided for in
this iteration; `failure` is set if and only if `status` is `failed`; a document whose `status` is
`indexed` has `chunk_count` ≥ 1, and `chunk_count` is 0 only until the first upload is indexed (an
upload that yields no text ends `failed` rather than as an empty index); `version` ≥ 1 and never
decreases; `attempts` ≥ 0 and returns to 0 with every new upload; `updated_at` changes on exactly
two events — the served content is swapped, or the name changes — and on nothing else: not when an
upload is accepted, counted or failed.

**Lifecycle:** created `pending` with no chunks; each upload ends by a transition the worker makes —
to `indexed`, taking the upload's chunks and format whole, or to `failed`, taking only the reason;
a replacement opens the next upload with the `id` preserved and the served content untouched;
deleted together with its chunks and its files, from any state (§1.3.1). The worker's three
transitions — an attempt started, the upload completed, the upload failed — are valid only from
`pending`, and each names the upload it is for: one that is not the last is refused. Whether a run
still belongs to the last upload is the use case's question, answered under the document's lock
(§8.6): that check is what turns a late or repeated run of the worker into a no-op. The entity's
refusal is the backstop behind it — a use case that skipped the check fails loudly, as a defect,
instead of writing a stale upload's result over a newer one.

### 4.3 `Chunk`

`Chunk` is a subordinate entity of the `Document` aggregate (§4.2): it has no repository of its own,
and it is created and replaced only together with the document, by one operation (§8.0,
`DocumentsRepo`). The constraint is structural rather than by convention: `Chunk` is immutable and
lives only together with its document (see the Lifecycle below).

| Field | Type | Note |
|---|---|---|
| `id` | `ChunkId` | |
| `document_id` | `DocumentId` | |
| `index` | `ChunkIndex` | the order within the document |
| `text` | `str` | a fragment of the source text |
| `embedding` | `Embedding` | that fragment's vector |
| `page` | `PageNumber` | provenance: the source's page, or `None` |

**Invariants:** `text` is non-empty after `strip`; the length of `text` in the model's tokens is ≤
`CHUNK_WINDOW_TOKENS` — otherwise the embedder silently truncates the fragment and the vector stops
corresponding to the text; a chunk does not cross a page boundary, so `page` is unambiguous;
`embedding` corresponds to exactly this `text`.

**Lifecycle:** immutable — it is born and dies only together with its document, and there is no
separate operation to change a chunk.

### 4.4 What is not an entity

`SearchQuery` and a search's result are not modelled as domain entities: a query has neither identity
nor a lifecycle, and it lives inside one call. A similarity score (`SimilarityScore`, in the
application layer — see §4.1) belongs to the query-chunk pair rather than to the chunk, and it is
returned alongside it without becoming one of its fields.

The stored file is not an entity either. It has no behaviour and no invariant beyond belonging to one
upload of one document; the use cases put it and take it through a port of its own (§8.0), and a read
of a document never loads it.

---

## Stage 5. Use Cases

The actor of the first five is the calling client with an s2s token; in the input it is represented
by the token subject, which comes from the middleware rather than from the request body. The sixth
has no caller: it is started by a task from the queue, and its owner comes from the task. At a use
case's boundary there are only primitives and bytes; the VOs and entities from §4 live inside.

### UC-R1. Create a document

- **Actor:** Owner
- **Input:** `owner: str`, `name: str`, `content: bytes`, `mime_type: str`
- **Output:** `DocumentView` — the document's representation (identifier, name, format, chunk count,
  status and failure, creation and modification time); the same for creation, replacement and
  reading
- **Flow:** checks the size, the MIME type and the name, then in a single transaction writes the
  document as `pending`, stores the file and queues the indexing of this upload. If the queue does
  not confirm the task, the transaction is rolled back and nothing is stored. The content is not
  parsed here.

### UC-R2. Replace a document

- **Actor:** Owner
- **Input:** `document_id: str`, `owner: str`, `content: bytes`, `mime_type: str`, `name: str | None`
- **Output:** `DocumentView` with the same identifier
- **Flow:** checks the size, the MIME type and the name, then in a single transaction, under the
  document's lock, checks that the document belongs to the owner, opens the next upload — the
  next version, `pending` — stores its file in place of one still waiting, and queues its indexing.
  The served content is not touched: it changes when the worker finishes (UC-R6).

### UC-R3. Search for fragments

- **Actor:** Consumer
- **Input:** `document_id: str`, `owner: str`, `query: str`
- **Output:** `list[(chunk_id: str, text: str, page: int | None, score: float)]`
- **Flow:** checks that the document belongs to the owner and that something of it was indexed,
  embeds the query with the same model as the chunks, and selects the top K by cosine distance from
  the storage with a threshold cut-off. An empty result is a valid answer, not an error.

### UC-R4. Read a document's metadata

- **Actor:** Owner
- **Input:** `document_id: str`, `owner: str`
- **Output:** `DocumentView`
- **Flow:** checks ownership and returns the representation. Neither the source file nor the chunks'
  text is handed out.

### UC-R5. Delete a document

- **Actor:** Owner
- **Input:** `document_id: str`, `owner: str`
- **Output:** nothing
- **Flow:** checks ownership and deletes the document together with its chunks and its files in a
  single transaction.

### UC-R6. Index a document

- **Actor:** none — a task from the queue
- **Input:** `document_id: str`, `version: int`, `owner: str`
- **Output:** what the run came to — indexed, failed with a reason, or nothing to do
- **Flow:** in a first transaction, under the document's lock, checks that this upload is still
  the last one and still `pending`, counts the attempt and reads the file; outside any transaction
  parses it into text with page provenance, cuts it into chunks with the model's tokenizer and
  computes the embeddings; in a second transaction, under the lock again and after the same check,
  replaces the document's chunks and marks the upload `indexed`. A refusal — of the file, of the
  run's time limit, of the attempt cap — ends the upload `failed` with that refusal as the reason,
  through the same check, in a transaction of its own. A run that finds a newer upload, a finished
  one or no document does nothing: the task was superseded, repeated or outlived its document.

In the first five, the ownership check gives the same outcome for someone else's document and for a
non-existent one — outwards that is a `404` (US-R06), which is why there is no separate "check
ownership" use case: it is part of each of them. The sixth does not check ownership — it is given
the owner — but it works inside that owner's scope like the rest, so a task naming the wrong owner
finds no document.

---

## Stage 6. DB Schema

Postgres 16 with the `vector` extension. Documents, their chunks and their source files are
persistent (A-19); the rate-limit counters live in the process's memory (A-8), so does the JWKS
cache. There is no table of tasks: the queue holds them (A-18).

```sql
CREATE EXTENSION IF NOT EXISTS vector;

-- A document: the unit of ownership and the unit of search. mime_type and chunk_count
-- describe the content a search serves; status, version, attempts and failure_* describe
-- the last upload (§4.2). A failure with nothing to detail stores '{}' in failure_details,
-- not NULL: NULL means "not failed".
CREATE TABLE documents (
    id              uuid        PRIMARY KEY,
    owner_subject   text        NOT NULL,
    name            text        NOT NULL,
    mime_type       text        NOT NULL,
    chunk_count     integer     NOT NULL,
    status          text        NOT NULL DEFAULT 'indexed',
    version         integer     NOT NULL DEFAULT 1,
    attempts        integer     NOT NULL DEFAULT 0,
    failure_code    text,
    failure_details jsonb,
    created_at      timestamptz NOT NULL,
    updated_at      timestamptz NOT NULL,
    CONSTRAINT documents_name_not_blank          CHECK (btrim(name) <> ''),
    CONSTRAINT documents_chunk_count_non_negative CHECK (chunk_count >= 0),
    CONSTRAINT documents_status_known            CHECK (status IN ('pending', 'indexed', 'failed')),
    CONSTRAINT documents_indexed_has_chunks      CHECK (status <> 'indexed' OR chunk_count >= 1),
    CONSTRAINT documents_failure_iff_failed      CHECK ((status = 'failed') = (failure_code IS NOT NULL)
                                                    AND (failure_code IS NULL) = (failure_details IS NULL)),
    CONSTRAINT documents_version_positive        CHECK (version >= 1),
    CONSTRAINT documents_attempts_non_negative   CHECK (attempts >= 0),
    CONSTRAINT documents_updated_not_before      CHECK (updated_at >= created_at)
);

-- A chunk: a fragment of text and its vector. It lives only together with its
-- document and has no modification operations of its own.
CREATE TABLE chunks (
    id          uuid        PRIMARY KEY,
    document_id uuid        NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    idx         integer     NOT NULL,
    text        text        NOT NULL,
    page        integer,
    embedding   vector(384) NOT NULL,
    CONSTRAINT chunks_idx_non_negative CHECK (idx >= 0),
    CONSTRAINT chunks_text_not_blank   CHECK (btrim(text) <> ''),
    CONSTRAINT chunks_page_positive    CHECK (page IS NULL OR page >= 1),
    CONSTRAINT chunks_document_idx_uniq UNIQUE (document_id, idx)
);

-- An uploaded file, one row per upload that is still of use: the upload whose content is
-- served, and the one waiting to be indexed — at most two per document. A superseded or
-- failed upload's row is deleted by the transaction that supersedes or fails it.
CREATE TABLE document_sources (
    document_id uuid    NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    version     integer NOT NULL,
    mime_type   text    NOT NULL,
    content     bytea   NOT NULL,
    CONSTRAINT document_sources_pkey PRIMARY KEY (document_id, version),
    CONSTRAINT document_sources_version_positive CHECK (version >= 1)
);

CREATE INDEX idx_documents_owner_subject ON documents (owner_subject);
CREATE INDEX idx_chunks_document_id      ON chunks (document_id);

-- Row-Level Security is the only mechanism of owner isolation (§8.0): the repository
-- does not filter by owner in its own SQL, the binding goes through a transaction-scoped
-- session variable (set_config('app.current_owner', ..., true), set once per transaction
-- by the use case, through the OwnerScope port). FORCE is mandatory alongside ENABLE — otherwise RLS does not apply
-- to the table's owning role. A superuser connection bypasses RLS unconditionally, and no
-- FORCE closes that — what protects against it is the role the application connects as,
-- not anything in this migration. See §8.0: the environment must keep the DB container's
-- bootstrap superuser and the application role apart, otherwise this policy has no effect
-- anywhere except in the tests.
ALTER TABLE documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE documents FORCE ROW LEVEL SECURITY;
CREATE POLICY owner_isolation ON documents
    USING (owner_subject = current_setting('app.current_owner', true))
    WITH CHECK (owner_subject = current_setting('app.current_owner', true));

-- chunks stores no owner column of its own (it is subordinate to documents, §4.3) — a
-- row's visibility is derived through a subquery against the already filtered documents
-- rather than through a condition of its own.
ALTER TABLE chunks ENABLE ROW LEVEL SECURITY;
ALTER TABLE chunks FORCE ROW LEVEL SECURITY;
CREATE POLICY owner_isolation ON chunks
    USING (document_id IN (SELECT id FROM documents))
    WITH CHECK (document_id IN (SELECT id FROM documents));

-- document_sources is subordinate to documents in the same way and is isolated the same
-- way. It holds a document whole, so it is the last table that could go without a policy.
ALTER TABLE document_sources ENABLE ROW LEVEL SECURITY;
ALTER TABLE document_sources FORCE ROW LEVEL SECURITY;
CREATE POLICY owner_isolation ON document_sources
    USING (document_id IN (SELECT id FROM documents))
    WITH CHECK (document_id IN (SELECT id FROM documents));
```

Every table is under row-level security, with no exemption. The worker is no exception either: a
task carries the owner (§3.5), the worker scopes its transaction to that owner like a request does,
and nothing in the service reads across owners.

### 6.1 The decisions behind the schema

| Decision | Why |
|---|---|
| `owner_subject` is `text`, not `uuid` | a token's subject can be either a user (a uuid) or a service (a `client_id` string); coercing the latter to a uuid would mean lying about the type |
| The source file is a table of its own, not a column of `documents` | a read of a document must not load megabytes; and during a replacement a document has two files — the served one and the waiting one — which one column cannot hold |
| `document_sources` is keyed by `(document_id, version)` | the worker asks for the file of exactly the upload its task names, so a run can never index another upload's bytes, whatever else went wrong |
| The file is a `bytea`, not an object in S3 | A-19: it is written in the transaction that accepts the upload and deleted by the cascade, so there are no orphans to collect, and it sits under the same isolation as the chunks. Object storage arrives with files the gateway cannot carry (E-4) |
| The upload's state is columns of `documents`, not a table of uploads | there is one upload a caller can ask about — the last — and its state changes together with the document's content, under the document's one lock |
| `status` is stored, although `version`, `chunk_count` and `failure_code` nearly determine it | a filter over documents by state must not need a rule; the constraints keep the stored value honest |
| The new columns have defaults | a rollout applies migrations before the new containers start (Stage 12), and until then the previous release keeps inserting rows that do not name them; `indexed`, `1` and `0` are what such a row means |
| There is no table of tasks and no outbox | A-18: the queue holds the tasks, and a task is published inside the transaction that accepts the upload |
| `chunk_count` is denormalised | a document's metadata is read without a `COUNT(*)` over the chunks; consistency holds because both changes go in one transaction — this is accepted redundancy, not a cache |
| There is no ANN index | A-7: `idx_chunks_document_id` narrows the selection down to one document's chunks, and the exact distance is computed within it. HNSW will arrive together with multi-document search (E-2) |
| `idx_documents_owner_subject` | it is needed not by search (which goes by `document_id`) but by the ownership check and by a future listing of an owner's documents |
| Uniqueness of `(document_id, idx)` | it protects the "chunk order without gaps or duplicates" invariant at the database level, not only in the code |
| FK with `ON DELETE CASCADE` | deleting a document and replacing its content leave no orphaned chunks even if the code has a bug |
| Row-Level Security instead of filtering in the repository code | a guarantee at the database-engine level, independent of whether a particular repository method (existing or future) remembered to filter by owner. What a use case does is say whose transaction it is (`OwnerScope`, §8.0) — a scope, not a check: an `authorize()` port that checked before the write was considered and rejected (it introduces a race between the check and the write), as was an owner parameter on every repository method (it duplicates what RLS already gives) |

### 6.2 How the schema serves the operations

| Operation | What happens in the database |
|---|---|
| Creation | one transaction: `INSERT` of the document as `pending` with no chunks + `INSERT` of the file as version 1; the task is published before the commit |
| Replacement | one transaction, the document locked: `DELETE` of the file of an upload still `pending` → `UPDATE documents SET version = version + 1, status = 'pending', attempts = 0, failure_* = NULL` (and `name` with `updated_at`, if a name was passed) → `INSERT` of the new file; the task is published before the commit. The chunks are not touched |
| Indexing, the start | one transaction, the document locked: `UPDATE documents SET attempts = attempts + 1` + a read of the file by `(document_id, version)` |
| Indexing, the end | one transaction, the document locked: `DELETE FROM chunks WHERE document_id = …` → `INSERT` of the new ones in batches → `UPDATE documents SET status = 'indexed', mime_type, chunk_count, updated_at` → `DELETE` of the document's other files. The previous content is visible to concurrent readers until the commit |
| Indexing, a failure | one transaction, the document locked: `UPDATE documents SET status = 'failed', failure_*` + `DELETE` of that upload's file |
| Search | two statements in one transaction, no lock: the document's row (it is the owner's, and something of it was indexed), then one query — a filter by `document_id` + ordering by cosine distance + `LIMIT` top K, with the similarity threshold cut-off in the same query |
| Metadata | one `documents` row; neither the chunks nor the files are read |
| Deletion | `DELETE FROM documents`, the chunks and the files go away by cascade |

Every schema change is a migration of each stack's tool, each in its stack's folder of
`infrastructure/db/`: an Alembic revision under `sqlalchemy/migrations/versions/`, with file names
`YYYYMMDD_HHMM_<slug>.py`, and a Django migration under `django/migrations/`. A database is migrated by one of
the two tools for its whole life (framework specification, "Two web stacks behind one contract").
The `vector` extension is created by the first migration — of either tool — rather than by hand
when a stand is being set up.

---

## Stage 7. API Contracts

### 7.0 Conventions

| What | Value |
|---|---|
| Base path | `/api/rag-documents` (the segment is the service name, per the framework specification). Declared once and derived from the service name; every router is mounted under it, health included |
| Authorization | `Authorization: Bearer <jwt>` on every route except `GET /api/rag-documents/health`; the contract has no other way of passing secrets |
| Tracing | `X-Request-ID` is an incoming header; it is logged and returned in the response |
| Format | `application/json`, except for upload and replacement (`multipart/form-data`) |
| Identifiers | UUIDs in string form |
| Time | ISO 8601 in UTC (`2026-08-04T10:15:30Z`) |
| Error envelope | `{ "error": { "code": "...", "message": "...", "details": { ... } } }` — the shared platform library |
| Schema | A service's OpenAPI is versioned in its own repository (a requirement of the framework specification) |

### 7.1 The endpoints

| Method and path | Purpose | Use case | Success |
|---|---|---|---|
| `POST /api/rag-documents/documents` | create a document | UC-R1 | `202` |
| `PUT /api/rag-documents/documents/{id}` | replace the content | UC-R2 | `202` |
| `POST /api/rag-documents/documents/{id}/search` | find fragments | UC-R3 | `200` |
| `GET /api/rag-documents/documents/{id}` | metadata | UC-R4 | `200` |
| `DELETE /api/rag-documents/documents/{id}` | delete | UC-R5 | `204` |
| `GET /api/rag-documents/health` | readiness | — | `200` |

Search is a `POST`, not a `GET`: the query text reaches up to `MAX_QUERY_LENGTH` and must end up
neither in the URL nor in a proxy's logs. Replacement is a `PUT` against an existing identifier: the
operation is idempotent in its result and preserves the `id` (A-6).

Creation and replacement answer `202`, not `201` and `200`: the upload is accepted and stored, and
its indexing has not happened yet (A-17). There is no route for an upload or a task of its own: the
upload a caller can ask about is the document's last one, and `GET /documents/{id}` reports it.
UC-R6 has no route — it is started by the queue.

### 7.2 Creating and replacing a document

```
POST /api/rag-documents/documents
Content-Type: multipart/form-data
  file: <binary>          # required
  name: <string>          # required, 1…MAX_DOCUMENT_NAME_LENGTH

202 Accepted
{
  "document_id": "8f14e45f-ceea-467a-9f0a-1c2d3e4f5a6b",
  "name": "Apartment guidebook",
  "mime_type": "application/pdf",
  "chunk_count": 0,
  "status": "pending",
  "failure": null,
  "created_at": "2026-08-04T10:15:30Z",
  "updated_at": "2026-08-04T10:15:30Z"
}
```

```
PUT /api/rag-documents/documents/{id}
Content-Type: multipart/form-data
  file: <binary>          # required
  name: <string>          # optional; when absent the previous name is kept

202 Accepted
{
  "document_id": "8f14e45f-ceea-467a-9f0a-1c2d3e4f5a6b",
  "name": "Apartment guidebook",
  "mime_type": "application/pdf",
  "chunk_count": 128,
  "status": "pending",
  "failure": null,
  "created_at": "2026-08-04T10:15:30Z",
  "updated_at": "2026-08-04T10:15:30Z"
}
```

Creation, replacement and reading return **the same document representation** — only the response
code differs. There are no separate truncated response forms: the caller does not have to remember
which handle gives back which fields.

The representation says two things, and a caller must not read one as the other (US-R12):

- `status` and `failure` are about the **last upload**. After a `202` the status is `pending`; the
  caller reads the document again, no more often than `STATUS_POLL_INTERVAL`, until it is `indexed`
  or `failed`.
- `mime_type` and `chunk_count` are about the **content a search serves**. That is why the
  replacement above still shows the previous upload's 128 chunks: they are what a search answers
  from until the new upload is indexed. After a creation there is no such content yet, and
  `chunk_count` is `0`.

`name` belongs to neither: it is a label, and a replacement that passes one changes it at once.
`updated_at` is the time of the last of two events — the served content was swapped, or the name
changed. Accepting an upload is not one of them, which is why the replacement above, having passed
no name, shows it unchanged.

What a caller gives up for not waiting, stated rather than left to be found:

- a replacement followed at once by a search answers from the previous content, and nothing in the
  search's response says so — the document's `status` does;
- a replacement whose indexing failed leaves a document that reads `failed` and is still searched
  from its previous content;
- a creation whose indexing failed leaves a document, not nothing: it reads `failed`, a search of it
  answers `409`, and its owner replaces or deletes it.

The owner is absent from the request body: it is taken from the token's `sub`. The MIME type is
determined from the file's content rather than from the type the client declares; a mismatch is
grounds for a `415`.

### 7.3 Searching for fragments

```
POST /api/rag-documents/documents/{id}/search
{ "query": "what time is check-in?" }

200 OK
{
  "chunks": [
    { "chunk_id": "…", "text": "Check-in from 15:00…", "page": 2, "score": 0.71 },
    { "chunk_id": "…", "text": "…",                     "page": null, "score": 0.44 }
  ]
}
```

The list is sorted by descending `score` and holds at most `SEARCH_TOP_K` elements.

A document nothing of which was indexed is not searched at all: the answer is
`409 DocumentNotReadyError` with its `status` in `details` — `pending` means "read the status and
come back", `failed` means "replace it". An empty list would have said "nothing relevant here" about
a document the service has not read.

So the list comes back empty because of `SIMILARITY_THRESHOLD`, not because there are no chunks: a
document that is searched always contains at least one, so a pure top-K would always return the
nearest fragments, however irrelevant they were. The threshold cuts off everything below the bar,
and for a question that has nothing to do with the document nothing stays above it. An empty list is
a **"there is no relevant context" signal**, and it is a `200`, not an error: it lets the caller spend
no paid generation and answer honestly "I don't know" instead of hallucinating on top of irrelevant
text.

`page` is `null` for formats without pages. There are no `top_k` or threshold parameters in the
request: they belong to the service, otherwise the caller would start tuning search quality on its
own side.

### 7.4 Metadata and deletion

```
GET /api/rag-documents/documents/{id}

200 OK
{
  "document_id": "…",
  "name": "Apartment guidebook",
  "mime_type": "application/pdf",
  "chunk_count": 96,
  "status": "indexed",
  "failure": null,
  "created_at": "2026-08-04T10:15:30Z",
  "updated_at": "2026-08-04T11:02:11Z"
}
```

The same document, had its replacement been refused by the worker instead:

```
200 OK
{
  "document_id": "…",
  "name": "Apartment guidebook",
  "mime_type": "application/pdf",
  "chunk_count": 128,
  "status": "failed",
  "failure": { "code": "TooManyChunksError", "details": { "limit": 5000, "actual": 7312 } },
  "created_at": "2026-08-04T10:15:30Z",
  "updated_at": "2026-08-04T10:15:30Z"
}
```

`failure` is the refusal the request would have answered with, had it done the work itself: `code`
is an identity from §7.6 and `details` has that identity's shape. It carries no `message`: the text
is for a human reading a response by hand (§7.6), and a failure is read by a program that polls.

```
DELETE /api/rag-documents/documents/{id}

204 No Content
```

Neither the source file nor the chunks' text is handed out through the metadata.

### 7.5 Health

```
GET /api/rag-documents/health          # no authorization

200 OK   { "status": "ok" }
503      { "status": "unavailable" }
```

The database's availability and the embedding model's readiness are checked. The response holds no
detail about the reason for the unavailability — that is in the logs.

### 7.6 The error contract

The contract is fixed by the service: here are the errors it raises. Each is described by two things
and only those — its **identity** and the **shape of its `details`**:

| Identity (`code`) | HTTP | When | `details` | Retry? |
|---|---|---|---|---|
| `InvalidPayloadError` | 422 | an empty or overlong name, an empty or overlong query, a missing field | `field`, `limit` | no |
| `MalformedRequestError` | 422 | a missing `X-Request-ID` | — | no |
| `UnsupportedMediaTypeError` | 415 | a MIME type outside `ALLOWED_MIME_TYPES` | `allowed` | no |
| `UploadTooLargeError` | 413 | the file is larger than `MAX_UPLOAD_SIZE` | `limit`, `actual` | no |
| `NotFoundError` | 404 | the document does not exist or belongs to another subject | — | no |
| `DocumentNotReadyError` | 409 | a search of a document nothing of which was indexed | `status` | after the status is `indexed`; never while it is `failed` |
| `IndexingUnavailableError` | 503 | an upload while the task queue is unreachable; nothing was stored | — | yes |
| `InternalError` | 500 | everything that is not in this table | — | yes, once |

The second half of the contract does not travel as a response. An upload the request accepted can
still be refused by the worker, and that refusal is read from the document's `failure` (§7.4). The
rule is the same — an identity and the shape of its `details` — and so is the namespace: an
identity means one thing whether it arrives in an error envelope or in `failure`.

| Identity (`failure.code`) | When | `details` | What the owner does |
|---|---|---|---|
| `DocumentParseError` | the file is corrupted or cannot be parsed | — | replaces it with a sound file |
| `EmptyDocumentError` | less than `MIN_EXTRACTED_TEXT_CHARS` was extracted | `min_chars` | replaces it; an image-only PDF has no text to index |
| `ParsedTextTooLargeError` | the text after parsing is longer than `MAX_PARSED_TEXT_LENGTH` | `limit`, `actual` | splits the document |
| `TooManyChunksError` | there are more chunks than `MAX_CHUNKS_PER_DOCUMENT` | `limit`, `actual` | splits the document |
| `IndexingTimedOutError` | one run took longer than `INDEXING_TIME_LIMIT` | `limit_seconds` | splits the document; uploading the same file again will time out again |
| `IndexingAttemptsExhaustedError` | the indexing started `MAX_INDEXING_ATTEMPTS` times and never finished — the worker kept being killed under it | `attempts` | uploads it again once; a second such failure is the service's to investigate |
| `InternalError` | everything that is not in this table | — | uploads it again once |

Neither table lists a storage failure of the worker, because a caller never sees one: Celery runs
the task again once the database answers (§8.7). Nor does a task the worker could not run at all:
it is kept in the dead-letter queue until an operator moves it back, and its upload reads `pending`
meanwhile (§8.7).

Separately, there are the **platform responses**. They are produced by the shared edge, they are the
same behind any service of the platform, and they are not part of this service's contract:

| Response | Who | When |
|---|---|---|
| `401 UnauthorizedError` | `holahost-auth` | the token is absent, damaged or rejected |
| `503 AuthenticationUnavailableError` | `holahost-auth` | JWKS is unavailable — not an accounts problem |
| `429 RateLimitExceededError` (`retry_after_seconds`) | `holahost-http` | the per-caller limit is exceeded; `Retry-After` is mandatory |
| `413 PayloadTooLargeError` (`limit`, `actual`) | `holahost-http` | the request body is larger than the transport cap — refused before it is read |

`docs/openapi.json` deliberately does not describe them: repeating one and the same fact in every
service's document turns it into N facts that will drift apart. `MalformedRequestError` is not an
exception to that rule but a confirmation of it: it is delivered by the platform's
`RequestIdMiddleware`, but the error itself belongs to the service (its identity and its mute
`details` are declared in `application/exceptions`), which is why it is in the table above and in the
schema.

Three identities from the table — `InvalidPayloadError`, `MalformedRequestError` and `NotFoundError`
— are declared not here but in `holahost-http`: every service of the platform answers with them, with
the same `details` shape. `application/exceptions` re-exports them, so the service still names all of
its errors in one place, and `ERROR_CONTRACT` maps statuses onto them on a par with its own.

**An identity is the class name, verbatim** (`PlatformError.code` returns `type(self).__name__`). It
is not declared next to the class and not transformed: the identity and the shape of `details` are
two halves of one contract, and `details_dict()` already lives on the class, so a separate `code`
string would pull the contract apart into two places that are only equal by hand. A value from a log
greps back to the class that produced it, and renaming a class is a change to the contract: it
produces a diff in `docs/openapi.json` and fails `make openapi-check`.

The only identity without a class behind it is `InternalError`. The absence of a class is deliberate:
introducing a class that is never raised would hint that someone raises it, whereas the meaning is
exactly the opposite — it is the "none of the above" response.

**There are no shared codes: one error, one identity.** The caller assembles the user-facing text out
of `details`, so an identity is obliged to name *which error the service raised*, not the category it
falls into.

**Not part of the contract:**

- **the text (`message`)** — it is for a human reading a log or a response by hand. The caller does
  not parse it and does not show it to the user: what the user sees is assembled from `code` and
  `details`. That is also why it is **not published**: it is there on the wire, but it is in
  `docs/openapi.json` for none of the errors. Declaring it in the schema would invite exactly the
  parsing this point forbids;
- **the HTTP status** — a projection applied by the interface layer (`ERROR_CONTRACT` in
  `interface/http/errors.py`). That is why two errors can answer with the same status, and why
  changing a status is not a change to this section.

`details` is a tagged union and the identity is its tag: the shape depends on which error was raised,
and `details.limit` can only be read by knowing that this error has such a key. Hence the rule:
**one identity always has the same set of keys**, with `null` instead of a missing key (US-R09). So
`InvalidPayloadError` always gives back both `field` and `limit`, where `limit = null` means "this
field has no length limit".

The contract is published by a machine, not by prose, as one document for both web stacks:
`interface/fastapi/error_schemas.py` describes the service's own errors as Pydantic models (the
platform ones arrive ready-made from `holahost_fastapi.error_schemas`), the FastAPI routes declare
them in `responses`, and it all goes into `docs/openapi.json`, which CI diffs (`make openapi-check`).
The failures of an upload are published the same way, as the variants of the document
representation's `failure` field, so a failure identity renamed in the code fails the same check.
Two declarations of one contract are a conscious price of layering (the application layer must not
depend on serialization), and `tests/unit/interface/fastapi/test_error_schemas.py` catches them
diverging. The Django stack generates nothing: it is held to the same document by the parity suite
(Stage 12, "Two web stacks").

The document's generator is FastAPI's, and it reads **only a route's signature** — `response_model`,
`status_code`, `responses=`, the parameters and the dependencies; neither exception handlers nor
middleware are visible to it. That is why what the caller is obliged to send itself is declared right
there: the bearer token through `HTTPBearer(auto_error=False)` (`holahost_fastapi.bearer_scheme`). The
dependency checks nothing: the edge answered long before its turn comes, and a duplicate gate would
stand behind the first one, in a different order and with a body of its own.

`X-Request-ID` is no less strictly mandatory and is **not published**. It is not the caller's: both
normal entrances set it unconditionally (§3.1) — that is what distinguishes it from the token, which
the caller obtains and presents itself. And publishing it would take away `MalformedRequestError`'s
muteness: that error says nothing about which header was missing precisely because a request without
it arrived by a path it should not have taken — and a schema naming the header would hand such a
caller the one hint it needs.

**What gets published is decided by membership in `ERROR_CONTRACT`.** A class is not there — then it
is not an error of the service, whatever it may be: an unaccounted-for subclass of
`ApplicationError`, a `DomainValidationError`, a `KeyError` from somebody else's library. They all
get a `500 InternalError` with an empty body; the reason goes to the log. That is how the dictionary
stays closed even though Python's space of exceptions is open. A subclass of a published error answers
with the **ancestor's** identity rather than its own: its own is not in the schema.

The failures of an upload are closed the same way, by a list of their own in the application layer,
next to the errors: the refusals the pipeline may raise. The worker records one of those, or one of
the two it raises itself (`IndexingTimedOutError`, `IndexingAttemptsExhaustedError`), or — for
anything else it catches — `InternalError`, with the reason going to the log.

`InvalidPayloadError` is a `422`, not a `400`: per RFC 9110 §15.5.1 a `400` covers damaged request
syntax or framing, while per RFC 4918 §11.2 (where `422` comes from) that code denotes a
syntactically correct request whose content could not be processed. It matches FastAPI's default
behaviour for `RequestValidationError`, and the Django stack answers a DRF validation error the same
way. No mapping in this service uses `400` — it is reserved for a violation of HTTP framing, which
the service does not currently produce.

Three errors are raised by the middleware, which answers with them right away, before routing:
`MalformedRequestError`, `PayloadTooLargeError` and `RateLimitExceededError`. They are not in
`ERROR_CONTRACT` — each one's status is an argument where the edge is assembled, and a row in the
table would be a second source of the same number. The mapping's mechanics are nonetheless
platform-level (`holahost_http.ErrorAnswers`, asked by each stack's binding); exactly two things
belong to this service, and they live in `interface/http/errors.py`, handed to both stacks as data:
the table itself, and the list of types
that answer `500` mutely (here, `DomainValidationError`). Only `MalformedRequestError` is described in
`openapi.json`: the other two are platform responses (the table above), and the service's document
does not repeat them.

`401` and `503` are in the same envelope as every other refusal — `UnauthorizedError` and
`AuthenticationUnavailableError`, both with empty `details` — and belong to the shared
authorization library. `401` does not disclose the reason (no help for brute-forcing); that goes to
the log. `503` is an unavailable JWKS: a refusal for every valid token, and returning it as a `401`
would pass off an incident as a wave of bad credentials. This service does not produce `403`:
someone else's resource is a `404` (A-13), which is to say there is no "the token is valid, the rights
are not" path here.

Error messages contain no stack traces, file paths or document content.

---

## Stage 8. Detailed Sequence Flow

### 8.0 Ports

The port types from `application/ports/` are `Protocol`s. The implementations are in
`infrastructure/`, the wiring in `scripts/`.

```python
# TextFragment and SimilarityScore belong to the application layer, not to the domain (§4.1):
# neither structure becomes a field of Document/Chunk, they only carry a value between ports
# and pipeline stages.

class TextFragment:
    """Text with page provenance. The same type at both pipeline stages: the output of
    FileParser (a page-sized fragment) and the output of TextChunker (a window-sized
    fragment)."""
    text: str
    page: PageNumber

class FileParser(Protocol):
    def parse(self, content: bytes, mime_type: MimeType) -> list[TextFragment]: ...
    # a page-sized fragment
    # raises: UnsupportedMediaTypeError, DocumentParseError (the file is corrupted or unparsable)

class TextChunker(Protocol):
    def split(self, fragments: list[TextFragment]) -> list[TextFragment]: ...
    # a window-sized fragment; a chunk does not cross a source fragment, so page is preserved
    # raises: —

class EmbeddingModel(Protocol):
    def embed_texts(self, texts: list[str]) -> list[Embedding]: ...
    def embed_query(self, text: str) -> Embedding: ...
    # raises: EmbeddingFailedError
    # concurrency: the implementation must be thread-safe — there is one model per process
    #              and the calls arrive from different pool threads (A-9)

class OwnerScope(Protocol):
    def bind(self, owner: OwnerSubject) -> None: ...
    # The service's authorization. The decision is the use case's — it says on whose behalf
    # a transaction acts; the enforcement is Postgres Row-Level Security (§6), on every
    # statement the transaction then runs. Neither a use case nor a repository checks or
    # filters by owner.
    # Called as the first statement of EVERY transaction that touches a document: the scope
    # is a SET of the owner for the transaction and ends with it, so a second transaction and
    # a retried one bind again. Forgetting it fails closed — a transaction with no owner set
    # sees no rows and can write none (§6) — and the use cases' unit tests refuse a
    # repository call in a transaction that was not scoped.
    # A scope, not a check, which is what a port named authorize() would have been: a check
    # before the write leaves a window between the two for the state to change in (TOCTOU),
    # and repeats in code what RLS already enforces. An owner parameter on every repository
    # method was rejected for the second reason alone.
    # raises: StorageUnavailableError, ConcurrentUpdateError, IntegrityError
    # lock: none — it touches no row

class DocumentsRepo(Protocol):
    # Knows no owner: every call is made in a transaction the use case has scoped
    # (OwnerScope), and sees and writes that owner's rows only.
    def add(self, document: Document) -> None: ...
    def get(self, document_id: DocumentId, *, lock: bool = False) -> Document | None: ...
    def update(self, document: Document) -> None: ...
    def delete(self, document_id: DocumentId) -> None: ...
    # add(): a new document has no chunks — it is created pending (§4.2) — so add() writes
    #        the document's row alone. It also holds the new document, by its identifier, until
    #        the end of the transaction (see "lock" below).
    # update(): document.chunks is None — the chunks do not change (a rename, a new upload,
    #           a counted attempt, a failure); list[Chunk] — they are replaced wholesale (an
    #           upload indexed). Document is an aggregate over Chunk (§4.3): there is no
    #           separate port for chunks, and a document and its chunks are written by one
    #           call. The chunks are inserted in batches (§3.7), inside that call.
    # get(): the returned Document.chunks is always None — an ordinary read does not need the
    #        chunks' content, only chunk_count.
    # raises: StorageUnavailableError, ConcurrentUpdateError, IntegrityError,
    #         NotFoundError (update/delete: 0 rows affected — RLS makes a non-existent and
    #         someone else's document indistinguishable at the database level, exactly as in
    #         US-R06/A-13)
    # lock: `lock=True` holds the document until the end of the transaction. Mandatory for
    #       every write to an existing document — a new upload, each of the worker's writes,
    #       deletion: the lock is what orders them, and what lets a write check the upload's
    #       version and act on what it saw. Without it two writers would each decide on a
    #       state the other is changing. Not needed for reading and search: a read that is
    #       one statement sees one snapshot (see "The document's lock" below).
    #       The lock is on the document's **identifier**, not on its row, and add() takes it
    #       too. The requirement behind that: get(lock=True) must wait for a transaction that
    #       is still *creating* the document, whose row nobody else can see yet. That is what
    #       lets the worker read `None` as "there is no such document" and not as "not yet"
    #       (§8.6) — a task is published before the transaction that queued it commits, and
    #       can be picked up first. A lock on the row cannot give this: there is no row to
    #       wait on. It is taken by a statement of its own, before the read it guards.
    #       update() and delete() take no lock: they come after get(lock=True) in the same
    #       transaction, and the lock must cover the read the write is decided on, not only
    #       the write.

class SourceFile:
    """An uploaded file as it was received: its format and its bytes."""
    mime_type: MimeType
    content: bytes

class DocumentSources(Protocol):
    # The files of a document's uploads (§6): at most two rows per document. Knows no owner,
    # like DocumentsRepo: every call is made in a transaction the use case has scoped.
    def put(self, document_id: DocumentId, version: int, source: SourceFile) -> None: ...
    def get(self, document_id: DocumentId, version: int) -> SourceFile | None: ...
    def delete(self, document_id: DocumentId, version: int) -> None: ...
    def delete_others(self, document_id: DocumentId, version: int) -> None: ...
    # get(): None for an upload that is pending is a defect — its file is written by the
    #        transaction that made it pending — and the use case lets it fail the run (§8.7).
    # delete(), delete_others(): the caller asks for an end state — "that file is gone", "only
    #        this one is left" — so finding nothing to delete is not a refusal, and a retried
    #        transaction reaches the same state.
    # raises: StorageUnavailableError, ConcurrentUpdateError, IntegrityError
    # lock: none of its own — the rows are ordered by the document's lock, which the caller
    #       already holds: from DocumentsRepo.get(lock=True), or from add() for a new document.

class IndexingQueue(Protocol):
    def enqueue(self, document_id: DocumentId, version: int, owner: OwnerSubject) -> None: ...
    # Queues the indexing of one upload. It returns only once the broker has confirmed that
    # it holds the task durably, in the queue the worker reads: a return is a promise that
    # the upload will reach the worker. A broker that accepted the message and had no queue
    # to put it in has not kept that promise, and is a refusal like any other.
    # Called inside the transaction that makes the upload pending, after its writes and before
    # its commit (A-18). A refusal here rolls the upload back; a commit that fails after it
    # leaves a task for an upload that does not exist, which the worker drops (§8.6).
    # The task carries exactly these three values. Two headers travel with it, put there by
    # the adapter, which is built per request — the use case sees neither: the request's
    # X-Request-ID, and when the upload was accepted (wall clock, milliseconds since the
    # epoch, stamped at the publish), from which the run's line measures how long the upload
    # took to become searchable (§8.8).
    # raises: IndexingUnavailableError — the broker is unreachable, or did not confirm within
    #         INDEXING_PUBLISH_TIMEOUT. An application error, in the contract as a 503 (§7.6);
    #         the use case does not translate it.
    # concurrency: safe to call from the pool's threads at once (A-9); how — a connection per
    #              call from a pool, or one guarded by a lock — is the adapter's business. It
    #              takes no database lock, but it runs while its caller holds the document's:
    #              the timeout is what bounds for how long.

class SimilarityScore:
    """The cosine similarity of two L2-normalized vectors, in the range [-1, 1]. A value bound
    to the query-chunk pair rather than to the Chunk itself — it does not become its field."""
    value: float

# VectorSearch is Chunk's read side (DocumentsRepo is the write side, the same database):
# cosine similarity is computed by pgvector on the database's side (A-2), which is why the port
# takes a document_id rather than a list of chunks. A port of its own rather than a method on
# DocumentsRepo: it returns a narrow projection (SearchHit) and never reconstructs the entity.
class VectorSearch(Protocol):
    # Knows no owner, like DocumentsRepo: the search runs in the transaction the use case
    # has scoped (OwnerScope) and sees that owner's chunks only.
    def top_k(self, document_id: DocumentId, query: Embedding,
              k: int, threshold: float) -> list[SearchHit]: ...
    # SearchHit = (chunk_id: ChunkId, text: str, page: PageNumber, score: SimilarityScore)
    # This is a projection, not a duplicate of Chunk: returning the Chunk itself is impossible —
    # its invariant obliges it to carry a vector, and there is no reason to hand a vector outwards
    # and pull it from the database on every search.
    # raises: StorageUnavailableError, ConcurrentUpdateError, IntegrityError
    # lock: none is taken; a search does not block on a concurrent replacement of the document —
    #       a concurrent replacement is visible atomically: before its commit the search returns
    #       the previous set of chunks, after it the new one, and there is never a mixture

class UnitOfWork(Protocol):
    def __enter__(self) -> "UnitOfWork": ...
    def __exit__(self, exc_type, exc_value, traceback) -> None: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...
    # __exit__: commit on a clean exit, rollback and re-raise on an exception
    # raises: StorageUnavailableError, ConcurrentUpdateError, IntegrityError on commit
    # lock: it sets the transaction's boundaries; locks taken inside are held until
    #       commit/rollback

# RateLimiter — there is no port in this layer: both it and its in-memory implementation live in
# holahost_http (LIB-02). The middleware calls the limiter before entering the use case (§8.1
# step 3), so no application-layer port sees it and there is nothing to declare here. The service
# declares only the values: its buckets (bucket_for) and the ceilings by (bucket, is_service).
#
# The platform port's signature is keyword-only and carries is_service:
#     check(*, client_id: str, subject: str, bucket: str, is_service: bool) -> None
#     raises: RateLimitExceededError (carries retry_after)
#     concurrency: check-and-increment must be atomic — otherwise two concurrent requests read
#                  the same pre-increment value, both pass, and the limit leaks.
# is_service is passed in rather than derived from subject == client_id inside the limiter: that
# is a fact about the token model, and it already has an owner — holahost-auth (LIB-01).
# The counters stay process-local (A-8): what became a library is the mechanics, not the
# counters' storage.
```

The signatures follow the project's common convention: a query returns an object, `None` or a list;
a command returns `None` and expresses a refusal through a typed exception; a boolean result is not
used. That is why checking existence and ownership is a separate `get` before the command.

Every method declares its `raises` — an implementation raises nothing beyond what is declared, and
the calling code is obliged either to handle what is declared or to knowingly let it through. The
three storage-failure types and the translation of the driver's vendor errors into them are
platform-level, from `holahost-db`: `application/ports/exceptions.py` re-exports them and adds only
its own `EmbeddingFailedError`. The same goes for `UnitOfWork` — the Protocol is platform-level and
is re-exported in `application/ports/uow.py`. Methods that work with shared state also declare a
concurrency contract — it is part of the business requirement (the atomicity of replacement, A-6),
not a detail of the database implementation.

`FileParser` and `EmbeddingModel` do not take part in a transaction — the worker calls them between
its two (§8.6), so that minutes of CPU do not hold a connection and the document's lock. The one
call that is not storage and still runs inside a transaction is `IndexingQueue.enqueue`, and it is
there on purpose: published before the commit, a task cannot be lost between the two (A-18).

Every `DocumentsRepo`/`VectorSearch` call — an unlocked read and a search included — is obliged to go
inside an explicit `with uow:`; no method has a "lightweight" path without a transaction.

**The document's lock.** One lock per document, on its owner and identifier, held to the end of
the transaction: whatever writes to a document, its chunks or its files takes it first — a new
upload, each of the worker's writes, deletion, and the creation itself. One lock rather than a row
lock beside it, because the identifier's lock alone covers the case the row's cannot (a document
still being created), and a second lock would be a second order to keep. The owner is in it so
that another owner who knows an identifier — row-level security shows them no document — takes a
lock of their own: their read or delete neither waits on the owner's writes nor holds them up. How
it is taken — an advisory lock keyed by the owner the transaction is bound to and the identifier,
one statement for both stacks — is the adapters'; that it is taken is the port's.

It works as an ordering of writers because of the isolation every session runs at — READ
COMMITTED, named on the session by the platform (`holahost_db.TRANSACTION_ISOLATION`) rather than
left to the server's default. Each statement takes a snapshot of its own, so the read after the
lock — a statement of its own — sees everything the previous holder committed. A transaction sees
a change between two of its statements only if someone commits a change to the same rows in
between; under the lock nobody can, so a writer's reads do not move under it. Between the worker's
two transactions the upload may change, and each re-checks it under the lock (§8.6). A read of a
document is one statement. A search is two — the ownership check, then the vector query — and a
document deleted between them answers an empty list instead of a `404`: accepted, rather than a
second isolation level for reads. REPEATABLE READ was tried and rejected: its snapshot comes from
the transaction's first statement — the owner scope's, before the wait — so the read after the
lock would not see the upload the previous holder had just committed; the race tests fail under it.

Each condition is checked rather than assumed: the test database refuses a write to `documents`,
`chunks` or `document_sources` made without its document's lock (a trigger installed in the suite's
database only); the use cases' fakes refuse a write without the lock and a second unlocked read in
one transaction — search declares its two; and the entity refuses a transition of an upload that is
not the last (§4.2).

The application layer's exception classes carry only `details_dict()` — no HTTP status and no declared
`code`. The identity is the class's own name (§7.6), and the status is a detail of the HTTP protocol
that belongs to the interface layer's error mapping, which maps a status onto an exception **type**
(`ERROR_CONTRACT`, one table for both web stacks). That is why two errors can answer
with the same status, and why changing a status touches no class at all.

### 8.1 The common request outline

`holahost_http.RequestIdMiddleware` (parameterized in `interface/http/edge.py`) wraps the whole
application and applies unconditionally to every route, `GET /api/rag-documents/health` included: it
reads `X-Request-ID` (or records its absence) into the logging context, starts the request timer, and
echoes the header back in the response when there was one. The header is never synthesized — only
what already arrived is read.

Then comes the outline, the same for every route except `GET /api/rag-documents/health`:

1. the same `holahost_http.RequestIdMiddleware` — for these routes it no longer only reads the header
   but also requires `X-Request-ID` to be present (which error to answer its absence with is taken by
   the library as an argument — `interface/http/edge.py::MISSING_REQUEST_ID_ERROR`); both real
   entrances (§3.1) guarantee it architecturally — nginx on staging/prod, the CLI tool on dev — so for
   the remaining routes its absence does not stay a silent fact in the log but is treated as a breach
   of contract: `422 InvalidPayloadError` **with empty `details`** — the only `InvalidPayloadError`
   returned before authentication, which is why the reason goes to the log rather than into the body
   (the same discipline as for `401`, §7.6): naming the header would tell a caller who came by the
   wrong path exactly how this checkpoint is passed.
   It does not apply to `GET /api/rag-documents/health` (health checks do not set tracing headers).
   The check is hooked in before authorization (step 2).
2. `holahost_auth.middleware.authenticate(request) -> TokenContext` — validation of the signature and
   the claims; `401` on failure. `TokenContext = (subject, client_id, roles, act)`.
3. `RateLimiter.check(client_id=…, subject=…, bucket=…, is_service=…)` — `429 + Retry-After` when
   exceeded; the bucket is `"ingest"` for create/replace, `"status"` for get and `"read"` for
   search/delete — a split by operation, not by HTTP method (`POST /{id}/search` is `"read"`). The ceiling is set by the pair
   `(bucket, is_service)`: a service token has one counter for the whole integration, an exchanged one
   has a counter per user.
4. The serving stack's request schema — a Pydantic model in `interface/fastapi/schemas`, or a DRF
   serializer over the platform's strict fields in `interface/django/serializers` — parsing and
   validation of the body; `422` on a mismatch, with the same `details.field` under either.
5. The use case call, through `interface/http/operations.py` — what a route does once its request is
   parsed, written once and called by both stacks' routes.
6. The exception mapping — `holahost_http.ErrorAnswers` over `ERROR_CONTRACT`, asked by the serving
   stack's binding — an application exception into a status and an envelope.

### 8.2 UC-R1 "Create a document"

`CreateDocumentUseCase.execute(cmd: CreateDocumentCmd) -> DocumentView`
`CreateDocumentCmd = (owner: str, name: str, content: bytes, mime_type: str)`
`DocumentView = (document_id, name, mime_type, chunk_count, status, failure, created_at, updated_at)`
— the single document representation, shared by creation, replacement and reading; primitives only,
`failure` being `(code, details)` or nothing.

| # | Module and call | What happens |
|---|---|---|
| 1.1 | `domain.value_objects.MimeType(cmd.mime_type)` | the MIME type is determined from the content and checked against the whitelist; otherwise `UnsupportedMediaTypeError` |
| 1.2 | `domain.value_objects.DocumentName(cmd.name)` | length and non-emptiness; otherwise `InvalidPayloadError` |
| 1.3 | the `len(cmd.content) <= MAX_UPLOAD_SIZE` check | otherwise `UploadTooLargeError` (413) |
| 1.4 | `Document.create(DocumentId.new(), owner, name, mime) -> Document` | a new document: `pending`, version 1, no chunks, no attempts |
| 1.5 | `with UnitOfWork(): owner_scope.bind(owner); documents_repo.add(document); document_sources.put(document.id, document.version, SourceFile(mime, cmd.content))` | one transaction: the document's row and its file |
| 1.6 | in the same transaction, last: `indexing_queue.enqueue(document.id, document.version, owner)` | after the writes, so that a task is not published for writes that then fail on their own; `IndexingUnavailableError` → a rollback, and nothing is stored |
| 1.7 | `DocumentView.of(document)` | the transaction has committed: the upload is stored and its task is in the queue |

The content is not opened here. Whether the file can be parsed at all is the worker's to find out
(§8.6), and a caller learns it from the document's `failure`.

### 8.3 UC-R2 "Replace a document"

`ReplaceDocumentUseCase.execute(cmd: ReplaceDocumentCmd) -> DocumentView`

| # | Module and call | What happens |
|---|---|---|
| 2.1 | steps 1.1–1.3, the name only if one was passed | before any transaction: an upload the request refuses must not take the document's lock |
| 2.2 | `with UnitOfWork(): owner_scope.bind(owner); documents_repo.get(document_id, lock=True)` | `None` → `NotFoundError` (someone else's and non-existent are indistinguishable). The lock is taken at once: there is no pipeline left to keep out of the transaction, and it is short |
| 2.3 | if `document.status` is `pending`: `document_sources.delete(document_id, document.version)` | the file of the upload being superseded. Its task, queued or already running, will find a newer version and do nothing (§8.6) |
| 2.4 | `document.submit(new_name)` | the next upload: `version + 1`, `pending`, no attempts, no failure; the name if one was passed. The served content — the chunks, `mime_type`, `chunk_count` — is not touched |
| 2.5 | `documents_repo.update(document)`; `document_sources.put(document_id, document.version, SourceFile(mime, cmd.content))` | `document.chunks` is `None`: the chunks stay |
| 2.6 | in the same transaction, last: `indexing_queue.enqueue(document_id, document.version, owner)` | as step 1.6 |
| 2.7 | `DocumentView.of(document)` | the `document_id` is unchanged |

A `ConcurrentUpdateError` is not retried here (§8.7): the request answers `500` and its caller
repeats it. A transaction that fails after its publish leaves a task behind for an upload that was
rolled back; the worker finds the document a version behind it and drops it (§8.6).

A-6's atomicity no longer rests on this transaction being short. It rests on the version: the
chunks are swapped by one transaction of the worker, which first checks that the upload it indexed
is still the document's last (§8.6).

### 8.4 UC-R3 "Search for fragments"

`SearchDocumentUseCase.execute(cmd: SearchCmd) -> SearchResult`

| # | Module and call | What happens |
|---|---|---|
| 3.1 | `owner_scope.bind(owner)`; `documents_repo.get(document_id)` | `None` → `NotFoundError`; `document.chunk_count == 0` → `DocumentNotReadyError` carrying `document.status` — nothing of this document was indexed yet. The status itself is not what decides: a document that is `pending` or `failed` after a replacement still has content, and is searched |
| 3.2 | validation of `cmd.query`'s length | otherwise `InvalidPayloadError` |
| 3.3 | `EmbeddingModel.embed_query(cmd.query) -> Embedding` | the same model as on ingest |
| 3.4 | `vector_search.top_k(document_id, vector, SEARCH_TOP_K, SIMILARITY_THRESHOLD) -> list[SearchHit]` | one SQL query, with the document filter and the threshold inside it; in the transaction of step 3.1, under the owner bound there |
| 3.5 | `SearchResult(hits)` | an empty list is a valid result |

### 8.5 UC-R4 and UC-R5

`GetDocumentUseCase.execute(cmd: GetDocumentCmd) -> DocumentView` — step 3.1 and the return of the
representation.
`DeleteDocumentUseCase.execute(cmd: DeleteDocumentCmd) -> None` — in a single transaction,
`documents_repo.get(..., lock=True)`, `None` → `NotFoundError`, then `documents_repo.delete(...)`
(the transaction is scoped with `owner_scope.bind(owner)` first, as in UC-R2/UC-R3).
`GetDocumentCmd`/`DeleteDocumentCmd = (document_id: str, owner: str)` — they are set apart as separate
DTOs for uniformity with the Cmd pattern of UC-R1–UC-R3, not because there are more than two
parameters here.

There is no pipeline here, so the lock is taken straight away and the transaction is short anyway.
The chunks and the files go away by cascade at the database level (`ON DELETE CASCADE`, §6) — there
is no separate call for them, `Document` is its own aggregate (§4.3). A concurrent replacement waits
on the same lock: it either makes it before the deletion or gets a `NotFoundError`. Deletion does
not reach into the queue: a task of the deleted document stays there, and when the worker takes it
up it finds no document and drops it (§8.6).

### 8.6 UC-R6 "Index a document"

`IndexDocumentUseCase.execute(cmd: IndexDocumentCmd) -> IndexingResult` — steps 6.1–6.8.
`FailIndexingUseCase.execute(cmd: FailIndexingCmd) -> IndexingResult` — step 6.9.
`IndexDocumentCmd = (document_id: str, version: int, owner: str)` — a task's three values.
`FailIndexingCmd = (document_id, version, owner, code, details)` — the same three, and the failure.
`IndexingResult = (outcome, attempt, chunk_count, failure)` — `outcome` is `indexed`, `failed` or
`skipped`; it is what the task reports (§8.8), and nothing reads it back.

The two are the two halves of a run, and the task joins them (§8.7). `IndexDocumentUseCase` ends in
`indexed` or `skipped`, and **raises** a refusal — of the file, of the run's time limit, of the
attempt cap — with nothing written but the attempt. `FailIndexingUseCase` is the one way an upload
ends `failed`: the task calls it with the refusal the run raised, or with `InternalError` for what
nobody foresaw. One application service writes every failure, so the check that guards it is
written once.

Every write of the worker is preceded by one and the same check, made under the document's lock:
**is this upload still the document's last, and still `pending`?** Below it is "the check". Whatever
it finds instead — no document, another version, another status — the answer is the same: `skipped`,
and the run writes nothing.

| # | Module and call | What happens |
|---|---|---|
| 6.1 | `with UnitOfWork(): owner_scope.bind(owner); documents_repo.get(document_id, lock=True)` | the check. The lock waits out a request that is still writing this document, one that is creating it included (§8.0), so what is read here is final. No document → the request that queued the task was rolled back, or the document was deleted since. A version **behind** the task's → a replacement that was rolled back after it had published. A version **ahead**, or a status other than `pending` → the upload was superseded, or this task is a repeat of one that finished. All of them → `skipped` |
| 6.2 | in the same transaction: `document.attempts >= MAX_INDEXING_ATTEMPTS` → `IndexingAttemptsExhaustedError` is raised, with nothing counted; the task records it through step 6.9 | the indexing of this upload kept starting and never finished |
| 6.3 | in the same transaction: `document.start_attempt(version)`; `documents_repo.update(document)`; `document_sources.get(document_id, version) -> SourceFile` | the attempt is committed **before** the work starts, so a run that is killed mid-work has been counted. The run's clock starts here |
| 6.4 | `FileParser.parse(source.content, source.mime_type) -> list[TextFragment]` | outside any transaction, like every step up to 6.8; text with page provenance, all in memory; the parser raises `DocumentParseError` itself |
| 6.5 | the check of the total length and of `MIN_EXTRACTED_TEXT_CHARS` | otherwise `EmptyDocumentError` / `ParsedTextTooLargeError` |
| 6.6 | `TextChunker.split(fragments) -> list[TextFragment]`; the `len(fragments) <= MAX_CHUNKS_PER_DOCUMENT` check | the window and the overlap by the model's tokenizer; otherwise `TooManyChunksError` — refused here, before anything is embedded |
| 6.7 | `EmbeddingModel.embed_texts(...)` a batch at a time (§3.7); `Chunk.create(document_id, index, fragment, embedding)` for each | the most expensive step |
| — | after each of steps 6.4–6.6 and after each batch of 6.7: has the run taken longer than `INDEXING_TIME_LIMIT`? | → `IndexingTimedOutError` is raised; the task records it through step 6.9. The run asks its own clock; nothing interrupts it from outside |
| 6.8 | `with UnitOfWork(): owner_scope.bind(owner); documents_repo.get(document_id, lock=True)`; the check; `document.complete(version, source.mime_type, chunks)`; `documents_repo.update(document)`; `document_sources.delete_others(document_id, version)` | a second transaction, so the owner is bound again. The check failing here — a newer upload arrived, or the document was deleted, while the vectors were being computed — is `skipped`, and the vectors are thrown away. Otherwise one call replaces the old chunks wholesale, the upload becomes `indexed`, and its file is the only one left. A concurrent search sees the previous content until the commit |
| 6.9 | `FailIndexingUseCase`, called by the task with a refusal the run raised — of steps 6.4–6.6, the time limit, the attempt cap — or with `InternalError`: `with UnitOfWork(): owner_scope.bind(owner); documents_repo.get(document_id, lock=True)`; the check; `document.fail(version, IndexingFailure(code, details))`; `documents_repo.update(document)`; `document_sources.delete(document_id, version)` | the upload becomes `failed` with the failure's identity and `details`; its file is deleted — it will not be indexed again; the served content, if there is any, is untouched. The check failing here is `skipped`: a newer upload is never marked `failed` by an older one's run |

Why the check and not a lock held throughout: the work between the two transactions takes minutes,
and holding the document for that long would block every replacement and deletion of it. The
version makes that unnecessary — each transaction re-reads the row and acts only on what is still
true.

Why the same check on the failure path: without it a first upload that fails late would mark a
second, newer upload `failed` and delete its file.

Why a refusal is raised and recorded by another use case, not recorded where it happens: a run
ends `failed` for reasons that arise in four places — the start (the attempt cap), the pipeline (the
file, the clock), the entity at the swap (the chunk count), and the task itself (what nobody
foresaw). Raising each to one caller lets one application service write that transaction, under
the check, once — and leaves `IndexDocumentUseCase` with the two outcomes it decides itself.

Why the run asks its own clock instead of being interrupted: an exception injected from outside
lands wherever the run happens to be — inside a commit, or inside an adapter that wraps whatever
it catches into its own error, as the embedder's does — and a time-out there would be recorded as a
defect. A check between steps can only happen at a point the use case chose. What it cannot bound
is one call that never returns; that is what the hard limit is for (§8.7).

Why "no document" is an answer and not a "not yet": a task is published before the request that
queued it commits (A-18), so the worker can hold the task before the document exists for it. A
pause and a second look would be a guess at how long a commit takes, and a wrong guess drops the
task of an upload that then commits — the one state this design exists to exclude. The document's
lock removes the guess: the request holds it until it ends, and the worker's first read waits for
it.

### 8.7 Handling the declared exceptions

A request and a task handle the same exception differently, because they can do different things
about it: a request can only answer, and a task can be run again later. First, in a request:

| Port exception | Who handles it | How |
|---|---|---|
| `UnsupportedMediaTypeError` | the use case raises it at step 1.1 | outwards a `415` through the handler's type-based dispatch (R-22) |
| `IndexingUnavailableError` | `IndexingQueue.enqueue` raises it directly | the use case neither translates nor intercepts it — it is already an `ApplicationError` type (§8.0); it leaves the `with`, which rolls the upload back; outwards a `503` |
| `EmbeddingFailedError` (a search) | **nobody along the way** — a deliberate pass-through | outwards a `500 InternalError`; a model failure is not recoverable by a retry within the request and must not be masked |
| `ConcurrentUpdateError` | a deliberate pass-through up to the handler | outwards a `500 InternalError`; the caller repeats the request. Not retried within it: every write of a document takes its one lock first, so two writers cannot deadlock, and READ COMMITTED raises no serialization failure — what is left is a lock wait or a statement that outran its timeout (a swap of a document at the limit holding the lock — "Deferred decisions"), which a retry inside the same request would only repeat |
| `StorageUnavailableError` | a deliberate pass-through up to the handler | outwards a `500 InternalError`; a retry within the request is pointless |
| `IntegrityError` | a deliberate pass-through up to the handler | outwards a `500 InternalError`; this is a defect — the entities' invariants or the lock should have removed the conflict earlier |
| `RateLimitExceededError` | the middleware, before the use case | `429` + `Retry-After` from the exception itself |
| `NotFoundError`, `DocumentNotReadyError` (application, not a port) | the handler | `404`, `409` |
| `DomainValidationError` with a `field` set (a VO/entity, an invariant broken by the caller's data) | the use case, at the very construction that can raise it | translates it into its own error from §7.6 (`InvalidPayloadError`, `UnsupportedMediaTypeError`), taking `field` from the exception (US-R01) |
| `DomainValidationError` without a `field` (VO invariants, `TextFragment`/`SimilarityScore` included — the application layer, §4.1) | a deliberate pass-through up to the handler | outwards a `500 InternalError`, the reason going to the log only; this is an internal defect, caused by nothing in the request, and there is nothing to translate it into a `4xx` with |

Then, in a task (§8.6). "The task" below is the function in `interface/worker/index_document.py`
that calls the two use cases; it is to a run what the handler is to a request.

| What happened | Who handles it | How |
|---|---|---|
| `DocumentParseError` (`FileParser.parse` raises it directly), `EmptyDocumentError`, `ParsedTextTooLargeError`, `TooManyChunksError` (step 6.6) | the use case raises it; the task records it through `FailIndexingUseCase` (step 6.9) | recorded as the upload's `failure`, identity and `details` as they are; nothing is tried again — the same file gives the same refusal |
| `ChunkCountExceededError` from `Document.complete` at step 6.8 (a subclass of `DomainValidationError`) | the use case | a backstop: step 6.6 has already refused a document with too many chunks, before the embedding. If the entity refuses one all the same, the use case translates it into `TooManyChunksError` and raises that, for the task to record through step 6.9 — rather than let the one invariant that is the owner's to fix be reported as a defect |
| the run's own time limit (the check after each step), the attempt cap (step 6.2) | the use case raises it; the task records it through step 6.9 | recorded as `IndexingTimedOutError`, `IndexingAttemptsExhaustedError` |
| `StorageUnavailableError`, `ConcurrentUpdateError` — in any of the worker's transactions, recording a failure included | the task writes its line (§8.8), then lets the exception go; Celery retries the task (`autoretry_for`) | the transaction was rolled back, so nothing of it was written. Celery publishes the task again, with the same values and headers, after the pause of §3.7 and **without a count limit**, and acknowledges the old message; the run starts over, the vectors computed again. Nothing is recorded on the upload — while the database is away there is nowhere to record it — and the worker takes the next task meanwhile. If the failure is this upload's own — a write that never fits the timeout — each run that got as far as counting its attempt spends one, and `MAX_INDEXING_ATTEMPTS` ends the upload |
| `EmbeddingFailedError`, `IntegrityError`, an `UnsupportedMediaTypeError` from the parser (the request accepted this type, so here it is a defect), any other `DomainValidationError`, anything nobody foresaw | the task | `FailIndexingUseCase` with `InternalError`, the type and the reason going to the log only. The run is not repeated: a defect repeats, and the owner can upload again |
| the process was killed — out of memory, `INDEXING_HARD_TIME_LIMIT`, a rollout | nobody: no code runs | the broker still holds the task, unacknowledged, and delivers it again, however many times that takes — its own limit on redeliveries is switched off (A-20). The next run finds the attempt counted (step 6.3) |
| the task cannot be run at all — a name the worker does not know, arguments it does not take, a body it cannot read, an exception outside the task's guard (the run's storage could not be composed), a retry whose publish failed | Celery rejects the message without requeueing; RabbitMQ dead-letters it | kept in `indexing.dead`, not dropped (A-20); the worker writes a `task_dead_lettered` line, which an alarm watches. A release's defect, every one: the upload reads `pending` until an operator fixes the cause and moves the task back (the runbook's shovel), and the moved-back task runs under the same check as any other — one superseded since does nothing |

The pause is spent in RabbitMQ, not in the worker: Celery publishes the retried task to the queues
of its native delayed delivery, which hand it back to the indexing queue's exchange once the pause
is over. That is why the exchange is a topic one — on a quorum queue, Celery's delayed delivery
binds only a topic exchange; through a direct one the worker would hold the delayed task itself
until it is due, idle meanwhile — the very cost the retry is meant to remove. A task rejected
without requeueing leaves the queue for `indexing.dead` through the default exchange, and only once
that queue has confirmed it (`at-least-once` dead-lettering, which needs the queue's overflow mode
to refuse publishes rather than drop the oldest — inert here, with no length limit set). The vectors a failed run computed are thrown away with it: what a retry costs is
the run again, and that is cheaper than what waiting in the run cost — the worker's one process
held for as long as the database was away.

Only a database that is away leaves the task as an exception, and only after the task's own line
about it. Celery would log what escaped — a traceback and the message, in a format of its own, past
the log allowlist (US-R11) — so the task turns every other outcome into an `op_completed` line
(§8.8), and Celery's own loggers are quietened; a dead-lettered task is told by the worker's own
`task_dead_lettered` line, not by Celery's.

What tells the client half from the internal one is `field`; the absence of a separate type for an
internal defect is deliberate — the calling code does not react to it in any way, it simply flies
upwards. `ChunkCountExceededError`, on the other hand, is a type, and by exactly the same rule:
`Document.complete` raises `DomainValidationError` on several invariants, of which only one is the
client's, and the use case is obliged to pick out precisely that one while letting the others
through as a defect. A choice made by string (`field == "chunk_count"`) is invisible to the type
checker and quietly stops matching when the field is renamed — from that moment on an internal defect
starts being returned as the caller's error. Where a `try` wraps a single construction that can only
fail in its own way (`DocumentName`, `MimeType`) there is nothing to choose between — there the base
type with a `field` is enough and no subclass is introduced.

An untranslated `DomainValidationError` is caught by one explicit handler in the interface layer —
there is no decorator on top of every use case: it would be implicit in both directions (easy to
forget on a new use case, and, since `DomainValidationError` is itself a `ValueError`, it would
swallow the client half too, returning a `500` where §7.6 requires a `422`).

### 8.8 The operation-completed event

A metric is a structured log event; aggregation is set on the log-collection side (Stage 11). The
event's name, the core of its fields (`request_id`, `client_id`, `sub`, `route`, `outcome`,
`duration_ms`, `error_reason`) and the levels are a **platform contract** — see the framework
specification, "The operation-completion event contract". Here there is only what this service adds on
top of the core; the metrics themselves, technical and product alike, are gathered in the "Metrics"
section after the backlog.

```
op_completed { <the platform core>,
               document_id?,
               version?, attempt?,                            # a task run only
               stage_ms: { parse, chunk, embed, persist }?,   # a task run only
               chunk_count?,                                  # a task run only
               since_accepted_ms?, redriven?,                 # a task run only
               hits?, top_score? }                            # search only
```

The service's own fields are declared as a list in `config/logging.py` — they are `document_id`,
`version`, `attempt`, `chunk_count`, `hits`, `top_score`, `stage_ms`, `since_accepted_ms`,
`redriven`; that is also where they are passed into `configure_logging`. The core comes from
`holahost-observability` and is not repeated here; refusals before routing are written by
`holahost_http.log_rejection`, so even a request that never reached a handler has an event.

`since_accepted_ms` is how long ago the run's upload was accepted — measured on the wall clock
from the stamp the publisher put in the task's message (§8.0, `IndexingQueue`), so it holds the
wait in the queue, every earlier run and every retry's pause, which `duration_ms` (this run alone)
does not. On a successful line it is the upload's time to searchable — ingest, as a caller
experiences it. `redriven` says the task came back from the dead-letter queue, moved back by an
operator (§8.7): RabbitMQ records the dead-lettering in the message's `x-death` header — the
indexing queue's rejection, told apart from the expiry a retry's pause also leaves there — and the
shovel that moves it back keeps the header. Celery drops the header from a task it retries, so a
redriven task the database is then away for runs again as a first delivery. Its upload was counted when it was dead-lettered, so the upload-level
metrics leave a redriven line out rather than count the upload twice (Metrics).

**An upload writes two kinds of line, and they answer different questions.** The request writes one
— `POST /documents` or `PUT /documents/{id}` — which says the upload was *accepted*, and how long
that took. Each run of the worker writes one with `route: "TASK index_document"`, which says what
*became* of it: the stages, the chunk count, the outcome. The task's line carries the `request_id`
of the request that queued it and the owner as `sub`, so one identifier finds both; it has no
`client_id`, which is the accepting line's to tell (the framework specification, "The
operation-completion event contract").

**`route` arrives in three different formats, and that is a load-bearing fact for every filter.** On
a request's success the router writes the *template* without the prefix — `POST /documents`,
`PUT /documents/{id}`, `POST /documents/{id}/search`, `GET /documents/{id}`,
`DELETE /documents/{id}`. On a refusal the platform's handler writes `f"{method} {request.url.path}"`
— the **resolved** path, with the `/api/rag-documents` prefix and the real `document_id`. The prefix
never appears on the successful path, so its presence alone reliably separates a refusal from a
success without reading `outcome`. A task's line is `TASK index_document` whatever its outcome — it
has no path to resolve — so for tasks the outcome is read from `outcome`.

`outcome` is either `success`, or an error's identity (the class name), or a bare numeric status. The
identities have no common prefix, so "all 4xx" cannot be expressed by a single filter — the refusal
share is computed through the `route` format, and specific refusals are enumerated by name.

A task's `outcome` takes the same kind of value and one more:

| `outcome` of a task's line | Meaning | Level |
|---|---|---|
| `success` | the upload was indexed | `INFO` |
| `skipped` | there was nothing to do: the upload was superseded, already finished, or its document is gone. At `ERROR`, with `error_reason`, when the run met what nobody foresaw and then found its upload superseded or gone: the defect is the service's, but no upload ended `failed` for it, so it is not counted as one | `INFO` |
| a refusal of the file — `DocumentParseError`, `EmptyDocumentError`, `ParsedTextTooLargeError`, `TooManyChunksError` — or `IndexingTimedOutError` | the upload ended `failed`, for a reason that is the file's | `WARNING` |
| `IndexingAttemptsExhaustedError`, `InternalError` | the upload ended `failed`, for a reason that is the service's | `ERROR` |
| `StorageUnavailableError`, `ConcurrentUpdateError` | the database was away for this run; nothing of it was written, and Celery runs the task again (§8.7) — the upload is not ended, its next line ends it | `WARNING` |

A run that is killed writes no line: there is no code left to write it. That is why the number of
attempts is a field — the next run's line says `attempt: 2` — and why a worker that died for good is
caught by the absence of lines, not by a line (Metrics).

A task the worker could not run at all writes no `op_completed`: it never reached the task's
guard. The worker writes `task_dead_lettered` instead, at `ERROR`, when the message is rejected into
the dead-letter queue — `outcome` the error's type (`UnreadableMessage` for a body it could not
read), and the request id, owner, document and version the message named, where it could be read,
with `redriven` as above.

Separately, a `startup_completed` event is written at start-up with the embedding model's load time
and the migrations' result — it explains readiness failures after a rollout. The worker writes its
own when its process is ready to take tasks.

Document content, query text and tokens do not get into the events (US-R11).

---

## Stage 11. Infrastructure

The environments, the composition of the dev stack, the terraform roots (`infra/common`,
`infra/envs/<env>`), state storage, handling of secrets and the requirements for the runbook are the
framework specification's defaults, section "A service's infrastructure — defaults". Only the
deviations and additions are here.

| Resource | Difference |
|---|---|
| **The database container** in the service's compose | the image is `pgvector/pgvector:pg16` rather than plain Postgres: the schema (§6) needs the `vector` extension, which is created by the first migration |
| **The worker container** — added on top of the default | the application's image with another command (the framework specification, "Brief: work outside the request"). On the project's own network only; no port; its own log stream in the service's log group. The image's health check asks the HTTP route, which the worker does not serve, so the compose file switches it off for this container. Its stop grace period is long enough for a short task to finish; a long one is cut by a rollout and delivered again. A task queued by one release is run by the next, so the task's name and its three values change under the rule migrations follow: compatibly, a breaking change split across two releases |
| **The broker container** — added on top of the default | the official RabbitMQ image at a pinned version, on the project's own network only, with no port published. A named volume and a **fixed hostname**: RabbitMQ keeps its data under its node's name, which contains the hostname, so a container recreated under a new one starts empty beside the old data. The application does not wait for it to start: an upload answers `503` while it is away, and everything else works |
| **The `model-cache` volume** — added on top of the default | mounted into the application's container and into the worker's; without it the library downloads the embedding model anew for every rebuilt image, and on staging/prod that lengthens the first response after a rollout (the load time is visible in `startup_completed`, §8.8) |
| **Secrets in SM** (`infra/envs/<env>`) | the set of secrets is in §3.8, the "Secrets (staging / prod)" row; it is not duplicated here. The service has no external providers, so no keys to them appear in SM, and the broker has no secret (§3.8, "The task queue") |
| **Requirements on the instance** | besides the database and the broker, the instance carries the embedding model **in the memory of every process that embeds** — the application and the worker, so twice from the start; when choosing the instance size that is a line item of its own, and it multiplies as the number of processes grows (E-3). The database volume holds the uploaded files as well as the index: its size grows with the corpus itself, not only with the chunks cut from it |
| **`infra/common`, ECR** | no difference: a call to the platform's `service-ecr` module with the service's name — one repository, since the worker runs the application's image |
| **Alarms** (`infra/envs/<env>`) | the alarm on `5xx` and the filters for authorization and limit refusals come from the platform's `service-observability` module. On top of it: the p95 of ingest (acceptance to searchable), of an upload request and of search, the two success shares, the alarm on uploads that were accepted and never finished, the alarm on a dead-lettered task, and the route metrics of §8.8 — they need to know the route, so they live in the service's root |
| **The runbook's "A task in the dead-letter queue"** | what the alarm means, how to read the line, and the replay: a dynamic shovel (the broker's `rabbitmq_shovel` plugin, enabled when it is needed) that moves what `indexing.dead` holds back through the queue's exchange and then removes itself |
| **The runbook's "Verify" section** | the characteristic operation is to create a document, read it until it is `indexed`, find a fragment in it and delete it; in the logs, look at the task's `op_completed` with the `stage_ms` breakdown. The runbook also answers what to do about a document that stays `pending` |

---

## Stage 12. CI/CD and conventions

Branches, commits, static analysis, pre-commit, the composition of the pipelines, the rollout strategy
and the repository's settings are the framework specification's defaults, section "CI/CD and
conventions — defaults". Only the deviations and additions are here.

| Item | Difference |
|---|---|
| **Tests in `ci`** | on top of the unit tests, an integration run against a running `pgvector` is mandatory: a schema with the `vector` type and a query with a distance operator are not checked by fakes. The database container is brought up by the job itself |
| **Tests of the queue** | three levels, each catching what the one before cannot. The use cases, on fakes: one test per branch of the check (§8.6) — a superseded upload, a deleted document, an upload that was rolled back, the attempt cap, a repeated task, a failure that arrives after a newer upload — and one per way a run ends: each refusal raised for the task to record, the time limit reached inside the embedding, a database that is away leaving the run as an exception with nothing written. The task function, called directly on a real Postgres, both stacks: no broker is needed to test what a task does — including that a task picked up before its upload's request has committed waits for it, and one whose request rolled back is skipped at once. And a real RabbitMQ container, brought up by the job itself, for what only a broker shows: the image's worker command indexes a queued upload, on each stack; a worker killed mid-task resumes and the attempt is counted; a task the database was away for comes back through Celery's delayed delivery and indexes, its attempt counted once and its line not `redriven`; a task the worker cannot run is dead-lettered once, and the runbook's shovel moves it back to a worker that tells it `redriven`; tasks survive a restart of the broker; the queue is declared durable, of the quorum type, behind a topic exchange, with no delivery limit and with its dead-lettering; a publish to a stopped broker fails within `INDEXING_PUBLISH_TIMEOUT`, one after the broker closed the application's connection goes through, and one to a broker with no such queue does not succeed into nothing; a worker whose child cannot build what a run needs runs no task, and the queued task is still in the queue afterwards. The end-to-end suites keep running without a broker, on a queue double the test drains after the response |
| **Tests of the document's lock** | the conditions READ COMMITTED rests on (§8.0, "The document's lock") are checked, not assumed. The suite's database — and only it — carries a trigger on `documents`, `chunks` and `document_sources` that refuses a write by a transaction not holding that document's lock; every integration test of either stack writes under it. The use cases' fakes refuse a write without the lock and a second unlocked read in one transaction. Each stack's sessions are shown to run at READ COMMITTED against a database whose own default is another level |
| **The grounding test** | a contract test: a document with a unique sentinel fact → a search for that fact returns the fragment containing it. It catches a retrieval regression that the unit tests let through (the threshold, normalization, a mismatch between the ingest model and the query model) |
| **`docker build` in `ci`** | the image is heavy because of `onnxruntime`; the layers are cached, but the model is **not** baked into the image (§11), so the size is kept in check by a separate step in the pipeline |
| **Migrations** | the first migration creates the `vector` extension and needs privileges that the database owner has in the service's container; on a managed DBMS that would become a separate question |
| **Smoke after a rollout** | `GET /api/rag-documents/health` answers `200` only after the model is loaded into memory, and on a cold volume it is downloaded first. The smoke check is obliged to retry until readiness within a bounded waiting window, otherwise the rollout will fail spuriously. The smoke check says nothing about the worker: a rollout whose worker does not start is green, and is caught by the alarm on uploads that never finish (Metrics) |
| **The order in `deploy`** | no difference: migrations before the containers come up. A rollout recreates the worker as well, so a run in progress is cut and its task delivered again — one attempt spent (§3.7) |
| **Two web stacks** | the service ships both (ADR A-16), so the framework specification's tests for such a service are mandatory here: the catalogs the two migration tools build are compared — the `vector` extension, the RLS switches and every policy included; the migration step of either stack, run against a database the other built, fails and leaves its tables as they were; every end-to-end test runs against both applications; a parity suite compares their answers to the same requests; a document one stack ingested is read, searched, replaced and deleted by the other, and an upload one stack accepted is indexed by the other's worker; and the image's commands — the application's and the worker's — are started as processes for each. The end-to-end tests are written on the platform's framework-free client (`holahost_http.testing.AsgiClient`). `ci-image` builds an image of each stack and checks that it carries that stack and nothing of the other |

---

## Stage 13. Backlog

### Shared libraries

Developed within the scope of this specification and mandatory from this point on for every
subsequent service (the framework specification, "Reusable shared entities").

- `LIB-01` `holahost-auth` — offline JWT validation: parsing, a fixed `alg`, the signature by `kid`, the standard claims with a skew allowance, a JWKS cache with a single re-fetch, the token context, the 401/403 discipline with no details in the body (A-5)
- `LIB-02` `holahost-http` — the error envelope and `PlatformError`; the `X-Request-ID`, body-limit and rate-limit middlewares and their order (`edge_stack`); `RateLimiter` and its in-memory implementation; the exception → answer mapping driven by a service's contract (`ErrorAnswers`); the platform errors
- `LIB-03` `holahost-observability` — the JSON logger, the field allowlist mechanism, the core of the `op_completed` fields, the free-text scrubber
- `LIB-04` `holahost-db` — the three storage-failure types and the classification of driver errors by SQLSTATE, the `UnitOfWork` port, the retry on a conflict, the settings for the two Postgres identities, the pool and timeout limits and the isolation every session runs at, the RLS constants, role provisioning

These four know no web framework and no ORM. Each web stack consumes them through its bindings, which export the same names for the same roles: `holahost-fastapi` (`create_edge_app`, the exception handlers, `current_token`, the published error schemas, the `bearerAuth` declaration) and `holahost-sqlalchemy` (the engine factory, the unit of work, `translate_db_errors`, the RLS binding and the start-up guard, the skeleton of Alembic's `env.py`, the migration run) for the FastAPI stack; `holahost-django` (the same roles on Django REST Framework and Django ORM) for the Django stack.

### Backend — Domain

- `R-01` Value objects — the identifiers, `OwnerSubject`, `DocumentName`, `MimeType`, `ChunkIndex`, `PageNumber`, `Embedding` with dimension and norm checks, `DocumentStatus`, `IndexingFailure`
- `R-02` The `Document` and `Chunk` entities — the factory methods, the invariants of §4.2–4.3 and the upload's transitions: submit, start an attempt, complete, fail — the last three naming the upload they are for
- `R-03` Domain exceptions

### Backend — Application

- `R-04` The ports of §8.0 — protocols with declared `raises` and a concurrency contract; includes `TextFragment` and `SimilarityScore` (the application layer, not the domain — §4.1), `DocumentSources` and `IndexingQueue`
- `R-05` DTOs — the use cases' commands and `DocumentView`
- `R-06` Application exceptions and their identities on the wire and in `failure`; the closed list of an upload's failures
- `R-07` UC-R1 — creating a document: the document, its file and its task in one transaction
- `R-08` UC-R2 — replacement: the next upload under the document's lock, superseding one still pending
- `R-09` UC-R3 — search with a threshold and top K; the refusal of a document with nothing indexed
- `R-10` UC-R4 and UC-R5 — metadata and deletion
- `R-33` UC-R6 — indexing: the check before every write, the attempt counted before the work, the pipeline between two transactions with the embedding in batches and the run's own time limit, every refusal raised to the task; `FailIndexingUseCase`, the one way an upload ends `failed`

### Backend — Infrastructure

- `R-11` Typed settings and loading the secrets at start-up
- `R-12` The database schema and the first migration — the `vector` extension, the tables, the constraints, the indexes
- `R-13` The documents repository (a document as an aggregate over chunks, §4.3) on SQLAlchemy Core; the Row-Level Security policies (§6) as the mechanism of owner isolation. The UoW, the translation of driver errors and the owner binding come from `LIB-04`
- `R-14` Vector search on `pgvector` — one query with the filter, the threshold and a `LIMIT`
- `R-15` PDF, DOCX, MD and TXT parsers with page provenance
- `R-16` A chunker on the model's tokenizer — the window and the overlap, without crossing fragments
- `R-17` The `fastembed` embedder — loading the model at start-up, the cache in a volume, thread safety
- `R-18` The ingest/status/read buckets, the mapping of routes onto them and the ceilings by identity kind; the counter is `InMemoryRateLimiter` from `LIB-02`
- `R-19` The declaration of the service's own event fields (`document_id`, `version`, `attempt`, `chunk_count`, `hits`, `top_score`, `stage_ms`, `since_accepted_ms`, `redriven`) on top of the core from `LIB-03`; the `stage_ms` instrumentation in the task layer
- `R-34` The upload's state and the stored files — the columns of `documents`, the `document_sources` table and its policy, as a migration of each tool; the `DocumentSources` adapter of each stack; chunk inserts in batches; the document's one lock, taken by its identifier, in `add()` and in `get(lock=True)` of each stack's repository; the suite's trigger refusing a write without it
- `R-35` The task queue — Celery's configuration (a durable quorum queue behind a topic exchange, with no delivery limit and with at-least-once dead-lettering into `indexing.dead`; publisher confirms; acknowledgement after the task; redelivery of a killed or timed-out run; the hard time limit; the time a child process is given to start; Celery neither takes over the loggers nor redirects the process's output) and the `IndexingQueue` adapter with its publish timeout and its two headers; written once, for both stacks

### Backend — Interface

- `R-20` The FastAPI application, the router, the request and response schemas
- `R-21` The middlewares — `request_id`, authorization through `LIB-01`, rate limit
- `R-22` `ERROR_CONTRACT` — the "error → status" table, the refusal logger and the list of types that answer `500` mutely; the mechanics come from `LIB-02`
- `R-23` `GET /api/rag-documents/health` with a database check and a model-readiness check
- `R-24` The composition root — assembling the dependency container
- `R-36` The indexing task — the function that calls UC-R6, records what the run raised or nobody foresaw through `FailIndexingUseCase` (§8.7), lets a database that is away go to Celery's retry after its own line, times the stages and writes the completion event; the worker's Celery application: the retry (`autoretry_for`, a growing pause with jitter, no count limit), the dead-letter queue declared by the consumer, the `task_dead_lettered` line; the worker's entry point per web stack behind one Celery target: configuration alone in the parent process; the database handle, the RLS guard and the model built in the pool's child, which exits if it cannot build them and runs no task before it has

### Infrastructure

- `R-25` The Dockerfile and `docker-compose.yml` — the application, the worker, `pgvector`, RabbitMQ, the database, broker and model-cache volumes
- `R-26` The `infra/common` TF root — a call to the platform's `service-ecr` module
- `R-27` The `infra/envs/<env>` TF root — a call to the platform's `service-observability` module (the log group, the SNS topic, the `5xx` alarm), its own value-less secrets, the metric filters of the "Metrics" section, seven alarms (ingest p95, upload p95, search p95, two success shares, uploads accepted and never finished, a task dead-lettered) and a dashboard on which **every** published metric is visible — the lost uploads among them: a filter with no alarm and no widget is a metric nobody will ever open
- `R-28` `docs/runbook.md` — sections per environment, the four mandatory questions

### CI/CD

- `R-29` The trigger stub and the `ci` pipeline — the hooks, the unit tests, the integration run against `pgvector` and against RabbitMQ, the grounding test, `docker build`, `terraform plan`
- `R-30` The `deploy-staging` pipeline — apply, build and push, SSM with the migrations and the rollout, smoke with a wait for the model to warm up
- `R-31` The `promote-prod` pipeline — resolving the digest without a rebuild, the migrations, the rollout, smoke, the approval gate
- `R-32` The Makefile — `include ../../make/common.mk` plus the service's name and the image size ceiling

---

## Metrics

The single source is the structured log event (A-14): there is neither a metrics agent nor Prometheus
in the topology, so **everything listed here is derived from `op_completed`'s fields** — by a standing
filter when a number can be got out of the line, and by a Logs Insights query over the same group when
unique values or a ratio of metrics are needed. A metric with no field behind it in the event does not
appear here — instead there is a line about what is missing. The event's shape is §8.8; the core of
the fields and its name are a platform contract (the framework specification).

The filters are split between two places, and the boundary runs along knowledge of the service: what is
derived from the `op_completed` core and knows nothing about routes lives in the platform's
`service-observability` module and is written once for the whole platform; everything that matches a
route name, one of the service's own error identities or a domain field lives in this service's
`infra/envs/<env>/observability.tf`, next to the names it matches on.

The literals in the filters are a contract copied by hand: an error class renamed in the code but not
renamed in TF quietly stops matching, and `treat_missing_data = "notBreaching"` reads a dead metric as
health. That is why the tables below name the field and the value verbatim.

### Technical metrics

They answer the question "is the service healthy and within its budgets?".

| Metric | Source | Where the filter is | Alarm | Why |
|---|---|---|---|---|
| 5xx rate | `outcome = InternalError`, `AuthenticationUnavailableError` or `5*` | the module | yes | the service's own failures, and the one that is not: tokens cannot be validated at all. The filter reads `outcome`, not the route, so it also counts a task's line that ended `InternalError` — a defect in the worker rings the same alarm as one in a request. It does not count `503 IndexingUnavailableError`, which is logged under its own identity; a broker outage shows in the ingest success rate below |
| ingest p95 duration | `since_accepted_ms` of the task's lines with `outcome = success` and `redriven` false | the service | yes, `extended_statistic = p95` | keeping `INGEST_P95_BUDGET` in check: the time a caller waits from the upload's acceptance to a searchable document — the queue's backlog, slow runs and a database the runs keep being retried for all show here, which is why there is no separate alarm on one run |
| upload p95 duration | `duration_ms` where `route = POST /documents` or `PUT /documents/{id}`, `outcome = success` | the service | yes | keeping `ACCEPT_P95_BUDGET` in check; it is what a slow broker or a slow write of the file shows up in |
| indexing run duration | `duration_ms` of the task's lines with `outcome = success` | the service | no | one run's part of ingest: read against the ingest p95, it says whether the time goes to the runs or to the queue |
| search p95 duration | `duration_ms` where `route = POST /documents/{id}/search` | the service | yes | keeping `SEARCH_P95_BUDGET` in check |
| ingest success rate | metric math `success / (success + failure)` over accepting and indexing together. Success: a task's line with `outcome = success`. Failure: an upload request's line at `level = ERROR` (a 5xx — the resolved upload path), a task's line with `IndexingTimedOutError`, `IndexingAttemptsExhaustedError` or `InternalError`, and `task_dead_lettered`. A task's line counts only with `redriven` false | the service | yes | of the uploads the service could have made searchable, the share it did. On neither side: a refusal of the file — it does not parse, holds no text, is too long — which is the caller's file, not the service's failure; a `4xx` of the request; `skipped`; and a run the database was away for, which Celery runs again. One rate rather than two because a caller experiences one upload: **acceptance alone cannot stand in for it** — with every run failing, every request still answers `202` |
| uploads accepted and never finished | metric math over a window longer than the time limits: upload lines with `outcome = success` were written, and no task line was | the service | yes | the only thing that notices a worker that is not running, or a queue that lost its tasks: neither writes a line, the health route stays green, and callers see only `pending` |
| a task dead-lettered | `event = task_dead_lettered` | the service | yes, on one | a task the worker could not run is a release's defect, and nothing replays it by itself: the alarm is what starts the runbook's replay |
| lost uploads | metric math over a range, on the dashboard: uploads accepted minus uploads settled. Settled: a task's line of any outcome but `StorageUnavailableError`/`ConcurrentUpdateError`, or `task_dead_lettered` — with `redriven` false | the service | no | an upload accepted that nothing ever settled: its message is gone — the broker's data lost, a queue purged or deleted. A retried upload is not lost (it settles when it runs again), nor a dead-lettered one (its alarm fired, and an operator moves it back). Each accepted upload settles once, so the difference over a range no upload was in flight across at either end is the count. No alarm: a period's difference counts the uploads still in flight at its end, and telling a lost upload from one in flight per upload would need a read across owners, which row-level security forbids. A worker that is down, or a queue that lost everything, is the alarm above. Three rare cases settle what was not accepted, and can hide a loss: a task whose request failed after its message reached the broker — the commit failed after the publish, or the confirmation did not come back within `INDEXING_PUBLISH_TIMEOUT` and the request answered `503` while the broker took the message in after all; a task published twice — its first attempt reached the broker and the confirmation did not come back within `INDEXING_PUBLISH_TIMEOUT`, so the one more attempt sent it again (the second run is `skipped`); and a run redelivered after its line was written but before its acknowledgement |
| search success rate | metric math `success / (success + failure)` over the search route; failure is a refusal's line at `level = ERROR` — a 5xx only | the service | yes | catches a degradation that no single error class shows. A `409` for a document not indexed yet, a `404`, a `422` or a `429` is answered as the contract says, and is the caller's, not a failure of the service |
| indexing breakdown by stage | `stage_ms.{parse,chunk,embed,persist}` of the task's lines | the service | no | shows what the budget runs into before it is exceeded |
| indexing reruns | task lines with `attempt > 1` | the service | no | runs that follow one that was killed; a steady non-zero value means the worker is being killed under a kind of document, or rollouts keep cutting long runs |
| time limit hits | `outcome = IndexingTimedOutError` | the service | no | documents the limits let in and the worker cannot finish — the sign that `MAX_CHUNKS_PER_DOCUMENT` and the time limit disagree |
| authorization refusal rate | `outcome = UnauthorizedError` / `403` | the module | no | a spike means the caller is configured wrongly, or brute force |
| limit refusal rate | `outcome = RateLimitExceededError` | the module | no | confirms that `RATE_LIMIT_*` is adequate |
| size refusal rate | `outcome = UploadTooLargeError` / `PayloadTooLargeError` | the service | no | tells "ran into the application limit" from "ran into the transport one", that is, into different numbers of §7.6 |
| file-type refusal rate | `outcome = UnsupportedMediaTypeError` | the service | no | growth means the caller sends a format that is not in the whitelist |
| parse refusal rate | `outcome = DocumentParseError`, on the task's lines | the service | no | separates "the file is broken" from "the format is unsupported"; growth with the set of formats unchanged means a parser regression |
| transport contract violation rate | `outcome = MalformedRequestError` | the service | no | `X-Request-ID` is set by every normal entry path, so a non-zero value means the caller is going around the gateway |
| process warm-up time | `startup_completed.duration_ms` | the service | no | explains a readiness failure after a rollout; the smoke check waits for exactly this |

What is not on this list and why: **the queue's depth** — the broker knows it and does not export it
to the log group; publishing it means an agent beside the broker, which the topology does not have
(A-14). The time a task waits in the queue is not missing: it is ingest minus the run, read off the
two duration metrics. **A run that was killed** writes nothing, so it cannot be counted directly —
the next run's `attempt` is its trace. **A run the database was away for** writes its line with the
storage failure as `outcome`, and is not given a metric of its own: the outage is loud enough in the
5xx of the requests and in the ingest p95. **Log delivery latency** is a property of the collector,
not of the service.

### Product metrics

They answer the question "is the service being used, and is it useful?". They are read without
knowledge of the code, so the wording here is in the language of the product rather than of the fields.

| Metric | Source | Why |
|---|---|---|
| Documents uploaded over a period | a `COUNT(*)` query | the corpus's growth; the basic measure of the service's adoption |
| Document replacements over a period | `route = PUT /documents/{id}`, `outcome = success` — replacements accepted, whatever became of them | how often content is updated rather than added — different host scenarios |
| Deletions over a period | `route = DELETE /documents/{id}`, `outcome = success` | together with the uploads it gives the corpus's net growth |
| Searches over a period | `route = POST /documents/{id}/search`, `outcome = success` | consumption activity; the denominator for almost everything below |
| Searches per document | searches ÷ documents | whether the upload pays off: a document nobody searches was ingested for nothing |
| Share of productive searches | `hits > 0` ÷ all searches | **the main product quality metric**: the share of queries the service answered with anything at all |
| Share of empty searches | `hits = 0` | the same from the other side, and a proxy for an inflated `SIMILARITY_THRESHOLD` |
| `top_score` distribution | `top_score` | a direct basis for calibrating the threshold by measurement rather than by eye |
| Distribution of the number of chunks per document | `chunk_count` of the task's lines | the size of a typical document in the units the service operates in; it also shows how close `MAX_CHUNKS_PER_DOCUMENT` is getting |
| Share of uploads that could not be indexed | the task's lines whose `outcome` is a refusal of the file ÷ all that ended | how often owners send what the service cannot read — an image-only PDF, a document past the limits; the case for OCR or for raising a limit is made from this number |
| Unique owners over a period | `sub` | how many subjects actually use the service, rather than how many integrations are connected |
| Unique callers over a period | `client_id` | the same from the integrations' side |

The last two rows and "searches per document" are **queries, not standing filters**: a CloudWatch
filter turns a matched line into a number and can neither count unique values nor divide one metric by
another by key. They are computed by a Logs Insights query (`stats count_distinct(sub)`) over the same
log group. That introduces no new component — the group is the same — but they will not yield a
standing metric an alarm can be hung on either; that is the price of the event model (A-14), not an
omission.

---

## Deferred decisions

| Stage | The fork |
|---|---|
| 3 | The value of `SIMILARITY_THRESHOLD`: 0.30 is a starting value, to be calibrated by measurement on real guidebooks at the first implementation |
| 3 | Documents of several hundred pages: `MAX_PARSED_TEXT_LENGTH` 2,000,000 and `MAX_CHUNKS_PER_DOCUMENT` 5,000. Measured on the dev stack (6 cores, 2026-12-28) with 4,973 chunks: indexing took 4.5–10 min, against the 10 min `INDEXING_TIME_LIMIT`; the swap held the document's lock 2.5–4.7 s, past the 2 s a request waits for it, so a replacement or deletion arriving then would answer `500`; search stayed at p95 37 ms, within its budget and with no ANN index (A-7). Left out until the worker's instance is chosen — on a slower one such a document does not fit the time limit — and the swap is made shorter than the lock wait, for instance by sending the vectors in binary |
| 3 | Confirming `ACCEPT_P95_BUDGET` by measurement, with a file at `MAX_UPLOAD_SIZE` |

## Extensions

The section is dynamic: it collects functionality deliberately left out of the iteration but provided
for by the design. The format of an entry: **why and under what conditions** → **the decision** →
**what changes in the contract** → **the trigger for revisiting**. While an entry is here, it is not in
the code — no flags, no stubs.

Extensions common to every microservice of the platform are kept in the framework specification,
section "Platform-wide extensions" (S-2 persistent rate-limit counters, S-3 scaling, S-4 direct calls
from the browser, S-5 local grants, S-6 introducing an ORM). Here there is only what is specific to
this service, including its delta to the shared entries.

E-1, asynchronous indexing, is no longer an extension: it is the design (A-17 – A-21). Its number
is not reused.

### E-4. Files larger than the gateway's payload ceiling

**Why.** `MAX_UPLOAD_SIZE` is held at 8 MiB not by indexing — that left the request — but by the
platform's entry: the API Gateway refuses a body over 10 MB, and that ceiling cannot be raised. A
file of 15 MB or more therefore cannot arrive through the service's own route at all.

**The decision.** The file goes straight to object storage by a signed link, around the gateway, in
three steps: the caller asks for an upload and gets the document's identifier and a link; uploads
the file to that link; tells the service it is done, and the service queues the indexing. The
worker reads the file from the bucket instead of the database. One path for every size is better
than two, so with this extension the stored files move to the bucket altogether (A-19 is revisited)
and `document_sources` keeps a reference instead of the bytes.

**What changes.** The upload contract becomes three calls instead of one, for every caller. The
service gains a bucket, a policy for the instance's role to read and write it, an expiry rule for
uploads that were started and never finished, and a second mechanism of owner isolation beside
row-level security — the object's key — which is the main cost. Deleting a document has to delete
an object as well, and can fail halfway.

**The trigger.** The first document that does not fit `MAX_UPLOAD_SIZE` and cannot be split.

### E-5. Indexing the corpus again

**Why.** A change of the parser, of the chunking parameters or of `EMBEDDING_MODEL` leaves every
stored document indexed the old way. The files are kept so that this needs nothing from the owners
(A-19).

**The decision.** An operator's command, not a route: it lists the documents and queues one indexing
task per document, for the upload whose content is served. Listing across owners is what the
application's role cannot do — row-level security shows it one owner at a time — so the command
connects as the role that applies migrations, reads identifiers, versions and owners only, and
publishes; the indexing itself runs in the worker, under each owner's scope, like any other. The
same command, filtered to documents that have read `pending` for too long, is what puts back tasks
a broker lost.

**What changes.** UC-R6's check accepts a task for an upload that is already `indexed`, when the
task says it is a reindexing; a change of the model's dimensionality is also a schema migration,
which a reindexing does not replace. The contract does not change: a document being indexed again
stays searchable from its current chunks until the new ones are swapped in.

**The trigger.** The first change of the model, the parser or the chunking that has to reach
documents already stored.

### E-2. An ANN index for vector search

**Why.** An exact scan within one document (A-7) stops being cheap once a search goes not by a single
`document_id` but over a set of an owner's documents or over the whole corpus: the number of vectors
compared grows from hundreds to hundreds of thousands.

**The decision.** A `pgvector` HNSW index on the vector column with the cosine distance operator; the
parameters (`m`, `ef_construction`, `ef_search`) are chosen by measuring recall against an exact scan on
a real corpus. IVFFlat is the alternative at a substantially larger volume and where rebuilding the
lists is acceptable.

**What changes in the contract.** Nothing for the caller, except that the result becomes approximate:
recall < 100 %, and that has to be stated explicitly, otherwise a divergence from exact search looks
like a defect.

**The trigger.** Multi-document search appears, or the number of chunks per owner grows to a point
where `SEARCH_P95_BUDGET` stops holding.

### E-3. Scaling the service (a delta to the shared S-3)

**What is specific.** The embedding model is loaded into the memory of **every** process that embeds,
so the number of processes multiplies the instance's RAM consumption — that, not CPU, is the main
constraint here. The roles are already split: search runs in the application and indexing in the
worker, so the two no longer share a process, though on one instance they still share its cores.
What scales independently is the worker: more child processes, or more worker containers, each
with a model of its own. Nothing in the design forbids it — every write of the worker re-checks the
upload's version under the document's lock (§8.6) — but it has not been run that way.

**The trigger.** Uploads wait in the queue for longer than callers accept, or the search p95 stops
fitting into the budget while indexing runs on the same cores.

## Stage 9. Architecture Decision Records

A consolidation of the drafts accumulated over stages 1–8. The identifiers are preserved — the
specification's text refers to them. The format: Context → Decision → alternatives → Consequences.

**A-1. Synchronous ingest** — superseded by A-17.
It held while a document was a few megabytes of short text: one request returned a search-ready document, and the caller built no polling. What it cost is what ended it — the amount of text a document may hold was tied to the time one request may take.

**A-2. Vector search — `pgvector` in the service's own database**
Context: storing embeddings in a `bytea` and computing the cosine with numpy inside the process is justified for a short-lived process with one document per session; here the service is always-on and there are many documents.
Decision: the embeddings are stored in a `pgvector` column of the service's Postgres, and the search is an SQL query with a cosine distance.
Rejected: a numpy cosine inside the process with the chunks of the relevant document loaded in (extra database traffic and memory on every request, degrading as the documents grow in number); an external vector database (Qdrant/Pinecone means a separate deploy unit and one more dependency for a volume that does not exist).
Consequences: a search is performed by one SQL query, the vectors do not travel into the application and do not occupy the process's memory. In exchange, the service is tied to a Postgres image with the `vector` extension and to its version — upgrading the database stops being a matter of indifference.

**A-3. The embeddings are computed by the service itself, not by `llm-client`**
Context: `llm-client` is a facade over external LLM providers; the embedding model in Holahost is local (`fastembed`, ONNX inside the process) and has no external provider.
Decision: the embeddings stay inside `rag-documents`; they do not pass through `llm-client`.
Rejected: embeddings as one more kind of `llm-client` operation (it adds a network hop and the serialization of vectors to ingest's hot path, for a uniformity that does not exist with a local model).
Consequences: ingest and search do not depend on another service's availability and do not pay a network hop per chunk. In exchange, the model occupies memory in every process that embeds — the application and the worker, so twice from the start — which multiplies RAM when scaling (S-3), and changing the model stays this service's local decision.

**A-4. The unit of ownership and of search is `Document`, with no `Collection` entity**
Context: previously a rigid "email ↔ one guidebook" binding was in force; on the platform the owner becomes the token's subject, and a domain-agnostic `Collection` container was discussed.
Decision: there is no `Collection` entity; the owner is the token's `sub`, and search goes by `document_id`.
Rejected: `Collection` as a namespace with an `external_ref` (an extra level at a cardinality of "one document per search"; introducing it is deferred until multi-document search appears); a binding to a `property_id` from a future `pms-api` (it pulls the product domain into a Resource Service).
Consequences: one entity and one level of indirection fewer — a simpler schema, contract and ownership check. In exchange, multi-document search and a link to external identifiers will require introducing a container later, with a data migration by then.

**A-6. Replacing a document is an atomic operation of the service, not a pair of calls by the caller**
Context: replacing the content is a mandatory scenario (the guidebook was updated); if the caller assembles it from `delete` + `create`, there is a window between the calls in which the document does not exist, and a failure of the second call loses the data.
Decision: `rag-documents` provides a replacement operation against an existing `document_id`. The request stores the new upload beside the content being served and touches none of it; the worker indexes the upload outside any transaction and then, in one transaction, checks that it is still the document's last upload and swaps the chunks whole (A-17). On any refusal or failure the previous content stays served and the `document_id` does not change.
Rejected: `delete` + `create` on the caller's side (not atomic, loses data on a failure, changes the `document_id` and breaks consumers' references); create-then-delete in the reverse order (there is no window of emptiness, but on a failure an orphaned document remains and the caller is obliged to clean it up); versioning the document with several live versions (an extra entity and rules for choosing a version during search — not needed for this iteration).
Consequences: consumers' identifiers do not go stale, a repeated replacement after a timeout converges to the same state, and a search never sees the document in an intermediate form. In exchange, rolling back to the previous version is impossible — no history of the content is kept — and between the request and the swap the document's `status` and its served content describe two different uploads, which a caller has to know (§7.2).

**A-5. The `holahost-auth` middleware is a shared library of the monorepo, developed within the scope of this specification**
Context: the framework specification obliges every service to validate JWTs offline by one and the same procedure; there are already two such services in this iteration, and there will be more.
Decision: `holahost-auth` is a shared library in `holahost/libs/holahost-auth/`, wired into services as a path dependency; its development is part of the scope of **this** specification in the minimum necessary form (validation of the signature and the standard claims, a JWKS cache with a single re-fetch on an unknown `kid`, a fixed `alg` from the config, passing `sub`/`client_id`/`roles`/`act` into the request context, the 401/403 discipline with no detail about the reason in the body); `llm-client` consumes it and does not keep a copy of its own.
Rejected: a copy of the middleware in every service (the implementations of a critical check diverge, and a vulnerability has to be fixed in N places); a separate repository and a published package (versioning and a release cycle for the sake of two consumers in one monorepo).
Consequences: a critical check exists in a single copy and is fixed and tested once. In exchange, a change to the library affects all the services at once — a breaking change requires a coordinated rollout rather than one "one at a time".

**A-7. No ANN index is created: exact search within a document**
Context: `pgvector` is chosen (A-2), but it has two modes — an exact scan and an approximate ANN index (HNSW/IVFFlat); in this iteration a search is always limited to a single `document_id`, that is, to a selection of ≤ `MAX_CHUNKS_PER_DOCUMENT`.
Decision: no ANN index is created; a btree on `chunks(document_id)` narrows the selection, and the exact cosine distance is computed within it.
Rejected: HNSW right away (recall < 100 % and three parameters to tune for the sake of a selection of at most a few thousand rows, which a scan reads within the search budget); IVFFlat (the same, plus the need to rebuild the lists as the data grows). Introducing ANN is described as extension E-2 and is switched on together with multi-document search.
Consequences: recall is exactly 100 %, the query plan is predictable, and there is nothing to tune. In exchange, the cost of a search is linear in the number of chunks in the selection — as soon as the selection stops being limited to one document, E-2 will be needed.

**A-8. The rate-limit counters are in the process's memory, without persistence**
Context: the framework specification prescribes in-memory counters without shared storage; the question is what happens on a restart — the window is zeroed, and a client that had exhausted the limit immediately gets its full quota back.
Decision: the counters live in memory and do not survive a restart; this is accepted because the limit protects the service from overload rather than guaranteeing the client a quota, and restarts are rare and operator-initiated.
Rejected: Redis or a table in the database right away (a new component, or a write to the database on the hot path, for a property that was promised to nobody). Persistence becomes mandatory if the limit turns into a contractual quota, if the window becomes long relative to the frequency of rollouts, or if a second replica appears — the shared extension S-2. Counters that are about money and have a daily window are always persisted — there are none such here.
Consequences: neither a new component nor a write to the database on the hot path. In exchange, a restart zeroes the current window, and a second replica makes the limit non-authoritative — both cases lead to S-2.

**A-9. Synchronous handlers in a threadpool, without an async stack**
Context: the hot path is a CPU-bound embedding (`fastembed`/`onnxruntime`, a synchronous API with no asynchronous counterpart) plus short database queries; the service makes no long external calls.
Decision: the endpoints are synchronous `def`s, which FastAPI executes in a threadpool; SQLAlchemy Core and `psycopg` are synchronous.
Rejected: async handlers with async SQLAlchemy and an async `psycopg` pool — the embedding would have to be moved into `to_thread` anyway (otherwise the one event loop per process blocks for seconds and every parallel request stalls), which is to say the threadpool does not disappear but a manual bridge and a silent degradation in the "forgot the `to_thread`" case are added to it; and there is no throughput gain with a profile of "a few connections, milliseconds of I/O waiting". A revisit is due when outgoing calls appear on the hot path (a remote embeddings provider, calls to other services). Publishing a task is the one outgoing call a request makes, and it is not that trigger: one call per upload, on the route with the lowest rate limit, bounded by `INDEXING_PUBLISH_TIMEOUT` — it occupies a pool thread for milliseconds, as a database write does. The embedding that used to hold a pool thread for seconds on an upload is now the worker's.
Consequences: a simple synchronous infrastructure layer, and the "a blocking call inside a coroutine" class of error does not exist. In exchange, concurrency is bounded by the thread pool's size, and when it is exhausted requests queue up rather than being refused explicitly.

**A-10. The source file is not stored** — superseded by A-19.
It held while the request did all the work: after parsing, the file was needed by nothing. A worker that indexes after the request has answered needs the file to outlive it.

**A-12. SQLAlchemy Core without an ORM**
Context: the service needs to write documents and chunks, to search vectors and to run migrations; the domain is two entities with no object graphs and no invariants over collections.
Decision: SQLAlchemy Core 2.0 — explicit expressions and one `MetaData` shared with Alembic; no ORM layer is introduced, and the repositories assemble entities from rows.
Rejected: a declarative ORM — the domain classes would inherit `Base`, which is to say `domain/` would gain an import of a persistence library, forbidden by the `import-linter` contract; separate ORM models mapped into entities — the same manual assembly plus an extra layer. Imperative mapping removes the dependency problem, but on a domain of this size there is nothing to apply the identity map, change tracking and cascades to, while the session's lifetime and lazy attributes remain. Raw SQL as strings is rejected separately: there is no single `MetaData` for Alembic and no typed support for expressions. A revisit is the framework specification's shared extension S-6.
Consequences: the queries are explicit, one `MetaData` is shared with Alembic, and `domain/` is free of persistence. In exchange, the repositories assemble entities by hand — as the number of relations grows that will become a noticeable share of the infrastructure code.

**A-11. Postgres is a container in the service's compose, not a shared platform instance**
Context: the framework specification requires a service's dependencies (the database, a cache) to be containers inside its compose project; the alternative is one shared Postgres for the platform with a database per service.
Decision: its own `pgvector/pgvector:pg16` container with a named volume in `rag-documents`'s compose.
Rejected: a shared platform instance (it breaks the deploy unit's independence: restarting the shared database affects every service, and the `pgvector` extension and the Postgres version become a shared decision); a managed RDS on dev (cost and set-up time for the sake of local development).
Consequences: the service stays a self-sufficient deploy unit — its rollout and its database restart affect nobody. In exchange, the instance carries as many Postgres containers as there are services, and they share its resources without any common planning.

**A-13. Someone else's resource is a `404`, not a `403`**
Context: for an operation on another subject's document two answers are possible — a `403` ("it exists, but it is not yours") and a `404` ("there is no such thing").
Decision: any operation on someone else's document answers `404`; `403` is used only where the rights are insufficient for one's own resource.
Rejected: `403` as the more honest code — it confirms that the identifier exists and turns enumerating `document_id`s into a means of reconnaissance over someone else's content.
Consequences: the existence of other people's documents is not disclosed, and the caller does not have to distinguish two codes for one action. In exchange, diagnostics are poorer: "mistyped the id" and "someone else's document" are indistinguishable, and it has to be worked out from the logs.

**A-14. Metrics are structured log events, without a separate metrics system**
Context: the template requires the technical metrics to be fixed, but the framework specification's topology has neither Prometheus nor a metrics agent — only log collection.
Decision: every operation writes one completion event with a fixed set of fields; the metrics are derived by aggregating those events on the log-collection side (Stage 11).
Rejected: a `/metrics` endpoint in the Prometheus format (it needs a scraper and its storage — components the platform does not have); sending custom metrics to a cloud service from the code (a network call on the hot path and a vendor dependency inside the application).
Consequences: observability appears without a single new component, and the set of fields is checked by the same allowlist that protects against content leaking. In exchange, there are no histograms out of the box and no instant alerts — the percentiles are computed by a query over the logs, with the delivery delay.

**A-15. The embedding model is a multilingual MiniLM-L12, 384 dimensions**
Context: guidebooks are not written only in English, and the model runs on CPU inside the service's own processes.
Decision: `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` through `fastembed` (the full name is mandatory — `fastembed`'s registry rejects the short one), a 384-dimension vector, a 120-token window against an input limit of 128.
Rejected: English-only models of higher quality (they lose the language the guidebook was written in — on a multilingual corpus that costs more than the difference in quality); large multilingual models (on CPU they multiply the time an indexing run takes, and triple the memory of each process that loads one); an external provider's embeddings (a network call per chunk and a charge for ingest, see A-3).
Consequences: the document's language does not constrain the product, and the 384 dimensions keep the chunks table and the memory compact. In exchange, retrieval quality is lower than that of modern large models, and a chunk's window is hard-limited to 128 tokens — long units of meaning have to be cut.

**A-16. Two web stacks behind the ports: FastAPI over SQLAlchemy, and Django REST Framework over Django ORM**
Context: the ports isolate the use cases from the framework and from the storage library, so both are replaceable in principle; whether they are replaceable in fact is only known once a second implementation exists and is held to the same contract. The platform fixes the rule for a service that ships both (framework specification, "Two web stacks behind one contract").
Decision: the service is implemented on both stacks, as equals — in substance and in name. The domain, the use cases, the configuration and what each route does are written once (`interface/http/` for the interface's share, importing neither framework); the storage adapters, the HTTP binding, the entry point and the migrations exist once per stack, each named for its stack and with a peer of the same name on the other: `interface/fastapi` and `interface/django`, `db/sqlalchemy` and `db/django`, `bootstrap_fastapi` and `bootstrap_django`, `worker_fastapi` and `worker_django` (A-21), the Poetry groups `fastapi` and `django`. `import-linter` contracts hold the shared part free of both and each stack free of the other. An image is built for one stack (`WEB_STACK`) and carries nothing of the other, and the stack an environment runs is the value of that build argument in the Dockerfile — this service's decision, not a default of the platform's. It is chosen once: a database is migrated by that stack's tool for its whole life, and moving an existing environment to the other stack is a manual procedure (the runbook). Django ORM is used as a row mapper and a query builder: its models are rows, the entities stay the domain's own, and the repository converts between them — the reasoning of A-12 is unchanged. Owner isolation stays row-level security on both stacks, bound per transaction through the same setting, and the Django stack refuses to start as a role that bypasses it exactly as the FastAPI one does.
Rejected: Django as a second set of adapters selected at run time by an environment variable (one image would carry both stacks' dependencies, and a typo in an `.env` would start the other stack against the same database); letting the Django stack own a schema of its own (two schemas are two services — a switch would be a data migration); generating the Django migration from the models and accepting whatever names Django chooses (the two stacks would then describe different catalogs, and each would be unable to serve a database the other built); a Django settings module read from the environment (a second source of configuration and a second place for the database password to come from); an unattended switch — each migration declared as a pair and each tool reading the other's record (machinery paid for with every schema change, for a move that happens rarely if ever).
Consequences: the claim that the framework and the ORM are details is tested rather than asserted — by the catalog comparison, the parity suite and the check that each image carries its own stack alone. In exchange every schema change is written twice, every route binding and storage adapter exists twice, moving an existing environment to the other stack takes manual steps, and the published schema is generated from one stack and held on the other only by tests: a contract change that the parity suite does not exercise can diverge unnoticed.

**A-17. Indexing runs in a worker; the upload contract is two-phase** (supersedes A-1)
Context: with indexing inside the request, the amount of text a document may hold is bounded by the platform entry's 30 s ceiling, whatever the limits say: a document of several hundred pages times out while the work goes on. Two more needs point the same way — uploading many documents at once, and indexing stored documents again when the model or the chunking changes.
Decision: a request stores the upload and queues its indexing; a worker — a second process of the same code — indexes it. An upload answers `202` with `status: "pending"`, and the caller reads the document until it is `indexed` or `failed`. Always, for every size: there is no synchronous path for small files. What the pipeline refuses arrives in the document's `failure`, with the identity and the `details` an error response would have carried.
Rejected: a synchronous path below a size threshold (every caller then handles both contracts, and the threshold becomes a number each of them has to know); a background task inside the API process (lost on a restart, competing with search for the same threads, with no retry); a fourth status, `indexing`, between `pending` and `indexed` (no caller reacts to it differently from `pending` — both mean "read again later" — and what an operator would want from it, whether a run has started and which one, the task's log line already says).
Consequences: the limits on text and chunks are bounded by indexing time, not by a request's; a crash of the parser on one file takes down one run, not the API; search no longer shares a process with the embedding of uploads. In exchange, every caller polls; a replacement followed at once by a search answers from the previous content; a failed first upload leaves a document behind instead of nothing; and the service has two more containers to run.

**A-18. The queue is the task store: a task is published inside the upload's transaction, before the commit**
Context: an upload is two writes to two systems — the document and its file to the database, the task to the broker. Whatever the order, a crash between them leaves one without the other, and "a document that reads `pending` with no task anywhere" is the state nothing would ever notice.
Decision: RabbitMQ holds the tasks — a durable quorum queue on a volume — and the request publishes the task as the last statement of its transaction, waiting for the broker's confirmation, and only then commits. A publish that fails rolls the upload back and the request answers `503`. A commit that fails after the publish leaves a task for an upload that does not exist, which the worker drops. The dangerous state cannot be produced; the harmless one can. The task carries identifiers only — the document, the upload's version, the owner — and the worker acknowledges it after the run, so a killed run is delivered again.
Rejected: an outbox table and a process that relays it to the broker (it closes the same gap, but with a table that must be readable across owners — the one exemption from row-level security — plus a relay and its schedule, and it makes the broker a signal while the table does the queue's work); publishing after the commit (the gap this decision exists to close); a task table in Postgres polled with `SKIP LOCKED` and no broker (one container fewer, and enough for one worker — but everything the queue and Celery already do would be written and kept here by hand: delivery, redelivery of a run that died, the delay before a retry, the time limits, a child process to contain a run); the file inside the message (megabytes per message against a broker built for small ones, a copy made on every redelivery, and the content out from under row-level security in a place deletion does not reach).
Consequences: no task table, no relay, no scheduler, and every table stays under row-level security. In exchange, accepting an upload depends on the broker — an outage is a `503`, where an outbox would have accepted and delivered later; a network call sits inside a transaction that holds the document's lock, bounded by a timeout; a task can outrun the commit of its own upload, so the document's lock has to cover a document that is still being created, for the worker to wait on (§8.0); and a task the broker confirmed and then lost — a volume gone, a queue purged — leaves its upload `pending` with nothing to revive it but a new upload (E-5 names the command that would).

**A-19. The uploaded file is stored in Postgres, for as long as its content is served** (supersedes A-10)
Context: the worker needs the file after the request has answered, so it has to be kept somewhere at least until then. Indexing stored documents again (E-5) needs it for as long as the document lives — and that cannot be decided later, because a file that was not kept is not there to keep.
Decision: a table of its own, `document_sources`, keyed by document and upload version, under the same row-level security as the chunks. The file is written by the transaction that accepts the upload. It is kept while the content cut from it is served, and deleted when a newer upload replaces that content, when the upload fails, and — by cascade — with the document. A document holds at most two: the served one and the one being indexed.
Rejected: object storage now (a bucket, a policy for the instance's role, an expiry rule for abandoned uploads, a store to emulate on dev, and a second isolation mechanism beside row-level security — all for files the database holds comfortably at 8 MiB; it arrives with files the gateway cannot carry, E-4); deleting the file once it is indexed (cheaper on disk, and it closes off reindexing for every document uploaded until the day that is reversed); a column of `documents` (a read of a document would carry megabytes, and a replacement has two files at once); keeping the extracted text instead of the file (smaller, but it survives a change of the chunking only, not of the parser).
Consequences: one transaction covers the document, its file and its task, so there are no orphaned files to collect; isolation stays one mechanism; no new infrastructure. In exchange, the database grows by the size of the corpus itself, and its backups with it; an 8 MiB value is read and written whole, in memory, by the request and by the worker; and the service now holds its owners' documents entire, not only fragments of them — the same content, but a larger loss if the database is ever exposed.

**A-20. One attempt counter, in the database; Celery retries a database that is away, and RabbitMQ keeps a task the worker cannot run**
Context: an indexing run can end in five ways besides success — the file is refused, the database is unreachable, the run is too long, the process is killed under it, or the task cannot be run at all — and each needs a different reaction. Celery counts the retries it issues itself; a run whose process was killed issued none, so a file that crashes the worker would be delivered and crash it without end.
Decision: RabbitMQ and Celery carry what their own mechanisms do better than code written here — holding a task durably, delivering it, delivering it again when a run did not finish, retrying a task after a pause, keeping a task that could not be run, containing a run in a child process and killing one that hangs. What only the service can decide is the run's own. A refusal of the file is recorded at once, and the run is not repeated. An unreachable database — `StorageUnavailableError`, `ConcurrentUpdateError`, as the platform classifies the driver's errors — is retried by Celery (`autoretry_for`): the task whole, after a pause from 1 s doubling to 60 s with jitter, with no count limit, the pause spent in RabbitMQ's native delayed delivery behind a topic exchange; the worker takes other tasks meanwhile. A task the worker cannot run — an unknown name, arguments it does not take, an unreadable body, an exception outside the task's guard — is rejected without requeueing and dead-lettered into `indexing.dead` (at-least-once), told in a line of the worker's own and an alarm, and moved back by an operator once the cause is fixed. The run checks its own time limit between steps and raises a time-out itself; the pool's hard limit is only the backstop for a call that never returns. The database keeps one integer per upload, `attempts`, written before the work starts, and it is the only budget: past `MAX_INDEXING_ATTEMPTS` the upload ends `failed`. The broker's own limit on redeliveries — twenty by default, after which it drops the task — is switched off for this queue, so that the only thing that ever gives up on an upload is the thing that can record why.
Rejected: waiting the database out inside the run, retrying the same transaction with the vectors kept (it held the worker's one process for as long as the outage lasted, and was a retry loop written and tested here for what Celery and RabbitMQ already do; what it saved — recomputing one run's vectors — is cheap beside a worker blocked for the length of an outage); Celery's retry without a dead-letter queue (a retry publishes the task anew before the old one is acknowledged, and a publish that fails then would leave the old one rejected with nowhere to go — with the dead-letter queue it is kept); Celery's retry limit as the budget (it does not see killed processes); Celery's soft time limit as the time-out (an exception raised from outside, which the embedder's adapter would catch and report as its own failure — the run would be recorded as a defect, not as too long); dead-lettering an upload whose attempts ran out (a caller reads the document, not a queue — that failure belongs in `failure`; the dead-letter queue holds only what the worker could not run, which no upload's `failure` can say); the broker's delivery limit as the guard against a crash loop (it drops the task without anyone recording why, and it counts redeliveries the service does not — a worker that cannot start would have its tasks dropped one by one).
Consequences: every upload ends `indexed` or `failed` for a reason its owner can read, or waits in the dead-letter queue with an alarm raised; a database outage delays indexing without failing it, and without holding the worker. In exchange, a retried run starts over and computes its vectors again; a run the database left between its two transactions counts another attempt when it runs again; the budget counts starts, not causes — three kills in a row, by rollouts or by an outage that outlasts the hard limit, fail an upload that had nothing wrong with it; a run stuck in one call is noticed only by the hard limit, three times over, before its upload fails; with the broker's limit off, a worker that cannot start redelivers its tasks without end until someone fixes it — noticed by the alarm on uploads that never finish, not by the broker; a dead-lettered task waits for a person; and a run that is killed leaves no log line, only the next run's `attempt`.

**A-21. The worker is the application's image with another command, as one process; the broker is private and holds no secret**
Context: the worker runs the same use cases over the same schema as the application, and has to be at the same version of both. The embedding model takes the same memory again in every process that loads it.
Decision: one image, two commands. The worker is a second container of the application's image in the same compose project, deployed by the same rollout, with an entry point per web stack behind one Celery target — as the application has behind one ASGI target (A-16). It runs Celery's prefork pool with a single child process and takes one task at a time. The parent holds only configuration; the child builds what a run needs when it starts — the database handle, the check that its role cannot bypass row-level security, the model — and a child that cannot build them exits instead of serving. No task is run by a process that has not finished that build, so under a misconfigured worker uploads wait `pending` instead of each burning its attempts. The time Celery gives a child to start, a few seconds by default, is raised above a cold load of the model. The broker sits on the project's own network with fixed, non-secret credentials (§3.8).
Rejected: an image of its own for the worker (a second build and a second tag, which can then disagree with the first about the schema — to save the few megabytes of a web framework the worker does not use); running tasks in the API process (A-17); several child processes from the start (each loads the model again, for a throughput nothing has asked for yet — E-3); a pool that runs tasks in the worker's main process (the hard time limit is the pool's to enforce, and such a pool cannot kill a run without killing the worker); a broker password in Secrets Manager (a resource per environment and a rotation procedure, to guard identifiers that are reachable only from where the database password already is).
Consequences: the two containers are always the same build, and there is one repository and one set of dependencies. In exchange, the queue outlives a rollout — a task queued by one release is run by the next — so the task's name and its values change compatibly, as a schema does; the instance holds the model twice; uploads are indexed one at a time, so a large document delays those queued behind it; a rollout cuts a run in progress; and nothing but the alarm on uploads that never finish tells that the worker is down — the health route and the smoke check are the application's.
