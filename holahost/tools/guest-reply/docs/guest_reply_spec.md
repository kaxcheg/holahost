# guest-reply — technical specification of the console orchestrator

> A CLI tool of the Holahost platform (see `holahost/docs/holahost_frame.md`). Not a microservice and
> not a deploy unit: it lives in `holahost/tools/guest-reply/` and is installed on an operator's
> machine. It calls `rag-documents` and `llm-client` in sequence and implements the iteration's only
> product scenario — answering a guest from a local guidebook.
>
> **Path convention:** `guest_reply/…`, `docs/…` are relative to the tool's root
> (`holahost/tools/guest-reply/`); "the repository root" means the root of the monorepo.
>
> **Dynamic sections:** this document keeps the iteration's **cross-service** "Deferred decisions"
> and "Draft ADRs" — decisions that touch both services and the CLI. Decisions scoped to a single
> service live in that service's own specification.

---

## Stage 1. Problem Statement + Opportunity Brief + User journey map

### 1.1 Problem Statement

The reason to build this: `rag-documents` and `llm-client` on their own do not produce an answer for
a guest — a caller is needed to tie retrieval over the guidebook to generation. There is no
full-blown Orchestration Service and no frontend in this iteration.

### 1.2 Opportunity Brief

We are building a console tool that does exactly what an Orchestration Service will do later: it
uploads a local guidebook file into `rag-documents`, and for every guest message it fetches the
relevant chunks and passes them together with a prompt to `llm-client`, then prints the answer. The
"answer the guest" prompt — the iteration's only piece of product logic — lives here: the services
know nothing about prompts.

What justifies it in this iteration: the CLI gives an executable check of both services' contracts
and of the platform's topology without requiring a frontend or another deploy unit, and it stays
useful after the orchestrator arrives — as a tool for diagnostics and for populating documents.

**Scope — dev only.** The tool works against the local dev stack and nowhere else: it is not
installed on staging or prod and holds no credentials for them. The services themselves are deployed
to every environment of the platform.

**The iteration's success criterion:** `guest-reply ask --file <guidebook> "<guest message>"` works
end to end against the local dev stack, and each service comes up and is updated independently of the
other. There are no product metrics in this iteration; the technical metrics are **Stage 8**.

### 1.3 User journey map

The only human in this iteration is the **operator**: someone with a guidebook file and the text of a
guest message on disk. They have no account: the CLI calls the services under its own s2s token (see
ADR C-3).

#### 1.3.1 State machine

```mermaid
stateDiagram-v2
    [*] --> shell
    shell --> ingested: ingest <file> [--name N]
    ingested --> answered: ask <document_id> "<guest message>"
    answered --> answered: ask again (same document)
    ingested --> ingested: replace <document_id> <file> (same document_id)
    answered --> ingested: replace <document_id> <file>
    ingested --> removed: rm <document_id>
    answered --> removed: rm <document_id>
    shell --> answered: ask --file <file> "<message>" (one-shot: ingest -> ask -> rm)
    removed --> [*]
    shell --> [*]: error (non-zero exit code)
```

#### 1.3.2 Commands

| Command | What it does | Output |
|---|---|---|
| `guest-reply ingest <file> [--name N]` | creates a document in `rag-documents` and waits until the service has indexed it | `document_id` |
| `guest-reply replace <document_id> <file> [--name N]` | one call of the replace operation in the documents service, then the same wait; the replacement is atomic on its side | the same `document_id` |
| `guest-reply ask <document_id> "<msg>"` | search in `rag-documents` → generation in `llm-client` | the answer's text |
| `guest-reply ask --file <file> "<msg>"` | one-shot: `ingest` → `ask` → `rm` | the answer's text |
| `guest-reply rm <document_id>` | deletes the document; a missing one is an error, not a success | — |

There is one common flag: `--json`, for machine-readable output instead of text. There is no
environment selection — the two service addresses are always the local dev stack's. The exact
signatures, exit codes and `--json` format are Stage 7.

`rm` is **exactly one** service call. `ingest` and `replace` are one upload call followed by reads of
the document's status: the documents service accepts an upload at once and indexes it afterwards, so
the command reads the status until it is final (§3.4). `ask` is two calls (search and generation),
and the one-shot is `ingest`, `ask` and `rm` in a row.

#### 1.3.3 The end-to-end `ask` path, at component level

| Step | Where | What happens |
|---|---|---|
| 1 | `auth` (in this iteration, the dev minter — ADR C-4) | an s2s token by `client_credentials`, cached in process memory until roughly its `exp`. While there is no `auth`: the token is issued by the dev minter (`holahost/tools/dev-minter`) and the CLI takes it ready-made from `HOLAHOST_TOKEN`; the arrival of `auth` changes only the source of the token, not the other steps |
| 2 | `rag-documents` | search by `document_id` → the top-K chunks |
| 3 | locally | assembling the prompt: `system` (the host's role and the rules for answering) + `user` (the chunks as context plus the guest's message) |
| 4 | `llm-client` | `generate` → text plus usage plus the actual provider and model |
| 5 | stdout | printing the answer (or `--json` with the answer and its metadata) |

#### 1.3.4 Error branches

