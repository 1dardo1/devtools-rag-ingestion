# Proposal: serving a document's content, `GET /documents/{document_id}/content`

- **Status:** Approved by Carlos on 2026-12-29. Named in the approval: the narrow port
  and the new use case (decisions 1 and 2), no hash header (decision 4, option X) and the
  extension of the README guard test (decision 8). Questions 3 to 5 were not answered.
  Built so far: the first pull request of "Order of work" (port, use case, PostgreSQL
  adapter; the port's method is `read`) and the second (endpoint, provider, wiring,
  OpenAPI declaration, README and guard, integration test). Decision 9 is pending.
- **Scope:** ingestion's side of `devtools-rag-contracts` ADR 0010, which Carlos
  accepted on 2026-12-12. **The decision to serve the bytes at that route is made
  and is not reopened here.** This proposal settles what that ADR left to
  ingestion: where the read lives in the hexagon, the use case, how the endpoint
  stays synchronous with up to 5 MiB in memory, the response headers, how the route
  meets the body cap and the request transaction, the README guard, the OpenAPI
  declaration of a binary body, and which snapshots to correct.
- **Format:** follows `docs/proposals/relay-internals.md` and
  `docs/proposals/outbox-retention.md`. Each decision marked *needs approval* is one
  `docs/COLLABORATION.md` section 4 lists (a port signature, a new endpoint's
  behaviour that touches the HTTP API, caching in one rejected option). A decision
  marked *a question* is presented with its alternatives and **not** decided.
- **Guesses are marked as guesses.** A number with no measurement behind it says so.

## What is being decided

Given that the route exists and answers as ADR 0010 says, how ingestion builds it.
Fixed by that ADR, repeated here only so this file can be read alone:

- `200`, `Content-Type: application/octet-stream`, the stored bytes as the body. No
  JSON, no base64, no metadata.
- An unknown `document_id` is the existing `404` with code `document_not_found`; a
  malformed one is the existing `422` with code `invalid_request`. No new code.
- The document's `status` does not gate the read. Bytes are never updated after they
  are stored. No authentication until Phase 13. No constant, model or schema in
  `rag_contracts`, no event change, no contracts release, no move of ingestion's pin.

## Constraints, with sources

1. **The bytes live in `documents.content` and nowhere else** (ADR 0012). `size_in_bytes`
   is constrained to match the content, so a stored row always has its bytes: the only
   way a read finds nothing is that the row does not exist.
2. **`SELECT` in `PostgresDocumentRepository` deliberately does not name `content`.**
   ADR 0012 kept the bytes on `documents` on the argument that TOAST moves large
   values out of line, so a query that never names the column never reads them, and
   the comment in `document_repository.py` says that claim holds only if the queries
   keep their word. The new read is the first query that names `content` for a read.
3. **`Document` does not hold the bytes** (`domain/document.py`), so `get` cannot be
   reused: it returns an entity with no content, by design.
4. **Ports, use cases, adapters and endpoints are synchronous** (ADR 0007, `CLAUDE.md`).
   FastAPI runs a `def` endpoint in a threadpool, 40 workers by default (ADR 0007).
5. **One request, one connection, one commit** (ADR 0017): `transaction_per_request`
   hands every provider the same connection and commits when the endpoint returns.
6. **The cap in `body_limit.py` is on the request body** (ADR 0018) and is the
   outermost middleware.
7. **The README is held by a guard in both directions** (ADR 0023), and every endpoint
   must be `def` (`test_every_endpoint_is_synchronous`, ADR 0015).
8. **Render's free service sleeps after 15 idle minutes and takes up to about a minute
   to wake; Neon suspends after 5** (ADR 0025). A keep-alive pinger was rejected there
   because it would hide the cost.

## Decisions

### 1. Where the read lives: a narrow port, `DocumentContentReader` (approved 2026-12-29)

A new `Protocol` in `domain/ports.py` with one method that returns a document's bytes,
or `None` when there is no such document. A new adapter, `PostgresDocumentContentReader`,
in its own module under `infrastructure/postgres/`, takes a connection and never
commits (ADR 0013).

