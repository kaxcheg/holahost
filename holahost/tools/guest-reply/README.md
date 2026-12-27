# guest-reply

A console tool that answers a guest's question from a property's own document, by calling
`rag-documents` for the relevant fragments and `llm-client` for the reply. It is not a deploy unit:
no image, no ECR, no environment beyond a developer's machine.

Its point is to be the thinnest possible real caller of the platform. Running it end to end against
a local stack exercises the whole contract — the `backbone` network, offline JWT validation,
layered rate limiting, the error envelope, `X-Request-ID` propagation — without a frontend or a
second deploy unit. It does what an Orchestration Service will later do, and no more: it holds no
domain logic of its own, and anything it grows beyond calling services in order, reacting to their
error codes and printing is a sign the decision belongs in a service instead. The one piece of
product logic, the "answer the guest" prompt, is data: the assets in `guest_reply/prompt/`.

See the platform contract in [`../../README.md`](../../README.md); the full design is
[`docs/guest_reply_spec.md`](docs/guest_reply_spec.md).

## Commands

```
guest-reply ingest  <file> [--name <str>] [--json]
guest-reply replace <document_id> <file> [--name <str>] [--json]
guest-reply ask     <document_id> "<guest_message>" [--json]
guest-reply ask     --file <file> "<guest_message>" [--json]     # one-shot, no stored document
guest-reply rm      <document_id> [--json]
```

stdout carries only the result — a `document_id`, an answer's text — and `--json` turns it into
exactly one JSON object, which always carries the run's `request_id`: the key that finds the run in
both services' logs. Diagnostics go to stderr.

`rag-documents` accepts an upload at once and indexes it afterwards, so `ingest`, `replace` and the
one-shot send the file once and then read the document's status — pausing 1 s, doubling up to 10 s,
for at most 15 minutes — until it is indexed or failed. A `document_id` that `ingest` printed can
be asked at once. An upload the service could not index is reported under the service's own `code`
and `details`; `ingest` deletes such a document, so it leaves nothing behind, while `replace`
deletes nothing — the previous content is still served. A wait that runs out names the
`document_id` and leaves the document as it is (the one-shot deletes its temporary one whatever
happens). `ask` on a document with nothing indexed yet says so — "not indexed yet", or "could not be
indexed" — and does not call generation.

## Configuration

| Variable | Required | What |
|---|---|---|
| `HOLAHOST_RAG_DOCUMENTS_URL` | yes | `rag-documents`' origin, e.g. `http://localhost:8080` |
| `HOLAHOST_LLM_CLIENT_URL` | yes | `llm-client`'s origin, e.g. `http://localhost:8081` |
| `HOLAHOST_TOKEN` | yes | a token from the [dev minter](../dev-minter/README.md), until `auth` exists |
| `HOLAHOST_MODEL_ALIAS` | no | the `llm-client` alias to generate with; `default` if unset |

Two origins rather than one: dev has no gateway, so each service answers on its own published port;
the client adds each service's `/api/<svc>` path. Plain `http` is accepted only for a local host.
A missing or invalid variable is refused before any network call, and no value — the token least of
all — is ever printed.

## Running it locally

```bash
poetry install
make -C ../dev-minter dev-up                                  # the minter, on backbone
(cd ../../services/rag-documents && make dev-up)              # :8080
(cd ../../services/llm-client && make dev-up)                 # :8081
export HOLAHOST_RAG_DOCUMENTS_URL=http://localhost:8080 HOLAHOST_LLM_CLIENT_URL=http://localhost:8081
export HOLAHOST_TOKEN=$(make -s -C ../dev-minter token)       # valid 30 days
poetry run guest-reply ask --file guidebook.pdf "What time is check-in?"
```

## Exit codes

| Code | Situation |
|---|---|
| `0` | success |
| `1` | configuration error — a variable is unset or invalid |
| `2` | usage error — unknown command, missing argument, `--file` together with a `document_id` |
| `3` | the file does not exist or cannot be read |
| `4` | document not found |
| `5` | no relevant context — the search came back empty and generation was never called |
| `6` | refused by a limit — a rate limit not worth waiting out, or the token budget |
| `7` | the LLM provider is unavailable |
| `8` | a service was unreachable, timed out, or answered `503` — it could not validate tokens, or could not queue an upload (nothing was stored; try again); or an upload was still not indexed after 15 minutes (`IndexingNotFinishedError`) |
| `9` | a service answered outside its contract — or failed to index an upload through its own fault (`InternalError`, `IndexingAttemptsExhaustedError`) |
| `10` | the token was refused (`401`) — mint a new one |
| `11` | a service refused the request itself — the file, the message, the model alias, a document not indexed yet; or refused an accepted upload's file when indexing it |

Code `5` is deliberately distinct from `0`: "no answer, because the document has nothing to say" is
not success, and a script calling the tool has to tell them apart without parsing prose. An error
prints the service's own `code`, its message and its `details`; with `--json` the error object
carries them as they came.

A `429` from the rate limiter is waited out when `Retry-After` is at most a minute, up to three
times; a longer wait, or a spent budget, is reported at once with how long to wait. Nothing else is
retried: the services retry upstream themselves. Reading an upload's status until it is final is
not a retry — nothing failed, and the file is not sent again. An answer is waited for 10 s, a
generation's 35 s: no call waits for an indexing.