| Event | What the CLI does |
|---|---|
| A service answered `401` (the token expired, or was not minted for this stack) | an authorization error telling the operator to mint a new token; no repeat — re-reading a ready-made token sends the same one. Once `auth` exists: request the token once more and repeat the call; a second `401` → the error |
| `404 NotFoundError` from `rag-documents` (the document does not exist or belongs to someone else) | the message "document not found", non-zero exit |
| The search returned an empty list of chunks | generation is not called; the message "there is no relevant context in the document" |
| `429 RateLimitExceededError` with `Retry-After` of at most a minute | wait the stated time and repeat the call, a bounded number of times, then an error |
| `429` with a longer `Retry-After`, or `429 BudgetExhaustedError` | an error at once, stating how long to wait (`details`) — a budget resets once a day, an hourly window is the operator's to wait |
| `502 UpstreamLlmError` | a message that the provider is unavailable, non-zero exit; retrying is at the operator's discretion |
| `503` (the service cannot validate tokens — on dev, the minter is down — or cannot queue an upload) | a "service unreachable" error, non-zero exit |
| The upload was accepted and the service then could not index it (the document's `failure`: no text, too large, unparsable, timed out) | the failure is printed like a service error — its `code` and `details`. After `ingest` the document is deleted, so a failed upload leaves nothing behind; after `replace` it is left alone — its previous content is still served |
| The upload is still not indexed after the longest wait | an error naming the `document_id`, which is left as it is: the indexing may yet finish, and `ask` will say so if it has not. In the one-shot the document is temporary and is deleted like after any other failure |
| `409 DocumentNotReadyError` on `ask` (nothing of the document was indexed yet) | the message "the document is not indexed yet" or, when its upload failed, "the document could not be indexed"; generation is not called |
| An error at the `ingest` step of the one-shot | the `ask` step is not performed; the temporary document, if the service had accepted one, is deleted |
| An error at the `ask` step of the one-shot | the document is deleted anyway — `rm` always runs |

#### 1.3.5 Invariant: the CLI has no logic of its own

The CLI is a sequential caller. Anything that is not a sequence of calls, the handling of their
errors, or console input and output has to live in the services. The checkable list:

| Responsibility | Where it lives |
|---|---|
| Parsing the file, chunking, embedding, vector search, the similarity threshold, top-K | `rag-documents` |
| Atomicity of replacing a document, cascading deletion of chunks | `rag-documents` |
| Indexing an upload after accepting it — its retries, its time limit, whether it succeeded; the tool only reads the outcome | `rag-documents` |
| Checking ownership of a document and the right to the operation | `rag-documents` |
| Choosing the specific model and provider, upstream retries and backoff, failover, the budget and its policy, usage accounting | `llm-client` |
| JWT validation | the shared `holahost-auth` library, inside the services |
| Limits on file size and message length, the rate limit | the services |
| The text of the `system` prompt and the template for substituting chunks | an **asset** shipped with the CLI — a static file, not code (ADR C-5) |

On dev there is no platform nginx: the services are reachable directly on their published ports.
Everything the perimeter does on staging and prod that the caller still needs falls to the CLI as the
thin dev orchestrator: setting `X-Request-ID` on every outgoing call. The services are not obliged to
compensate for the missing perimeter internally, and they will not.

What stays with the CLI: obtaining and caching the s2s token, the order of the calls, the reaction to
error codes (waiting out a short `Retry-After`; once `auth` exists, one token re-request on `401`),
deleting the document in
the one-shot, reading the file from disk and printing the result. Any item one is later tempted to
add beyond this list is a sign that the decision is being taken in the wrong component.

---

## Stage 2. User Stories + Acceptance Criteria

There is one role — the **Operator**: someone with a guidebook file and the text of a guest message
on disk. They have no account; the CLI calls the services under its own s2s token (ADR C-3).

The acceptance criteria are checked by running a command and observing stdout, stderr and the exit
code. Everything to do with the services' behaviour is checked in their own specifications; here
there is only the sequence of calls and the reaction to the answers (the invariant in §1.3.5).

### 2.0 Parameter table

| Parameter | Purpose |
|---|---|
| `HOLAHOST_RAG_DOCUMENTS_URL`, `HOLAHOST_LLM_CLIENT_URL` | each service's origin on the local dev stack — two, because dev has no gateway and each service has its own published port |
| `HOLAHOST_TOKEN` | a ready-made token from the dev minter, while `auth` is not built (ADR C-4) |
| `HOLAHOST_CLIENT_ID`, `HOLAHOST_CLIENT_SECRET` | the s2s client's credentials, once `auth` exists |
| `HOLAHOST_MODEL_ALIAS` | the model alias the CLI passes to `llm-client`; `default` if unset |
| `RETRY_ON_429_MAX` | how many times to wait out `Retry-After` before giving up — a constant of the code (§3.4) |
| exit codes | one per class of error (the list is Stage 7) |

### US-C01: Uploading a guidebook

> As an Operator, I want to upload a local guidebook file with one command, so that I get a document id to work with.

**AC:**
- `guest-reply ingest <file>` performs **one** document-creation call, then reads the document until
  the service has indexed it, and prints the `document_id`. A `document_id` that was printed is one
  `ask` can be run against at once.
- The file is read from disk as is; the CLI does not parse, split or transform its content.
- `--name` sets the display name; without the flag the file's name is used.
- A path that does not exist or cannot be read → an error message and a non-zero exit code, with no
  service call made.
- A service error — one the upload call answers with (format, size) or one the indexing ends in
  (empty document, text or chunk limit, an unparsable file) — is printed with its `code` and its
  `details` (the limit and the actual value); no `document_id` is printed, and no document is left
  in the service: one whose upload the service could not index is deleted by the command. If that
  deletion fails, the indexing failure is still what is reported, with the deletion's error and the
  `document_id` beside it, as in the one-shot (§7.3).
- The status is read with a growing pause, never more often than the documents service allows, and
  for no longer than `INDEXING_WAIT_MAX`; past it the command fails, naming the `document_id`.
- With `--json`, stdout carries only the JSON object, and diagnostics go to stderr.

### US-C02: Replacing a guidebook

> As an Operator, I want to replace a document's content, so that consumers keep the same id after an update.

**AC:**
- `guest-reply replace <document_id> <file>` performs **one** replace call, waits for the new
  content to be indexed as `ingest` does, and the same `document_id` is printed.
- The CLI does not do `delete` + `create`: there is no two-call sequence in the command.
- A failed replacement — refused by the call, or by the indexing after it — leaves the previous
  version in place and searchable (a property of the service); the CLI prints the error, deletes
  nothing, and does not try to force the change through.
- Replacing a document that belongs to someone else or does not exist → the message "document not
  found" and a non-zero exit code.

### US-C03: Answering a guest message

> As an Operator, I want an answer to a guest message grounded in my guidebook, so that I can judge the quality of the platform's RAG path.

**AC:**
- `guest-reply ask <document_id> "<msg>"` performs exactly two calls: the search in `rag-documents`,
  then the generation in `llm-client`.
- The prompt is assembled by substituting the chunks found and the guest's message into static assets
  (the `system` prompt and the context template); there is no branching on chunk content in the code.
- `HOLAHOST_MODEL_ALIAS` is passed to `llm-client`, not a vendor model name.
- Only the answer's text is printed to stdout; with `--json`, an object with the text, `usage`, the
  actual provider and model, and the number of chunks used.
- Running it again with the same `document_id` does not require re-uploading the file.
- Grounding: for a document with a unique sentinel fact, the answer to a question about that fact
  contains the sentinel.

### US-C04: One-shot

> As an Operator, I want a single command that ingests, asks and cleans up, so that I can check the whole platform path without leaving artefacts.

**AC:**
- `guest-reply ask --file <file> "<msg>"` performs `ingest` → search → generation → `rm`.
- `rm` runs even when the generation step fails: no temporary document is left in the service.
- An error at the `ingest` step stops execution: search and generation are not called. Once the
  service has accepted the upload there is a temporary document, and it is deleted whatever happens
  next — a failed indexing and a wait that ran out included.
- The temporary document's `document_id` is not printed in normal mode, and is present with `--json`.
- `--file` and the positional `document_id` are mutually exclusive; giving both → a usage error.

### US-C05: Deleting a document

> As an Operator, I want to delete a document I no longer need, so that its content stops being retrievable.

**AC:**
- `guest-reply rm <document_id>` performs one delete call; on success, a zero exit code and no output
  beyond `--json`.
- Deleting a document that does not exist prints "document not found" and exits with the "not found"
  code, rather than as a success.

### US-C06: No relevant context

> As an Operator, I want to be told when the guidebook has nothing relevant, so that I do not mistake a generic answer for a grounded one.

**AC:**
- An empty chunk list from `rag-documents` → generation is **not called**, and the message "there is
  no relevant context in the document" is printed.
- The exit code differs both from the code for a successful answer and from the service-error codes.
- With `--json`, the object has `answer: null` and `chunks_used: 0` (§7.3) — the same keys as an
  answer, so a script checks one field.

### US-C07: Reacting to service errors

> As an Operator, I want predictable behaviour on transient failures, so that I can tell a platform problem from my own mistake.

**AC:**
- `401` from any service → an authorization error message telling the operator to mint a new token,
  and its own exit code; no repeat while the token is ready-made. Once `auth` exists: one token
  re-request and a repeat of the call; a second `401` → that error.
- `429 RateLimitExceededError` with `Retry-After` of at most a minute → waiting the stated time, at
  most `RETRY_ON_429_MAX` times, then giving up with a statement of how long to wait. A longer
  `Retry-After` or `429 BudgetExhaustedError` → giving up at once, with how long to wait.
- `502 UpstreamLlmError` → a message that the provider is unavailable; the CLI makes no automatic
  retries (retrying is `llm-client`'s job, US-L03).
- A service being unreachable over the network is distinguishable in the output from an error that
  came back with a code.
- Each class of error has its own exit code; the codes are listed in the contract (Stage 7).
- A service's error body is printed from its `code`, `message` and `details`; raw JSON is not dumped
  in normal mode. The CLI branches on `code`, the services' own (the error's class name).

### US-C08: Machine-readable output

> As an Operator, I want machine-readable output, so that the tool is usable from scripts.

**AC:**
- `--json` turns stdout into a single JSON object; in that mode nothing else is printed to stdout.
  A malformed command line is the exception: it is refused before the command runs, on stderr only.
- Without `--json` the output is human-readable, and diagnostics go to stderr.
- The services' origins come from `HOLAHOST_RAG_DOCUMENTS_URL` and `HOLAHOST_LLM_CLIENT_URL` and
  point at the local dev stack; there is no environment-selection flag.
- A missing or malformed origin → a configuration error before any network call.

### US-C09: Obtaining a token

> As an Operator, I want the tool to obtain its own token, so that I do not paste credentials into every command.

**AC:**
- While `auth` is not built, the token is the ready-made one in `HOLAHOST_TOKEN`, issued by the dev
  minter (ADR C-4). When `auth` arrives, the token is requested by `client_credentials` from
  `HOLAHOST_CLIENT_ID` / `HOLAHOST_CLIENT_SECRET` and cached in process memory until it expires;
  that is the only step that changes.
- A missing `HOLAHOST_TOKEN` → a configuration error before any service call.
- Neither the secret nor the token is printed in normal output, in `--json`, or in error messages.
- The token is not written to disk.

### US-C10: The end-to-end request identifier

> As an Operator, I want every call to carry a request id, so that I can trace one command across both services' logs.

**AC:**
- The CLI generates an `X-Request-ID` and sets it on every outgoing call; on dev it is the only thing
  that does — there is no nginx in the path.
- All the calls of one command — every one of the one-shot's, its reads of the upload's status
  included — carry **the same** identifier.
- With `--json` the identifier is present in the output, so that the corresponding entries can be
  found in the services' logs.
- The identifier is not reused between runs of a command.

### 2.10 Coverage of the user journey map (§1.3)

| Transition on the map | Covered by |
|---|---|
| `shell → ingested` (`ingest`) | US-C01 |
| `ingested → ingested` / `answered → ingested` (`replace`) | US-C02 |
| `ingested → answered`, `answered → answered` (`ask`) | US-C03 |
| `shell → answered` (one-shot) | US-C04 |
| `ingested → removed`, `answered → removed` (`rm`) | US-C05 |
| The "search returned nothing" branch (§1.3.4) | US-C06 |
| The `401` / `429` / `502` / network-failure branches (§1.3.4) | US-C07 |
| Step 1 of the end-to-end `ask` path (§1.3.3) | US-C09 |
| Setting `X-Request-ID` on every call (§1.3.5) | US-C10 |
| The `--json` flag (§1.3.2) | US-C08 |

---

## Stage 3. Tech Constraints Doc

### 3.1 System architecture

The tool is a process on a developer's machine that lives exactly as long as the command runs. It has
no infrastructure of its own: no database, no background daemon, no state between runs. The token is
cached in process memory and dies with it; the `document_id` is printed for the operator and stored
nowhere — which is why the one-shot has to delete the document it created itself, as there will be no
second chance to recall its identifier.

```mermaid
flowchart LR
    OP[operator] --> CLI[guest-reply<br/>a process on a developer's machine]
    CLI -->|HTTP| RAG[the documents service<br/>localhost:port]
    CLI -->|HTTP| LLM[the generation service<br/>localhost:port]
    CLI --> FS[(the local guidebook file)]
    CLI -.->|token| MINT[the dev minter]
```

It works only against the local dev stack (§1.2). There is neither a gateway nor nginx in the path —
the calls go to the containers' published ports, so the tool sets `X-Request-ID` on every request
itself (US-C10).

### 3.2 Code architecture

Clean architecture is not applied here: there are no layers, because there is no domain (§1.3.5). The
structure is flat and reflects three roles — parsing commands, calling services, and the prompt
assets.

```
guest_reply/
  cli.py              # command and flag declarations, exit codes, printing
  config.py           # typed settings from the environment
  errors.py           # the tool's error types, one per reaction (and exit code)
  clients/            # HTTP clients for the platform's services: one per service, the shared call
                      # (headers, timeouts, the error envelope), and the token
  flows.py            # the sequence of calls for each command
  prompt/             # assets: the system prompt, the context and fragment templates (files, not
                      # code), and their rendering by substitution
```

There is one dependency rule, checked by import-linter: `flows.py` knows about `clients/` and the
prompt; `clients/` and `prompt/` know nothing about the scenarios or the commands. `flows.py`
branches on the services' answers only where the scenario itself does, never on the text of what
they return: on an uploaded document's `status` — read again while it is `pending`, done when it is
`indexed` — and on its `failure`, which ends the command, after deleting the document where the
command calls for it (§1.3.4); and on an empty search, which leaves nothing to generate from.

### 3.3 Technology stack

| Layer | Choice |
|---|---|
| Language | Python 3.12 — the same toolchain as the services, with shared linters and hooks |
| CLI framework | `typer` (on top of `click`): typed command signatures and generated `--help` |
| HTTP client | `httpx` (synchronous) — connect and read timeouts set separately |
| Validation | Pydantic v2 for settings and for parsing responses |
| Packaging | poetry, as part of the monorepo; installed with `poetry install`, with no separate distribution |
| Tests | pytest with `pytest-httpserver`: a local fake of both services, so the tests never reach real ones |
| CI | `tools-ci`: ruff, mypy, import-linter and the tests, for this tool and the dev minter, plus a build of the minter's image |

### 3.4 Parameters and limits (numbers)

| Parameter | Value | Rationale |
|---|---|---|
| Connect timeout | 5 s | the services are local; longer means the stack is not up |
| Read timeout for search, metadata and an upload | 10 s | with headroom over the documents service's budgets for a search and for accepting an upload; the upload call no longer waits for the indexing |
| Read timeout for generation | 35 s | slightly more than the services' synchronous ceiling, so that the service's own error reaches the operator instead of a client-side cut-off |
| Pause between reads of an upload's status | 1 s, doubling, at most 10 s | the interval the documents service asks of a caller, per document; each read counts against its limit on reads of a document |
| `INDEXING_WAIT_MAX` | 15 min | longer than the documents service lets one indexing run take, with room for a queue ahead of it; past it the operator is told the `document_id` rather than left at a silent prompt |
| `RETRY_ON_429_MAX` | 3 | after three `Retry-After` waits there is no point continuing — the limit is set too low for the scenario |
| Longest `Retry-After` waited | 60 s | the services count in hourly windows; a longer wait can mean most of an hour, and the operator at the terminal is better told how long than left at a silent prompt |
| Repeat after `401` | 0 while the token is ready-made; exactly 1 once `client_credentials` exists | re-reading a ready-made token sends the same one; with `auth`, a second `401` means a problem with the credentials, not a stale token |
| Retries on `5xx` and timeouts | 0 | upstream retries are the services' job; duplicating them here would multiply the load |
| Maximum file size | not checked | the limit belongs to the documents service; duplicating the number in two places guarantees divergence |

### 3.5 Security

| Aspect | Decision |
|---|---|
| Credentials | `client_id` / `client_secret` or a ready-made dev token, taken from the environment; never written to disk, never shown in the output, and masked in error messages |
| Token | in process memory only, and never in `--json` |
| Transport | the dev stack is local, so HTTP is acceptable; a non-local address requires HTTPS |
| The operator's input | the guest's message and the document's name are passed as data; they are substituted into the prompt in the user role and no instructions are taken from them — the protection against injection sits here because the prompt lives here |
| The file | read as bytes, never executed and never interpreted |

### 3.6 Out of scope for this iteration

- Any environment other than local dev.
- Storing a command history, caching answers, a configuration file.
- An interactive mode and a multi-turn dialogue.
- Processing several documents or messages in parallel.
- Retries of upstream errors and limits of the tool's own.
- Output formats other than text and `--json`.

### 3.7 Happy path at component level

```mermaid
sequenceDiagram
    participant OP as operator
    participant CLI as guest-reply
    participant RAG as the documents service
    participant LLM as the generation service

    OP->>CLI: ask --file <guidebook> "<guest message>"
    CLI->>CLI: obtain a token, generate an X-Request-ID
    CLI->>RAG: create the document (the file)
    RAG-->>CLI: 202 document_id, status pending
    loop until the status is final
        CLI->>RAG: read the document
        RAG-->>CLI: 200 status
    end
    CLI->>RAG: search (document_id, the guest's message)
    RAG-->>CLI: 200 fragments
    CLI->>CLI: substitute the fragments and the message into the prompt assets
    CLI->>LLM: generate (system, messages, the model alias)
    LLM-->>CLI: 200 text + usage
    CLI->>RAG: delete the document
    RAG-->>CLI: 204
    CLI-->>OP: the answer's text
```

---

## Stage 5. Use Cases

The actor is the same throughout — the operator. The input is what they typed on the command line and
set in the environment; the output is what is printed, plus the exit code. There is no logic of the
tool's own in these flows: they are sequences of calls (§1.3.5).

### UC-C1. Upload a guidebook

- **Actor:** Operator
- **Input:** `file_path: Path`, `name: str | None`
- **Output:** `document_id: str`
- **Flow:** reads the file from disk, obtains a token, creates the document in the documents service
  with a single call, reads the document until the service reports it indexed, and prints the
  identifier. If the service reports that it could not index the upload, the flow deletes the
  document and fails with the service's reason.

### UC-C2. Replace a guidebook

- **Actor:** Operator
- **Input:** `document_id: str`, `file_path: Path`, `name: str | None`
- **Output:** `document_id: str` (the same one)
- **Flow:** reads the file, replaces the document's content with a single call, and waits for the
  new content to be indexed as UC-C1 does. It does not do a delete-then-create pair — atomicity is
  the service's to provide — and on a failure it deletes nothing: the previous content is still
  there.

### UC-C3. Answer a guest message

- **Actor:** Operator
- **Input:** `document_id: str`, `guest_message: str`
- **Output:** `answer: str` (or, in machine-readable mode, a structure with `usage` and the actual
  provider and model)
- **Flow:** searches the documents service for relevant fragments; on an empty result it stops
  without touching generation; otherwise it substitutes the fragments and the message into the prompt
  assets, calls generation, and prints the text it gets back.

### UC-C4. Answer from a local file (one-shot)

- **Actor:** Operator
- **Input:** `file_path: Path`, `guest_message: str`
- **Output:** `answer: str`
- **Flow:** performs UC-C1, then UC-C3, then UC-C5 over the document it created. The deletion happens
  even when generation fails; an upload error stops the scenario before the remaining steps.

### UC-C5. Delete a document

- **Actor:** Operator
- **Input:** `document_id: str`
- **Output:** nothing
- **Flow:** deletes the document with a single call.

Obtaining and caching the token and setting the end-to-end request identifier are not use cases of
their own: they happen in each of the five and have no standalone result for the operator.

---

## Stage 7. CLI Contract

The tool's contract is its command line, its output stream and its exit code.

### 7.1 Commands and arguments

```
guest-reply ingest  <file> [--name <str>] [--json]
guest-reply replace <document_id> <file> [--name <str>] [--json]
guest-reply ask     <document_id> "<guest_message>" [--json]
guest-reply ask     --file <file> "<guest_message>" [--json]
guest-reply rm      <document_id> [--json]
```

| Argument / flag | Type | Rules |
|---|---|---|
| `<file>` | path | an existing readable file; the content is not checked — the service does that |
| `<document_id>` | UUID string | the syntax is checked locally, the existence by the service |
| `<guest_message>` | string | passed through as is; the length is bounded by the service |
| `--name` | string | the display name; without the flag, `ingest` takes the file's name and `replace` keeps the previous one |
| `--file` | path | for `ask` only; mutually exclusive with the positional `<document_id>` |
| `--json` | flag | machine-readable output |

### 7.2 Environment variables

| Variable | Required | Purpose |
|---|---|---|
| `HOLAHOST_RAG_DOCUMENTS_URL` | yes | `rag-documents`' origin on the local dev stack (`http://localhost:8080`) |
| `HOLAHOST_LLM_CLIENT_URL` | yes | `llm-client`'s origin on the local dev stack (`http://localhost:8081`) |
| `HOLAHOST_TOKEN` | yes, while there is no `auth` | a ready-made token from the dev minter |
| `HOLAHOST_MODEL_ALIAS` | no | the `llm-client` alias; `default` if unset |
| `HOLAHOST_CLIENT_ID`, `HOLAHOST_CLIENT_SECRET` | once `auth` exists | the s2s client's credentials |

The URLs are origins: each client adds its service's `/api/<svc>` path, which is part of that
service's contract. Plain `http` is accepted only for a local host. A missing or invalid required
variable is a configuration error raised before any network call. The values are printed in no
output mode, error messages included.

### 7.3 Output

Without `--json`, `stdout` carries only the useful result: the `document_id` for `ingest` and
`replace`, the answer's text for `ask`, nothing for `rm`. Diagnostics and errors go to `stderr`.

With `--json`, `stdout` carries exactly one object and nothing else:

```jsonc
// ingest, replace
{ "document_id": "…", "chunk_count": 128, "request_id": "…" }

// ask (success)
{ "answer": "…", "chunks_used": 4, "usage": { "input_tokens": 1240, "output_tokens": 310 },
  "provider": "anthropic", "model": "claude-haiku-4-5", "document_id": "…", "request_id": "…" }

// ask (no relevant context)
{ "answer": null, "chunks_used": 0, "document_id": "…", "request_id": "…" }

// rm
{ "document_id": "…", "deleted": true, "request_id": "…" }

// any error: a service's envelope as it came, or the tool's own error in the same shape
{ "error": { "code": "NotFoundError", "message": "document not found", "details": {} }, "request_id": "…" }

// one-shot whose temporary document could not be deleted: `cleanup_error` joins the answer object,
// or the error object when the answer failed too
{ "answer": "…", …, "cleanup_error": { "document_id": "…", "error": { "code": "…", "message": "…", "details": {} } } }
```

`request_id` is always present — it is what locates a command's run in both services' logs (US-C10).
In the one-shot, the temporary document's `document_id` is visible only in machine-readable mode.
A `code` is the service's own (its error's class name); the tool's own errors follow the same
convention: `ConfigurationError`, `FileUnreadableError`, `TokenRejectedError`,
`ServiceUnreachableError`, `UnexpectedResponseError`, `IndexingNotFinishedError` (its `details`
carry the `document_id`). An upload the documents service could not index is reported under the
service's own `code` and `details`, taken from the document's `failure` — it is the service's
refusal, and the tool does not rename it.