**Why this way.** The reason is constraint 2. If the read were a method on
`PostgresDocumentRepository`, one file would hold both the query that is careful never to
touch the column and the query whose whole job is to read it. In its own module, **the
reader is the only file in the repository that names `content` in a `SELECT`**, and a
unit test can hold that sentence (see the test plan). It is the same reasoning ADR 0027
used to keep `EventBacklog` off `EventPublisher`: a read with a different client and a
different cost does not belong on the port that guards another invariant.

**Rejected: a new method on `DocumentRepository`** (`content_of`, say). It is the smaller
change, mirrors `add(document, content)` (the repository already takes bytes in), and has
precedent in the repository's own two query methods. Rejected as the recommendation
because it removes the structural separation above, and because it widens a port that
`GetIngestionStatus` and `IngestDocument` already depend on, so every fake of it grows a
method that neither needs. It is a defensible choice, and the weaker half of this
disagreement is taste: see the questions.

**Rejected: reusing `get`.** It cannot work (constraint 3), and making `Document` carry
bytes would copy megabytes through every status lookup and every fake, a cost the entity's
docstring says it was designed to avoid.

The method's name and the exact return type are not decided here beyond "bytes or
`None`". If decision 4 below chooses to expose the hash, the return type grows (the
hash is on the same row), and that is a second reason to settle both together.

### 2. A use case, `GetDocumentContent` (approved 2026-12-29)

