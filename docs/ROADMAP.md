# Roadmap — devtools-rag-ingestion

Phases run in order. Each leaves the repository in a working, committable state.

**Status on 2026-12-30: phases 0 to 7 are done and the gate is passed.** Phase 13 has
not started. Work done after the gate is listed under
[After the gate](#after-the-gate), and what is still open in
[`OPEN-DECISIONS.md`](../OPEN-DECISIONS.md).

## Phase 0 — Environment

| # | Unit | Done when |
|---|------|-----------|
| 0.1 | Scaffold: `src/` layout, `uv`, `ruff`, strict `mypy`, `pytest` | Lint, type check and one trivial test pass |
| 0.2 | CI: lint, format, types and tests on every change | Badge green on `main` |

**Why first:** strict typing enforced from commit one. Adding it later means
fixing hundreds of errors at once.

**0.2 was numbered 7.1 in the original plan, and that was a mistake.** Running
the checks needs nothing but the checks, so it belongs beside the scaffold that
configures them rather than eight phases away. Configuring a tool and never
running it automatically is a policy without a mechanism: seventeen pull
requests merged with every check self-certified by their author. See ADR 0008.
The Phase 7 slot is left empty rather than renumbered, so existing references
to 7.2, 7.3 and 7.4 keep pointing at the same units.

## Phase 1 — Domain

| # | Unit | Done when |
|---|------|-----------|
| 1.1 | Value objects `DocumentId`, `ContentHash`, `Metadata` | Invalid values cannot be constructed |
| 1.1b | `Metadata` fields: `source_library`, `library_version`, `doc_type`, `source_url` | Required fields enforced at construction |
| 1.2 | Entities `Document`, `Collection` | Tests pass |
| 1.3 | Rules: content-hash deduplication, state machine, size and count limits | Each rule has a test |
| 1.4 | Domain event `DocumentIngested` | Shape agreed before Phase 3 |
| 1.5 | Ports `DocumentRepository`, `EventPublisher` | Defined as `Protocol` |

**Phase complete when:** the `domain/` package has zero external imports.

**Why this order:** a `Document` holds a `DocumentId` and a `ContentHash`, so the
value objects come before the entities that contain them.

**Why here:** cheapest layer to change and the one every other layer depends on.

## Phase 2 — Use cases

| # | Unit | Done when |
|---|------|-----------|
| 2.1 | `IngestDocument` | Runs against in-memory fakes |
| 2.2 | `CreateCollection` | Runs against in-memory fakes |
| 2.3 | `GetIngestionStatus` | Runs against in-memory fakes |

**Phase complete when:** all three run end to end with no infrastructure present.

**Why before infrastructure:** proves the ports are the right shape before
committing to any specific technology.

> **Phase 3 happens in `devtools-rag-contracts`**, and is done: this service pins its
> `v0.4.0` (ADR 0026).

## Phase 4 — Infrastructure

| # | Unit | Done when |
|---|------|-----------|
| 4.1 | PostgreSQL adapter | Integration test against a real container |
| 4.2 | **Outbox table with transactional write** | Document and event committed atomically |
| 4.3 | **Relay process: outbox to Redis Streams** | Unpublished rows are published and marked sent |
| 4.4 | FastAPI HTTP layer, OpenAPI generated | Endpoints documented automatically |
| 4.5 | Composition root | Dependencies wired in one place |

**Phase complete when:** posting a document over HTTP produces a row in Postgres
and a message in Redis, verifiable by hand.

> **Met.** CI posts a document over HTTP and asserts its row and its entry on the stream
> (ADR 0021). On the deployed service the relay is a scheduled command (ADR 0027).

**The outbox is the deliverable, not the plumbing.** It is the most defensible
piece of engineering in this service.

## Phase 5 — Containerization

| # | Unit | Done when |
|---|------|-----------|
| 5.1 | Multi-stage `Dockerfile` | Image builds |
| 5.2 | `docker compose`: app, relay, Postgres, Redis | `docker compose up` works from a clean machine |

> **5.2 is done.** `compose.yaml` runs `app`, `postgres`, `redis`, a one-shot
> `migrate` and the `relay` in `--loop` mode; CI asserts that `docker compose up`
> works on a machine that has never seen this repository, that a document posted
> through the stack is published to the `documents.events` stream and leaves nothing
> unpublished, and that the entry has the contract's shape. Redis and the relay
> arrived together because a Redis nothing reads from would pass its health check
> while making the outbox look drained. See ADR 0021.

## Phase 6 — Quality

| # | Unit | Done when |
|---|------|-----------|
| 6.1 | Integration tests with real containers | Suite green |
| 6.2 | Coverage measurement | Reported in CI |
| 6.3 | Secret management via environment | No secret in the repository, `.env.example` present |

## Phase 7 — Deployment 🚩

| # | Unit | Done when |
|---|------|-----------|
| 7.2 | Public deployment | A public URL accepts documents |
| 7.3 | English README with architecture rationale | Readable by someone who has never seen the repo |
| 7.4 | ADRs committed | Every non-obvious decision recorded |

> **7.2 is done (2026-11-21).** `https://devtools-rag-ingestion.onrender.com`
> answered the README's three requests with `201`, `202` and `200`, and CI on
> `main` is green. See ADR 0025.

> **7.1 moved to Phase 0 as 0.2** and is done. The slot is left empty on
> purpose; see the note there.

> **HARD GATE.** The retrieval repository is not created until this phase is
> complete. **Passed on 2026-11-21.**

## After the gate

Work the original roadmap did not name, all of it built.

| Unit | Recorded in |
|---|---|
| `GET /outbox/backlog`: how long the oldest event has waited | ADR 0027 |
| `GET /documents/{document_id}/content`: the bytes, for retrieval to read | contracts ADR 0010 |
| The indexing consumer: retrieval's reports become a document's status | ADR 0032, contracts ADRs 0011 and 0012 |
| The daily watchdog, its Redis keep-alive and the Cloudflare trigger of the relay | ADR 0027, `docs/runbooks/watchdog.md` |
| A key for every write | ADR 0033 |
| A command that deletes outbox rows sent more than 30 days ago, not scheduled | ADR 0031 |

## Later

Phase 13 — security hardening: rate limiting, input validation, secret audit.