### 7.4 Exit codes

| Code | Situation |
|---|---|
| `0` | success |
| `1` | a configuration error: a required environment variable is unset or invalid |
| `2` | a usage error: an unknown command, a missing argument, a malformed `<document_id>`, `--file` together with `<document_id>` — Click's own code, raised before the command runs |
| `3` | the file does not exist or cannot be read |
| `4` | the document was not found (`404 NotFoundError`) |
| `5` | there is no relevant context — the search came back empty and generation was never called |
| `6` | refused by a limit: a rate limit still refused after `RETRY_ON_429_MAX` waits or with too long a `Retry-After`, or a spent budget |
| `7` | the LLM provider is unavailable (`502 UpstreamLlmError`) |
| `8` | a service was unreachable over the network, did not answer within the timeout, or answered `503` (it could not validate tokens, or could not queue an upload); or an upload was still not indexed after `INDEXING_WAIT_MAX` |
| `9` | a service answered outside its contract: `500`, an unknown status, a body that is not the envelope (a `404` without one means the URL points at the wrong service). An upload that failed for a reason that is the service's — `InternalError` or `IndexingAttemptsExhaustedError` in the document's `failure` — is the same fault, arriving later |
| `10` | the token was refused (`401`) |
| `11` | a service refused the request itself (`400`, `409`, `413`, `415`, `422`): the file, the message, the model alias. An upload the documents service accepted and then refused because of the file itself — every other `failure` — is the same refusal, arriving later |