`GetDocumentContent.execute(document_id) -> bytes | None`, with the one collaborator, the
reader, like `GetIngestionStatus`. It reads no clock and has no rule: it exists because
the endpoint talks only to use cases (`BUILD-PLAN.md`: "the web layer talks only to the use
cases"), and because the dependency seam in `api/dependencies.py` is per use case. `None`
becomes `404` in the HTTP layer, exactly as `get_document` does with `DocumentNotFoundError`
(`GetIngestionStatus` states why: a status code is not a domain concern).

**Rejected: the endpoint calls the reader directly.** It would be one file fewer and would
let the HTTP layer reach a port, which is the dependency arrow the layers exist to forbid.

The content is returned as `bytes`. Whether the bytes still hash to `content_hash` is not
checked on every read (see decision 5): the adapter returns what is stored.

### 3. The endpoint stays `def`, and the bytes sit in memory once (needs approval; the memory figures are guesses)

The handler is `def`, depends on the new provider, calls the use case, and returns a
`Response(content=data, media_type="application/octet-stream")`. Starlette sets
`Content-Length` from the body itself, so that header needs no decision (decision 4 is
about other headers). It answers `404` through `DocumentNotFoundError` like its sibling.

**What memory costs.** The driver holds the row's value, then hands the application a
`bytes` object, and the response holds that object until it is sent. **Guess, to be
measured in the implementation pull request:** one request for a 5 MiB document peaks at
two to three times 5 MiB, the driver's buffer plus the `bytes` plus anything an
implementation copies. At the threadpool's 40 workers the worst case is 40 concurrent
reads of the largest document, about 600 MiB. Render's free instance is **recalled as
512 MB of memory and not verified**; ADR 0025 does not record it. So the worst case is
over the limit, and the worst case needs the largest document 40 times at once. The only
expected reader is the retrieval consumer, whose concurrency Phase 9 has not decided, and
ADR 0025 guesses typical pages at 50 KB (also a guess). Nothing here is measured, and
nothing here is a reason to complicate the route today.

Two rules cost nothing and are part of the proposal: **no copy is made on the way out**
(the adapter returns the driver's `bytes`, the use case returns it unchanged, the endpoint
hands it to `Response` as is), and **the endpoint never decodes, encodes or concatenates**.
The implementation pull request measures peak memory for a maximum-size document with
`tracemalloc` and reports the number; if it contradicts the guess, the route is revisited
before it ships.

**Rejected: streaming the value from PostgreSQL in chunks** (`substring(content from n for
m)` in a loop, or a large object, with a `StreamingResponse`). It lowers the peak, and it
needs several round trips to a database that may have to be woken, a transaction held open
for the transfer, and for large objects a migration (a schema change, section 4). It buys
a bound that no measurement says is needed, and it is the optimisation `ARCHITECTURE.md`
principle 10 says to take after measuring.

**Rejected: a concurrency limit on this route** (a semaphore, or a lower threadpool for it).
It is a form of concurrency control (section 4) and a second tuning knob; it answers a
worst case nobody has observed. It is the first thing to reach for if the measurement shows
trouble.

### 4. Response headers: `Content-Length` yes, no hash header (X, approved 2026-12-29)

`Content-Length` and `Content-Type: application/octet-stream` are settled (above and ADR
0010). **Whether to also expose the document's hash is not decided here.** The options:

- **X. No hash header.** What ADR 0010 implies: retrieval already has `content_hash` from
  the event and computes the SHA-256 of what it received, which for 5 MiB takes
  milliseconds. A header would carry the same fact a second time, and ADR 0010's reason
  for "no metadata in the response" was exactly that two sources for one fact can disagree.
  Cheapest, and the first reader of the route gets nothing it cannot do itself.
- **Y. `ETag` set to the stored `content_hash`.** The hash is already on the row
  (`documents.content_hash`), so it costs no computation, and it would let a reader that
  keeps a copy ask "is it still this?" cheaply. **But the stored hash proves nothing about
  the bytes sent**: it is a column, not a measurement of the body, so a corrupted `content`
  would carry a correct header. Retrieval would still have to hash the body to check
  integrity, so the integrity argument for Y does not hold; only the revalidation argument
  does, and revalidation is caching (section 4), which this proposal does not introduce.
  It also makes the route's contract larger than ADR 0010 wrote.
- **Z. A non-standard header such as `X-Content-SHA256`.** Same objection as Y, without
  the benefit of a standard meaning.

Neither Y nor Z is rejected for good. X is what the accepted ADR describes, and anything
else should be a conscious addition. **A question for Carlos, not a decision.** If Y or Z
is chosen, the use case returns the hash with the bytes, which changes decision 1's return
type and ADR 0010's sentence "no metadata", and the ADR is corrected in place
(`COLLABORATION.md` section 8).

**Not set, on purpose:** `Content-Disposition` (no filename exists; the stored row has none),
`Cache-Control` (the route is not cacheable by decision, see section 4), a charset (the
bytes are opaque).

### 5. Integrity is checked in tests, not on every read (needs approval)

ADR 0010 says "relies on a test in ingestion asserting that the bytes hash to
`content_hash`". The route does not recompute the hash per request: it would read the same
5 MiB it just read and hash it for a guarantee retrieval is going to check anyway, on a
free instance.

**Rejected: hash on every read and answer `500` on a mismatch.** It would turn silent
corruption into a loud failure, which is honest, and cost CPU on every read to guard against
an event the domain makes impossible by construction (`ContentHash.of` computes the digest
from the same bytes at ingestion, and the column constraints restate it). The right place to
spend that check is the test that proves the round trip.

### 6. Transaction and the body cap: nothing changes, and one thing must be checked

- **The body cap** (constraint 6) counts request bytes. This route is a `GET` with no body,
  so the middleware has nothing to refuse, and **it does not touch the response**: a 5 MiB
  response passes through it. ADR 0018's two numbers (5 MiB decoded and 7 MiB on the wire)
  are about requests, and the response is neither: it is the decoded size, with no base64
  expansion, which is the point of ADR 0010's choice. No change to the cap.
- **The request transaction** (constraint 5) gives the route a connection that commits when
  the handler returns; for a transaction that only selected, the commit is a no-op, as ADR
  0017 already says for `GET /outbox/backlog`. The provider is built like its siblings, on
  the request's connection.
- **To verify in the implementation, not assumed:** whether FastAPI in the installed version
  runs a yield-dependency's exit **before or after** the response body is sent. If it runs
  after, the connection is held for the duration of a 5 MiB transfer to a slow client, which
  is longer than the query. The answer decides whether the route is fine as built or the
  bytes should be read, the connection released and only then the response returned. The
  repository's tests for `transaction_per_request` were written against exactly this question
  and the answer for this route is one more assertion, not a new design.

### 7. OpenAPI: a binary body declared by hand (needs approval)

A `Response` return type generates no schema, so the route declares it:

```python
responses = {
    200: {
        "content": {
            "application/octet-stream": {
                "schema": {"type": "string", "format": "binary"}
            }
        },
        "description": "The document's stored bytes.",
    },
    404: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
}
```

with `response_class=Response`. **The exact keys are to be checked against the installed
FastAPI (the version ADR 0018 names)**, and the generated `/openapi.json` is what the README
guard reads. This block is illustrative and is not code to merge. The `404` and `422` use the
existing `ErrorResponse`, so the route is documented as refusing in the shape every other
route does.

**Rejected: `StreamingResponse` or `FileResponse` for the sake of a ready-made binary
schema.** Nothing about the body streams (decision 3) and nothing is a file; they would put
a cost behind a documentation convenience.

### 8. The README and its guard (approved 2026-12-29; second pull request)

The README gains the route in "What it accepts", **with a `curl` run against a real server**
(as ADR 0023 did for the others), showing the headers and a hash of the body matching the
`content_hash` of the document just posted. `tests/unit/test_the_readme_describes_the_real_api.py`
gets the route in `_DOCUMENTED_ROUTES`.

**A gap that has to be fixed in the same pull request.** The guard's other direction checks
that the README still mentions each route by its **fixed leading segment**:
`path.split("{")[0]`. For `/documents/{document_id}/content` that segment is `/documents`,
which the README already contains for the status route. So *as written, deleting the new
section would leave the guard green.* The implementation extends the check to look for the
trailing segment (`/content`) when a path has one. That is an edit to an existing test, which
section 4 puts behind approval, and it strengthens the test rather than weakening it.

**Rejected: leaving the route out of the README and the guard.** It would be the exact drift
ADR 0023 was written to prevent, on the one route another service depends on.

### 9. Stale snapshots in `devtools-rag-contracts`

ADR 0010 says the two stale documents "are corrected in that ingestion pull request". An
ingestion pull request cannot edit another repository's files, so the correction is a
**contracts pull request opened with the route's implementation**, and this proposal lists it
so neither is forgotten:

- `docs/INGESTION-AT-A-GLANCE.md` section 3.1: add the route's row to the endpoints table,
  and **delete the bullet "No endpoint returns content, hash or size"**, which becomes false.
- `docs/EVENT-INVENTORY.md` section 4.1: mark the gap closed and point to ADR 0010 and the
  route. Section 4.2 and the header stay.
- `CLAUDE.md` of that repository: strike the first gap from "Next".
- **Observed, not part of this:** the snapshot's endpoints table (2026-10-28) also lacks
  `GET /outbox/backlog`, which exists. It is a different drift with a different owner of the
  fix, and is mentioned only so the contracts pull request can decide.

Retrieval's own `docs/proposals/toolchain-scaffold.md` (which says retrieval must not call
ingestion) is corrected in a retrieval pull request. It is not edited from here.

## Effects on what already exists

- **Ports.** One new `Protocol`. `DocumentRepository`, `EventPublisher`, `EventBacklog`,
  `Outbox` and `EventBroker` are untouched, and so are all existing fakes.
- **The domain.** Nothing in `domain/` changes except the one `Protocol` in `ports.py`
  (the file section 4 names under "adding a port"); no entity, value, rule or error.
- **Schema.** None. No migration, no index (the lookup is by primary key).
- **The status route.** Unchanged. It still returns no content, hash or size.
- **`dependencies.py` and `main.py`.** One more dependency that raises
  `NotImplementedError` until the composition root overrides it, so
  `test_the_application_ships_unwired` keeps meaning what it says, and one more provider in
  `build()` on the request's connection.
- **The outbox, the relay and the event.** Nothing. No payload field, no contracts release
  and no change to the pin.
- **Public surface.** A second unauthenticated read on a public URL. ADR 0010 records it as
  a cost: anyone who knows a random `document_id` can read the bytes, and the route spends
  bandwidth on free plans whose limits are unresearched. Phase 13 owns it.

## Known costs

- **Cold start is the cost, and it is retrieval's to wait out.** The relay never touches the
  API, so nothing wakes Render. The first content request after 15 idle minutes waits for
  Render (up to about a minute, ADR 0025), and the first query after 5 idle minutes on Neon
  waits for Neon on top: the two cold starts of ADR 0025 stacked. A client timeout shorter than
  that turns a healthy service into a failure. Ingestion cannot fix it and does not try: a
  pinger was rejected in ADR 0025, and ADR 0010 accepted the coupling on purpose. What
  ingestion can do is say so in the README next to the route, because the first reader of the
  route is another service with a timeout.
- **Memory** under decision 3, a guess until measured.
- **No measure of how often it is read.** Nothing counts requests to this route. Not added.

## What this does NOT include