Code `5` is deliberately distinct from `0`: "there is no answer, because there is nothing in the
document to find" is not a success, and a script calling the tool has to be able to tell the
difference without parsing prose. In the one-shot, a temporary document that could not be deleted
fails the command with the deletion's code even when the answer came: the promise was to leave
nothing behind.

### 7.5 Service errors in the output

The tool prints the `code`, `message` and `details` from the service's error body — `details` is
where the actionable values are (a limit and the actual size, `resets_at`, the available aliases) —
and adds only what the operator can act on: which variable to set, how to get a new token. The raw
response body is not shown in normal mode; with `--json` the error object carries `code`, `message`
and `details` as the service sent them. The tool neither overrides nor renames the services' error
codes, and branches on `code`, not on the status alone: a `429` is a rate limit or a budget.

---

## Stage 8. Detailed Sequence Flow

### 8.0 Modules

```python
# clients/auth.py
class StaticToken:                                      # the ready-made token; client_credentials replaces it with `auth`
    def authorization(self) -> str: ...                 # the `Authorization` header's value

# clients/http.py — one per service: its origin and /api/<svc>, the run's token and X-Request-ID
class ServiceCaller:
    def fetch(self, model: type[M], method: str, path: str, *, read_timeout: float, ...) -> M: ...
    def send(self, method: str, path: str, *, read_timeout: float) -> None: ...

# clients/documents.py — DocumentsClient(caller)
def create(content: bytes, *, filename: str, name: str) -> Document: ...          # accepted, not yet indexed
def replace(document_id: str, content: bytes, *, filename: str, name: str | None) -> Document: ...
def get(document_id: str) -> Document: ...                                        # (document_id, chunk_count, status, failure)
def search(document_id: str, query: str) -> list[Chunk]: ...                      # (chunk_id, text, page, score)
def delete(document_id: str) -> None: ...

# clients/generation.py — GenerationClient(caller)
def generate(*, system: str, messages: list[Message], model: str) -> Generated: ...
# Generated = (text, usage, provider, model)

# prompt/render.py
def render(chunks: list[Chunk], guest_message: str) -> tuple[str, list[Message]]: ...
# reads the system.txt, context.tmpl and fragment.tmpl assets and substitutes the values

# flows.py — `services` carries both clients and the model alias
def ingest(services, path: Path, name: str | None) -> Document: ...             # uploaded and indexed
def replace(services, document_id: str, path: Path, name: str | None) -> Document: ...
def wait_until_indexed(services, document_id: str) -> Document: ...             # reads until the status is final
def ask(services, document_id: str, guest_message: str) -> Answer | None: ...   # None = no relevant context
def ask_from_file(services, path: Path, guest_message: str) -> OneShot: ...     # (document_id, answer, cleanup_failure)
def remove(services, document_id: str) -> None: ...
```

Every call sets `Authorization: Bearer` and the `X-Request-ID` that is shared across the whole run
of a command (US-C10), and `ServiceCaller` translates the HTTP response into the tool's own error
types (`errors.py`) — the services' codes are read there and nowhere else. Waiting out a short
`Retry-After` is also its job, per call: repeating a whole command would upload the file again.

### 8.1 UC-C3 "Answer a guest message"

| # | Module and call | What happens |
|---|---|---|
| 1.1 | `config.load_settings() -> Settings` | a missing or invalid variable → exit with code `1` |
| 1.2 | `clients.auth.StaticToken(settings.token)` | the token stays in process memory |
| 1.3 | `documents.search(document_id, guest_message) -> list[Chunk]` | `404` → code `4`; `429 RateLimitExceededError` → waiting out a short `Retry-After`, at most `RETRY_ON_429_MAX` times |
| 1.4 | if the list is empty → return `None` | generation is not called, exit code `5` |
| 1.5 | `prompt.render(chunks, guest_message) -> (system, messages)` | substitution into the assets; no branching on content |
| 1.6 | `generation.generate(system=…, messages=…, model=settings.model_alias) -> Generated` | `502` → code `7`; `429 BudgetExhaustedError` → code `6` at once |
| 1.7 | printing `text` or the JSON object | |