- Any code, test, migration or workflow. This is a proposal.
- Authentication, rate limiting, and any bandwidth bound (Phase 13).
- Caching, conditional requests, range requests, streaming (all rejected or deferred above).
- A health endpoint, a way to re-announce a lost event, or anything about retrieval's retry
  policy (a recommendation in ADR 0010 for retrieval's Phase 9).
- Changes to `rag_contracts` or the event, and the contracts pull request of decision 9
  itself (it is listed, and is a separate pull request in a separate repository).
- Indexing report-back. That is `docs/proposals/indexing-result-consumer.md`.

## Test plan, once approved

- **Unit tests with fakes** (no container): the use case returns the bytes for a known
  document and `None` for an unknown one; the endpoint answers `200` with
  `application/octet-stream` and the exact bytes, including bytes that are not valid UTF-8
  and contain a NUL; `404` with `document_not_found`; `422` with `invalid_request` for a path
  that is not a UUID; the route is `def` (the existing guard); the dependency ships unwired.
  A guard that **only `document_content_reader.py` names `content` in a `SELECT`** among the
  repository's PostgreSQL modules, so ADR 0012's TOAST claim stays true by construction.
- **Integration test through the real route, with a real PostgreSQL** (ADR 0011): create a
  collection, `POST` a document through `build()` (so the transaction boundary is real), `GET`
  the content, and assert **the hash round trip**: `sha256(body) == content_hash` stored on the
  row **and** `== the content_hash in the outbox row's payload`. That is the assertion ADR 0010
  says the contract relies on. One variant with a **maximum-size** document (5 MiB, the domain
  limit) to prove the size end to end and to take the memory measurement of decision 3.
- **The README guard**, extended as in decision 8, passes with the route and fails when its
  README section is deleted (proved by deleting it once, locally, and restoring it).
- **Not tested here:** the cold start on Render and Neon, which only the deployed service can
  show, and the real behaviour of FastAPI's yield-dependency exit (decision 6) beyond the one
  assertion that follows from it.

## Order of work, once approved

Two pull requests, each under the 400-line target, because the first is invisible to a caller:

1. The port, the use case and the PostgreSQL adapter, with their unit and integration tests.
2. The endpoint, the provider and its wiring, the OpenAPI declaration, the README and its
   guard, and the integration test through the real route. Then, in the contracts repository,
   the corrections of decision 9.

Neither is blocked on retrieval or on the Upstash test. The route can ship before a consumer
exists.

## Why this way (teaching notes)

- **The trade-off.** Simplicity of one more method against a structural guarantee that one
  file is the only one that reads the large column. The pattern is **interface segregation**
  (the I in SOLID), applied to a port, with a specific performance reason behind it.
- **C# and Java.** A narrow port is a small interface such as `IDocumentContentReader` beside a
  larger repository, in the way a read model gets its own interface in a CQRS layout. Returning
  `bytes` from an endpoint is `FileContentResult` in ASP.NET, or a `ResponseEntity<byte[]>` in
  Spring, and the `def` endpoint on a threadpool is the same model as a synchronous controller
  action on a server thread.
- **What it makes easy, what it makes hard.** Easy: retrieval gets one honest, repeatable read
  that needs no new contract. Hard: ingestion now has a read path whose cost scales with document
  size on a 512 MB-class free instance, and the first time it hurts will be in production.
- **The hash question.** An integrity header proves something only if it is computed from the
  bytes sent. A stored column is a claim, not a measurement, so the cheap header is the one that
  proves least.

## Questions for the reviewer

1. **Narrow port or a method on `DocumentRepository`?** *Answered 2026-12-29: the narrow port.* The recommendation is the narrow port,
   for the single-file-reads-`content` guarantee. Is that worth a new port, or is one more
   method simpler to defend?
2. **Hash on the response: X, Y or Z?** *Answered 2026-12-29: X.* The proposal's default is X (none), as ADR 0010 reads.
   If Y is chosen, caching is introduced and needs its own approval.
3. **Is the maximum-size measurement a gate?** If one 5 MiB read peaks above about a quarter of
   the instance's memory, should the route wait for a mitigation, or ship and be revisited?
4. **Contracts corrections:** may the contracts pull request of decision 9 be opened alongside
   the route's second pull request, rather than inside it?
5. **Should the README say "the first request can take about a minute"** next to the route, or
   is that detail ADR 0025's alone?