### 8.2 UC-C4 "One-shot"

| # | Call | What happens |
|---|---|---|
| 2.1 | `documents.create(...)` | on error, exit: the service accepted nothing, and there is nothing to remove |
| 2.2 | `flows.wait_until_indexed(document_id)`, then `flows.ask(document_id, guest_message)` | from here on there is a temporary document. The result is remembered, and so is an exception — a failed indexing and a wait that ran out among them |
| 2.3 | `flows.remove(document_id)` in a `finally` block | runs whatever step 2.2 came to |
| 2.4 | printing the result, or re-raising the original error | a deletion error does not replace the generation error; it is appended to `stderr` (and `cleanup_error` with `--json`). A deletion error after a successful answer: the answer is printed, the deletion error reported the same way, and the exit code is the deletion's. A `404` on the deletion is not an error: the document is gone, which is all the deletion was for |

### 8.3 UC-C1, UC-C2, UC-C5

UC-C5 is one client call, `delete`, plus the common outline of steps 1.1–1.2 and the printing.
UC-C1 and UC-C2 are an upload and a wait:

| # | Call | What happens |
|---|---|---|
| 3.1 | `documents.create(...)` or `documents.replace(...)` | the service answers at once with the document, its status `pending`; a refusal of the call itself (`413`, `415`, `422`, `404`) ends the command here, and `503` is code `8` |
| 3.2 | `flows.wait_until_indexed(document_id)` | `documents.get(document_id)` with the pause of §3.4 between reads, until the status is `indexed` or `failed`, or `INDEXING_WAIT_MAX` has passed → `IndexingNotFinishedError`, code `8`, the document left as it is |
| 3.3 | status `failed` after `ingest`: `documents.delete(document_id)`, then the failure as an error | code `11` when the failure is the file's, `9` when it is the service's (§7.4); the document is gone. After `replace` nothing is deleted — the previous content is still served |
| 3.4 | status `indexed`: printing the `document_id` | `chunk_count` is the one the last read returned |

The wait is not a retry of the upload: the file is sent once, and what repeats is a read. The pause
between reads is a constant of the tool and not derived from a response, since the service states
the interval in its contract rather than in a header.

### 8.4 Metrics

The tool collects none: it is run by hand and lives for seconds. Observability of a run comes from
the `request_id` being printed in machine-readable mode and present in both services' events — it is
what reconstructs a run in full from their logs.

---

## Stage 13. Backlog

The tool has no layers (§3.2), so the order follows the dependencies: settings and clients, then the
scenarios, then the command layer.

### Platform-wide (cross-service)

- `P-01` `tools/dev-minter` — issuing dev tokens and publishing JWKS for the local stack, as a
  container on `backbone` (the services reach it by name from inside theirs); it is needed both by
  the services (validation) and by the tool (calls), so it comes first (C-4)
- `P-02` Registering the `guest-reply-cli` client in `auth`'s git config — `client_id`,
  `allowed_audiences`, TTLs; until `auth` exists this is recorded as a draft of the config

### The tool

- `C-01` Typed settings from the environment, with the required variables checked before any network
  call
- `C-02` Obtaining and caching the token; the source is the dev minter or `client_credentials`
- `C-03` HTTP clients for the services — setting `Authorization` and the shared `X-Request-ID`,
  separate timeouts, translating response codes into the client's own exceptions, waiting out a
  short `Retry-After`
- `C-04` The prompt assets — the `system` prompt and the context template as files, plus rendering
  them by substitution
- `C-05` The command scenarios — `ingest` and `replace` with the wait for the indexing and the
  removal of a document whose first upload failed, `ask`, the one-shot with deletion in `finally`,
  and `rm`
- `C-06` The command layer — commands and flags, human-readable and `--json` output, exit codes per
  class of error
- `C-07` Tests — HTTP is mocked, and what is checked is the order of the calls, the reaction to codes,
  and the exit codes

---

## Deferred decisions (cross-service)

| Stage | The fork |
|---|---|
| 1 | When `auth` arrives relative to this iteration, and how much of its contract has to be fixed in advance (`/token`, JWKS) — decided together with building `auth`, outside this iteration |

The `holahost-auth` middleware (a shared library of the monorepo) and the atomicity of replacing a
document are both settled on the documents service's side.

## Stage 9. Architecture Decision Records (cross-service)

A consolidation of the drafts accumulated over stages 1–8. The decisions kept here are the ones
touching both sides of the iteration; decisions scoped to a single service live in that service's
specification. The format: Context → Decision → alternatives → Consequences.

**C-1. The iteration is two Resource Services, not one combined service**
Context: the functionality (ingestion + retrieval + LLM) previously existed as a single piece; on the
platform it has two different consumers and two different reasons to change.
Decision: split it into `rag-documents` (Document + Chunk) and `llm-client` (Provider + Budget +
Usage), with no shared code between them.
Rejected: carrying the previous service over whole as one service (the LLM key and the budgets end up
inside the documents service, and any other LLM consumer is forced to go through the documents
service); extracting only `rag-documents` with the LLM calls inside it (the same coupling, plus two
owners for one secret).
Consequences: each service changes for its own reason and is deployed independently, and the
provider's key is available to exactly one of them. In exchange, the "answer the guest" scenario
ceases to exist as a whole anywhere in the code: it is assembled only by the caller, and end-to-end
debugging means reading two services' logs by a shared `request_id`.

**C-2. The iteration's orchestration is a CLI, not an Orchestration Service**
Context: the "answer the guest" scenario requires calling two services in sequence; a full
orchestrator and a frontend are not in the iteration's scope.
Decision: the orchestrator's role is played by the console `guest-reply` in `holahost/tools/`, which
also holds the product prompt.
Rejected: an Orchestration Service (another deploy unit, infrastructure and CI/CD just to check
contracts); a script inside one of the services (product logic leaks into a Resource Service, against
the framework specification).
Consequences: both services' contracts are checked by an executable scenario, and the platform does
not acquire a third deploy unit, its infrastructure and its pipelines. In exchange, the product
scenario exists only on a dev machine: neither a frontend nor an external consumer can use it until a
real orchestrator appears.

**C-3. The CLI authenticates as a confidential s2s client; a document's owner is the token's subject**
Context: the operator has no account, `auth` does not issue user tokens yet, and documents have to
belong to someone.
Decision: the CLI is a confidential client using `client_credentials`; in its token `sub ==
client_id`, and the owner of a created document is that `sub`. The ownership rule is polymorphic and
will survive the arrival of user tokens.
Rejected: anonymous access to the services (it breaks the framework specification — JWT validation on
every route except `/health`); a public client with PKCE (there is no browser and no user to
authenticate).
Consequences: from day one the services work under the same authorization scheme as in production,
and the ownership rule — the token's `sub` — is not rewritten when users appear. In exchange, every
document the tool creates belongs to one subject: there is no separation between operators, and there
will not be one on dev.

**C-4. Until `auth` exists, tokens are issued by a dev minter**
Context: `auth` is not in the repository yet, but both services are obliged to validate JWTs offline
already in this iteration.
Decision: the dev minter (`holahost/tools/dev-minter`), a container on `backbone`, signs tokens
with a dev key and publishes JWKS; the services validate against it, and the token contract is taken
from the framework specification unchanged.
Rejected: turning authorization off for the iteration (the middleware and its tests would have to be
written later and blind); building `auth` first (it pushes the iteration out and deprives it of a
verifiable result).
Consequences: the validation middleware is written and tested against real tokens rather than filled
in blind later. In exchange, a temporary component appears that will have to be removed, along with
the risk that the real `auth`'s contract diverges from the one the validation was written against.

**C-5. The product prompt lives in the CLI — as an asset, not as code**
Context: the "answer the guest" prompt is the iteration's only product specificity; the generation
service stores no prompts, and the documents service knows nothing about generation.
Decision: the `system` prompt and the chunk-substitution template are static files shipped with
`guest-reply`; the code only reads them and substitutes values. This does not break the "the CLI has
no logic of its own" invariant (§1.3.5); when an Orchestration Service appears, the assets move to it.
Rejected: the prompt in `rag-documents` (the documents service knows nothing about generation); the
prompt in `llm-client`'s config (see B-1); assembling the prompt in the CLI's code by branching on
chunk content (that is product logic in a tool that must not have any).
Consequences: the prompt's text is edited without deploying the services, and the "the CLI has no
logic of its own" invariant stays checkable: assets are data, not code. In exchange, the quality of
an answer depends on a file that is versioned nowhere separately and that will travel with the
orchestrator when it moves.

**C-6. Zero retries of upstream errors in the tool** ⚠ Gap: the decision was taken in §3.4 and was
never written up as a draft.
Context: the tool sees `5xx` and timeouts from the services, while the generation service already
retries the vendor internally.
Decision: the CLI does not repeat `5xx` or timeouts; the only things repeated are waiting out a
short `Retry-After` on `429 RateLimitExceededError` and, once `auth` exists, a single token
re-request on `401`. Reading an upload's status until it is final is not a retry and is not
covered by this decision: nothing failed, the file is not sent again, and the documents service
does the retrying of the indexing itself.
Rejected: retries with backoff of the tool's own (they multiply the load on top of the service's
retries and stretch out the time before the operator, who is at the terminal, hears about it and
repeats the command themselves).
Consequences: the load on a failing provider is not doubled, and the operator learns about the
failure straight away. In exchange, a one-off network failure requires repeating the command by hand,
which automation built on top of the tool has to account for.
