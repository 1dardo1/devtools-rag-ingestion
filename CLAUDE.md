# CLAUDE.md — devtools-rag-ingestion

You are working on the **ingestion service** of the Devtools RAG system.

## Read first

1. `docs/COLLABORATION.md` — the working agreement. It overrides your defaults.
   Propose before implementing. Never commit to `main`. Every change goes through
   a pull request. Every proposal names a rejected alternative.
2. `docs/ARCHITECTURE.md` — the full system: three repositories, why they are
   split, and the build order.
3. `docs/ROADMAP.md` — the phases this repository must deliver, in order.
4. `docs/adr/` — decisions already made here. System-wide decisions live in
   `devtools-rag-contracts/docs/adr/`.

## What this repository is

The write path. It accepts documents over HTTP, enforces domain rules, persists
raw content in PostgreSQL, and publishes a `DocumentIngested` event through a
transactional outbox.

The corpus is developer documentation for the system's own stack — FastAPI,
Pydantic v2, Qdrant, `uv`, Redis Streams, pytest. See ADR 0005 in the contracts
repository for why. **This service does not care what the documents are about.**
The corpus affects exactly one thing here: the metadata fields carried alongside
each document (`source_library`, `library_version`, `doc_type`, `source_url`).
Nothing else in this repository is corpus-specific, and nothing else should
become so.

It is a hexagonal-architecture service in Python: domain, ports, use cases,
adapters, with the dependency arrow pointing inward.

## What this repository is NOT

- **It knows nothing about AI.** No embeddings, no chunking, no vector store, no
  LLM client. If a proposal mentions any of these, the boundary has been crossed
  and the answer is no.
- It does not read from the retrieval service's store, and does not call it.
- It does not decide how documents are indexed. It records that they exist, and
  the indexing result the retrieval service reports for each (ADR 0032).

## Rules specific to this repository

- The `domain/` package imports nothing external. No FastAPI, no SQLAlchemy, no
  Redis client. If an external type seems necessary, a port is missing.
  `tests/unit/domain/test_the_domain_imports_nothing_external.py` enforces it:
  only the standard library and `rag_ingestion.domain` itself, `TYPE_CHECKING`
  imports included.
- Ports are `typing.Protocol`, not abstract base classes.
- **Ports, use cases and adapters are synchronous.** FastAPI is async-native, so
  `async def` is the reflex; it was examined and rejected in ADR 0007. Endpoints
  are declared `def`. Bridging with `asyncio.run()` inside a request is a defect,
  not a compromise.
- Time is a port. Nothing in the domain calls `datetime.now()`; the instant is
  supplied by a `Clock`, so a test can name the moment it expects.
- The document and its outbox row are written in **the same transaction**. This
  is the single most important invariant in the service. A change that splits
  them is a defect, however clean it looks.
- The relay process is separate from the API process. They do not share a
  lifecycle.
- Domain and use-case tests use in-memory fakes. Integration tests use real
  containers. Do not mock the PostgreSQL driver. The containers are started by
  the tests themselves via `testcontainers`, and any test that starts one is
  marked `@pytest.mark.integration` so the unit suite still runs without a
  Docker daemon. ADR 0011.

## Subagents, skills and hooks

**Standing instruction from Carlos: delegate to subagents whenever it is the
better tool, without waiting to be asked.** This overrides any default that says
to spawn agents only on request. Delegating never skips the supervision loop. A
subagent's output is a draft or a finding, and Carlos still approves every
decision (`docs/COLLABORATION.md` section 3).

Delegate in these situations:

| Situation | Delegate to |
|---|---|
| Any change under `src/`, before proposing a pull request | `boundary-reviewer` |
| A change to `infrastructure/`, `application/`, `main.py`, migrations or SQL | `transaction-reviewer` |
| An approved decision that is expensive to reverse, or an ADR that no longer matches the code | `adr-writer`, through the `new-adr` skill |
| A question whose answer means reading many files where only the conclusion matters | the built-in `Explore` agent |
| Claude Code's own features (hooks, settings, agents, skills) | the built-in `claude-code-guide` agent |
| Two or more independent reviews or searches | several subagents **in one message**, so they run in parallel |

Do **not** delegate a one-file read, a single `grep`, or the implementation of
an approved change. The main agent writes the code, so it stays one coherent
diff that can be explained.

Skills, in `.claude/skills/`: `pre-pr-check` before every pull request,
`new-migration` for any schema change, and `new-adr` for any decision record;
`verification-before-completion` before any claim that something is done, fixed
or green; `systematic-debugging` before proposing a fix for any failure;
`test-driven-development` when implementing an approved change; and
`redis-streams-client` for anything that talks to Redis. Use them without being
asked whenever the situation matches. The last four are adapted from public,
MIT-licensed skills (`obra/superpowers` and `redis/agent-skills`), rewritten for
this repository's rules, and each keeps its licence in a `LICENSE` file beside
its `SKILL.md`. Where one of them and `docs/COLLABORATION.md` disagree, the
collaboration protocol wins.

Hooks, in `.claude/settings.json`, are not optional and must not be worked
around:
- a commit or push on `main` is refused;
- every edited Python file is checked by `ruff`;
- when a turn has changed Python, the agent cannot stop until `ruff`, `mypy`
  and the unit tests are green. It is sent back once; if the failure persists,
  report it to Carlos.

The hook scripts need `bash`, `jq` and `uv` on `PATH`. A hook that cannot run
lets the action through rather than blocking all work. That is why
`tests/unit/test_agent_tooling.py` checks that the wiring points at real
scripts.

## Current phase

**Phase 2 is complete.** Phases 0, 1 and 2 are merged, and Phase 4 is complete
except 4.3.

Done so far:

- **Phase 0.** Scaffold on Python 3.14 with `uv`, `ruff` (23 rule families),
  `mypy --strict` over `src` and `tests`, and `pytest`. CI runs all four on
  every pull request and every push to `main`; `main` is protected by a ruleset
  and the check is required.
- **Phase 1.** The domain: 14 modules, zero external imports. Value objects,
  entities, the ingestion rules, the `DocumentIngested` event, and the four
  ports (`DocumentRepository`, `CollectionRepository`, `EventPublisher`,
  `Clock`).
- **Phase 2.** The three use cases — `IngestDocument`, `CreateCollection`,
  `GetIngestionStatus` — running end to end against in-memory fakes with no
  infrastructure present. `tests/unit/application/test_phase_two_together.py`
  composes all three and is the phase's completion criterion in one file.
- **The schema.** Alembic scaffolding in `src/rag_ingestion/migrations`, and
  revision `0001` creating `collections`, `documents` and `outbox`. Recorded in
  ADR 0012. The first integration tests live alongside it and run against a
  real container.
- **4.1, the PostgreSQL adapter.** `PostgresDocumentRepository` and
  `PostgresCollectionRepository` in `infrastructure/postgres/`, over psycopg 3
  with hand-written SQL. **They take a connection and never commit** — ADR 0013
  says why, and that choice is what leaves 4.2 room to put the outbox row in the
  document's transaction without rewriting anything here.
- **4.2, the outbox.** `PostgresOutboxEventPublisher` writes one row per event
  on the connection it is given — the document's connection — so the two are one
  transaction. **The invariant is proved through the real `IngestDocument`**, not
  through the adapters in isolation: `TestTheDocumentAndItsOutboxRowAreAtomic`.
  ADR 0014 records the payload shape; since ADR 0026 the payload is built from
  the contracts package rather than by hand.
- **4.4, the HTTP layer.** `api/` with five modules: Pydantic schemas, providers
  that raise, the refusal table, four endpoints and `create_app()` (the fourth is
  `GET /outbox/backlog`, ADR 0027). Content
  arrives base64 in JSON; `202` for an accepted document, never `201`. ADR 0015.
  **It ships wired to nothing on purpose** — the web layer and the storage chain
  meet for the first time at 4.5.
- **Logging.** `observability.py`: the standard library's `logging`, one JSON
  object per line on stdout, `extra` nested under `context` so it cannot corrupt
  the envelope. ADR 0016 — which also records that this settles the *mechanism*
  only, and that making the relay's silence legible is a separate decision due
  before 4.3.
- **4.5, the composition root.** `config.py` (Pydantic Settings) and `main.py`:
  `transaction_per_request` is the service's entire transaction boundary, and
  `build()` wires all three adapters onto one per-request connection, configures
  logging and adds the request-id middleware. ADR 0017. The
  commit runs before the response is sent: every provider declares
  `Depends(unit_of_work, scope="function")`. **Phase 4's completion
  criterion is half met and machine-verified** — posting a document over HTTP
  produces the row *and* its outbox row; the Redis half is 4.3.
- **The body-size cap.** `api/body_limit.py`: a pure-ASGI middleware added *last*
  in `build` so it runs *first*, refusing an over-sized request **before reading
  it**. This closes the gap ADR 0015 recorded as "a real gap rather than a
  trade-off" and is written up in ADR 0018. Two numbers now describe sizes and
  they are not the same: `max_document_size_in_bytes` is 5 MiB of *decoded
  content* and is a domain rule; `max_body_bytes` is 7 MiB *on the wire* and is a
  transport rule, larger because base64 expands by a third. Both answer `413`;
  the `code` field is what tells `document_too_large` from `request_too_large`.
- **5.1, the container image.** A two-stage `Dockerfile` on `python:3.14-slim`,
  `uv` only in the build stage and pinned to the version CI pins, non-root user,
  one uvicorn worker, and **no migrations at container start** — replicas would
  race and a failed migration would be a crashloop instead of a visibly failed
  deploy. ADR 0019. **The image is unbuilt: this environment has a Docker client
  with no daemon, so `ROADMAP.md` 5.1's "done when: image builds" is NOT met.**
  **Closed by ADR 0020:** a second CI job, `image`, builds it *and starts it* —
  `docker run` with `DATABASE_URL` pointing at nothing, then polls
  `/openapi.json`, because ADR 0017 opens no connection until a request arrives.
  Building alone would have satisfied the roadmap's wording while leaving the
  likely defects — `PATH`, `CMD`, the non-root user's access to the venv —
  undetected. **The new job is not a required check**; that is the `main`
  ruleset, which lives in the GitHub interface.
- **uvicorn's logs were breaking ADR 0016 before the Dockerfile existed.** It
  configures `uvicorn` and `uvicorn.access` with `propagate: False` and writes
  plain text to **stderr**, so "one JSON object per line on stdout" was false in
  a container — and since nothing else in the service logs yet, the *only* lines
  a deployment emitted were the wrong-format ones. `observability.configure` now
  reclaims those loggers, and the formatter drops uvicorn's `color_message`,
  which duplicates the message with ANSI escapes inside. Verified by running the
  server: nine lines, all JSON on stdout, stderr empty.
- **5.1 is closed, and CI closed it by failing first.** ADR 0020 added an `image`
  job that builds the container and starts it. Its first run was red:
  `OSError: License file does not exist: LICENSE`, because `pyproject.toml` has
  `license = { file = "LICENSE" }` and **hatchling validates that the file
  exists**, while the `Dockerfile` copied `README.md` and not `LICENSE`. ADR 0019
  had reasoned its way to the readme and missed the licence — the same reason
  stated twice in one manifest. **The rule, not the filename: every path
  `pyproject.toml` points at has to be in the image**, because the build backend
  reads the manifest, not the `Dockerfile`.
- **5.2, the compose stack.** `compose.yaml` with `app`, `postgres` and a one-shot
  `migrate` that `app` waits on via `service_completed_successfully`. **That does
  not contradict ADR 0019:** it refused to migrate from the *image's* `CMD` because
  N replicas race and a failed migration becomes a crashloop; Compose starts
  exactly one migrator, to completion, so neither objection reaches it. `redis` and
  the `relay` (`--loop`) were added once the relay existed (2026-12-13), together,
  because a Redis nothing reads from passes its health check while making the
  outbox look drained; CI asserts the backlog is 0 and the stream entry's shape. `POSTGRES_HOST_AUTH_METHOD=trust`
  with the ports bound to `127.0.0.1`: no secret in the repository because there is
  no secret. A third CI job asserts `docker compose up --wait` and then posts a
  document through the stack, which is what proves `migrate` ran. ADR 0021.
- **`docker compose up --wait` treats a service with no health check as ready when
  its container is merely running**, which is before uvicorn has bound the port. So
  `app` has a health check, probing with `python3` because the image has no `curl`.
  It uses `/openapi.json` for want of a health endpoint — a real gap, and adding
  one is an API change.
- **6.3, secrets via the environment.** `.env.example` plus three guards in
  `tests/unit/test_no_secret_is_committed.py`. **No placeholder allowance**, on
  purpose: the repository contains no credential-shaped string at all, because a
  guard that excuses `PASSWORD` is a guard that can be talked into excusing the
  real thing. It found one on its first run — `config.py`'s `database_url`
  description illustrated the shape with a literal password — and
  `test_the_guard_can_actually_see_a_secret` found a bug in the guard itself:
  **`\b` does not match inside `POSTGRES_PASSWORD`**, because `_` is a word
  character, so the assignment pattern matched nothing. ADR 0022.
- **7.3, the README.** Rewritten around what a reader needs in the order they need
  it, with **three `curl` commands that were run against a real server** rather
  than composed from memory — `201`, `202`, `200`, plus three refusals checked the
  same way. Running them found an error a name-based guard never could:
  `ingested_at` is `…T08:17:34.105557Z`, not `+00:00`. A sixth guard,
  `tests/unit/test_the_readme_describes_the_real_api.py`, holds routes, field names
  and refusal codes **in both directions** — deleting the section fails it too. It
  also found three stale claims the old README carried: adapters that do not exist
  (the relay and the Redis publisher), "the five commands CI runs" when CI has
  three jobs, and a link to the contracts repo that only resolved with both clones
  side by side. ADR 0023.
- **6.2, coverage.** `coverage.py` directly, not `pytest-cov` — the plugin is a
  wrapper and a second dependency. CI's test step *is* `coverage run -m pytest`,
  so the whole suite is measured once, integration tests included; the table goes
  to the run's summary page, then `coverage report` enforces `fail_under = 99`,
  with branch coverage on. **99 is what CI measured for the whole suite (99.86%),
  rounded down** — always down, because the report rounds and `fail_under`
  compares the exact value. **One branch stays uncovered on purpose**: the
  last `isinstance` in `error_handling._handle_refusal` cannot be false, and
  neither a test of the private handler nor a `pragma` is the answer. **Without Docker a local report fails the floor** — the unit suite alone
  is ~93% — so pass `--fail-under=0` there; only CI's number is binding. No
  Codecov: it needs a token, and the first secret belongs to 7.2. ADR 0024.
- **This container's Python is 3.14.0rc2, and Pydantic cannot import on it** —
  five test modules fail at collection with `_eval_type() got an unexpected keyword
  argument 'prefer_fwd_module'`. CI is unaffected. Locally, `uvx uv@0.12.10 python
  install 3.14` fetches a final release that the container's older `uv` does not
  know about. **A full relock, with either `uv`, drops `greenlet` wheels SQLAlchemy
  never requests on s390x and riscv64** — an unrelated diff in any pull request
  that touches the lockfile. Measured with 0.11.32 (this container's) and 0.12.10
  (CI's); both do it. So add only the lines the change needs and check with
  `uv sync --locked`.
- Thirty-three ADRs, in `docs/adr/`. 580 tests — 462 unit, 118 integration (counted with
  `uv run pytest --collect-only -q`, and `-m integration` / `-m "not integration"`
  for the split; they collected without error on Python 3.14.6).

**7.2 is done, and the gate is passed (2026-11-21).** The service runs at
**https://devtools-rag-ingestion.onrender.com** — Render's free web service for
the API, Neon's free PostgreSQL 16, both in Frankfurt (ADR 0025). The README's
three requests were run against it and answered `201`, `202` and `200`, and CI on
`main` is green. Three things the deployment settled:

- **Render accepted `render.yaml` unchanged**, so the `free` and `frankfurt` slugs
  ADR 0025 could not verify were valid.
- **`DATABASE_URL` is Neon's direct URL**, which carries `sslmode=require` and
  `channel_binding=require`; `psycopg[binary]` handles both. It lives in Render's
  dashboard and the `production` Environment's secret, never in the repository.
- **The schema got there through the `Migrate` workflow**, run by hand from
  `main`: `alembic current` after it reads `0001 (head)`.

The public database holds one test collection, `fastapi-docs`, and three test
documents from those requests and from checking the deployed contract.

**The indexing-result consumer runs on the relay's schedule** (ADR 0032):
`python -m rag_ingestion.indexing_consumer --once` applies retrieval's reports from
`documents.indexing`, as the second step of the relay workflow. Retrieval publishes no
report yet, so every document still stays `pending`.

**The outbox payload now comes from the contracts package (ADR 0026).**
`_as_payload` builds `rag_contracts.events.DocumentIngested` and writes it, so an
event the contract refuses rolls the document back with it. Things this settled,
and what is still open:

- **`devtools-rag-contracts` is a Git dependency pinned in `[tool.uv.sources]`.**
  It is pinned **by tag**, `v0.4.0`, which is what contracts ADR 0008 asks for.
  Never pin `v0.2.0`: it has no `py.typed`, and `mypy --strict` refuses the import.
  To move to a newer release, change the tag and add only the new package's lines
  to `uv.lock`, as the `uv` note above says.
- **The Dockerfile build stage installs `git`**, because `uv` needs it for a Git
  dependency and the slim image has none. It is in the build stage only. **That
  build has not been run locally** (no Docker daemon): CI's `image` job proves it.
- **The contract must never be stricter than the domain.** Review found it
  refusing three `source_url` values the domain accepts (an upper-case scheme,
  whitespace, a tab), which would have been a permanent 500. The contract was
  loosened, and `test_a_source_url_the_domain_accepts_reaches_the_payload_unchanged`
  and `test_an_event_the_contract_refuses_loses_the_document_too` hold it. The
  `DocType` enum and the contract's pattern are also two definitions of one rule,
  tied together only by `test_every_doc_type_the_domain_has_passes_the_contract`.
- **`uv.lock` was patched by hand for this**, adding only the new package's lines,
  for the reason in the `uv` note above. `uv sync --locked` accepts the file.
- **Integration tests can be run without Docker** when a PostgreSQL 16 is
  installed: start one as a non-root user, and replace
  `testcontainers.community.postgres.PostgresContainer` with a stub through a
  `-p` pytest plugin. 356 tests passed that way. CI still decides.

**ADR 0027 decided where the relay runs and how its silence is read.** The relay
is a command, `python -m rag_ingestion.relay`, with `--once` (drain the outbox and
exit) and `--loop`. `--once` runs from a **scheduled GitHub Actions workflow every
15 minutes**, because Render's free plan has no background process; `--loop` is for
the compose stack and a future always-on host. **Redis is Upstash's free plan**,
Redis Cloud's the fallback. Its silence is read three ways: `GET /outbox/backlog`
(`unpublished` and `oldest_unpublished_age_seconds`), one JSON log line per run
with the same numbers, and a `--once` run that exits non-zero when the oldest
unpublished row is older than a threshold. The costs are in the ADR: latency of at
most 15 minutes plus GitHub's delays, GitHub's schedule is not a promise and is disabled after 60 days
without repository activity, and **if GitHub stops running the workflow nothing
fails** — only the endpoint shows it.

**Next, in order:** (1) **The Upstash test is done** (2026-12-12 and 13, ADRs 0027, 0029 and 0030 corrected): persistence, streams and trimming pass, the free plan is 250 MB with no replication and deletes a database idle for about 30 days. **The relay's own client over `rediss://` passed on 2026-12-29** for `XADD`; `XGROUP CREATE`, `XREADGROUP` and `XACK` were run only in Upstash's console (ADR 0030); (2) the **workflow** `.github/workflows/relay.yml`, **approved 2026-12-13**
(`docs/proposals/relay-workflow.md`, `docs/runbooks/relay-workflow.md`). **The first manual run succeeded on 2026-12-29** (GitHub Actions run 52477764288: `outcome` ok, `published` 3, `unpublished` 0, 2.6 s), and **Carlos approved the schedule the same day: every 15 minutes** (`3-59/15 * * * *`), not 5, because of Neon's 100 free compute hours (ADR 0027). Failed-workflow emails are enabled (no failure has yet been seen to arrive) and Neon's limit is checked. **Redis and the relay in `compose.yaml` are approved (2026-12-13) and built in a pull request** (`docs/proposals/compose-relay.md`, ADR 0021 corrected); (3) the content route
(`docs/proposals/content-route.md`, ingestion's side of contracts ADR 0010, which is
decided), **approved 2026-12-29 and built**: the port, the use case, the adapter and the
route (`GET /documents/{document_id}/content`); the corrections to the contracts
repository's snapshots (its decision 9) are pending; the indexing-result consumer
(`docs/proposals/indexing-result-consumer.md`, ingestion's side of contracts ADRs 0011
and 0012), **approved 2026-12-29 and built** (ADR 0032): the `DocumentStatusRecorder`
port, `RecordIndexingResult`, the PostgreSQL and Redis adapters, the command and its step
in the relay workflow; retrieval publishes no report yet; (4) the outbox retention command (below), to be written up as an ADR
first. **Done:** the `GET /outbox/backlog` endpoint, the relay proposal and ADRs 0028 to
0030, and the relay's whole implementation up to the command: the core, the PostgreSQL
adapter, the Redis adapter and the command are merged (#60, #62, #66, #67). The retrieval
repository **may now be created**; it exists, empty, and needs its own toolchain scaffold
first.

**The scanner revisit ADR 0022 asked for has happened: deferred again.** The only
credential is a PostgreSQL URL with a password, which the existing guard matches.
The new trigger is the first credential of a shape the guard does not know.

**Known costs, all in ADR 0025:** two cold starts in a row (Render sleeps after 15
idle minutes, Neon after 5); writes need `X-API-Key` only once `WRITE_API_KEY` is set
on the service (ADR 0033), and until then anyone can post, bounded by Neon's 0.5 GB; a health check that cannot see a wrong `DATABASE_URL`; and
the relay at 4.3 will not fit Render's free plan, which ADR 0027 answers with a
scheduled command.

**4.3, the relay, is unblocked and decided, and it runs from the scheduled
workflow.** `EXT3 --> U43` is satisfied, and the decisions ADR 0016 and ADR 0025
left open are made (ADR 0027).
The relay's proposal, `docs/proposals/relay-internals.md`, and ADRs 0028 to 0030 are
merged: **publish then mark each batch inside one locked transaction, with
`FOR UPDATE SKIP LOCKED` and batches of 100** (0028); **the stream bounded by
`MAXLEN ~ 100000`** (0029); **`redis-py` as the synchronous client** (0030). **Merged
so far:** the domain value `OutboxRow`, the ports `Outbox` and `EventBroker`, the
use case `RelayOutbox` (claim, publish with retries after 1, 2 and 4 seconds, then
mark with the `Clock`'s instant; it never commits, the caller does) and
`PostgresOutbox` (`FOR UPDATE SKIP LOCKED`, no migration) and the Redis
adapter, `RedisEventBroker` (`XADD` with `MAXLEN ~ 100000`, an entry of two fields,
`event_type` and `payload`, on the contracts' `STREAM_NAME` = `documents.events`;
2 s connect and 5 s read timeouts; no client retries). **Merged (#67):** the command,
`python -m rag_ingestion.relay --once | --loop` (`relay.py`): it owns commit and
rollback per batch on a non-autocommit connection, logs one JSON line per run
(`published`, `batches`, `unpublished`, `oldest_unpublished_age_seconds`,
`duration_seconds`, `outcome`; a failure adds the exception's class and never its
text), and exits 0 ok, 1 relay failed, 2 bad configuration, 3 alarm
(`--alarm-after-minutes`, default 30, `--once` only). `REDIS_URL` (a `SecretStr`)
and `RELAY_BATCH_SIZE` are settings; there is no stream-name setting. Redis and the relay
are in `compose.yaml` (ADR 0021), which CI proves. The workflow runs it against the
deployed database every 15 minutes (ADR 0027). **Phase 5 (containers) is done** and so is the gate.

**Settled by the implementation:** `published_at` takes its instant from the
`Clock` port (ADR 0009; ADR 0012 rejected a `DEFAULT now()`), and the use case owns
the unit of work while the caller owns commit and rollback. ADR 0028 now says so.

**Two points the ADRs still leave open, none decided here:**

1. **The alarm threshold** is the command's `--alarm-after-minutes`, default 30
   (Carlos, 2026-12-12); the workflow pull request may pass another value.
2. **The `outbox` table is never trimmed.** ADR 0029 bounds the Redis stream only;
   rows in PostgreSQL, marked or not, accumulate. **Carlos accepted in principle
   (2026-12-12): delete published rows older than 30 days, with a separate command**
   (`docs/proposals/outbox-retention.md`, its decisions 1 and 2). Nothing else in that
   proposal is accepted (batch size, the port and use case, the log line, how and when
   the command runs), and it is still to be written up as an ADR before any code.

**`!cancelled()` belongs in `checks` and not in `image`.** In `checks` the steps
are independent checks and one run should report every failure. In `image` they are
a sequence, and copying the condition there made a failed build run `docker run`
against a nonexistent image and then poll for thirty seconds, burying the real
error. ADR 0020.

**Four guards now hold rules that used to rely on review.** Two in
`tests/unit/api/test_routes.py`: `test_every_endpoint_is_synchronous` fails if
any endpoint is declared `async def` (ADR 0007), and
`test_the_application_ships_unwired` fails if 4.4 starts satisfying its own
dependencies. Two more for the cap:
`test_the_body_cap_cannot_refuse_a_document_the_domain_accepts` fails if the wire
cap is ever set where it would shadow the domain rule, and
`test_the_cap_is_the_outermost_middleware` fails if anything is added after it in
`build`. **`add_middleware` inserts at the *front* of `user_middleware`** and the
stack wraps that list in reverse, so the last middleware added is the first to
run — verified in Starlette 1.6.0's source after an earlier version of that test
asserted the opposite index and failed.

**The composition root is `main.py`, and ADR 0017 records what it had to get
right.** Two traps worth carrying forward:

1. **Every domain refusal is raised before the first write.** So a test that
   posts a duplicate and checks nothing was stored does **not** exercise the
   rollback — an earlier version of 4.5's tests claimed it did and was wrong.
   Reaching the rollback means driving the generator
   `transaction_per_request` returns, which is why it is module-level.
2. **`DATABASE_URL` holds a plain libpq URL.** `psycopg.connect` rejects
   SQLAlchemy's `postgresql+psycopg://` form outright, so `env.py` adds that
   prefix itself. One variable, one canonical shape.

**How Phase 4 reaches PostgreSQL is settled:** psycopg 3 with hand-written SQL,
migrated by Alembic running `op.execute` with no declared models. ADR 0010
records it, including why the SQLAlchemy ORM was rejected on evidence — it
cannot map these entities, because `slots=True` breaks the identity map's weak
references at runtime rather than at declaration. **The schema those migrations
create is ADR 0012**, which is the document to read before writing a line of the
adapter: it says what every constraint restates and, more usefully, what the
schema deliberately does not enforce.

**Logging is settled — the mechanism, at least.** The standard library's
`logging`, JSON on stdout, ADR 0016. Never an f-string in a logging call:
`ruff`'s G004 forbids it so that formatting is deferred to the formatter, and
structured fields go in `extra`, where they land under `context`.

**The half ADR 0016 split out is decided, not built.** A crashed relay and an idle
relay both write nothing, so ADR 0027 reads the silence as the age of the oldest
unpublished outbox row, through `GET /outbox/backlog`, a log line per run and a
failing `--once` run. **The measure now exists but is not exposed:** `UnpublishedEvents`
(a count and the oldest `occurred_at`), the port `EventBacklog`, the use case
`GetEventBacklog` (which turns the instant into whole seconds with the `Clock`,
never negative, `None` when nothing waits) and `PostgresEventBacklog`, **now
served at `GET /outbox/backlog`** (always `200`, a measurement and not a health
check, so Render's probe stays on `/openapi.json`). The relay's log line and its
exit status are in the command now (merged, #67). **On the deployed service the
scheduled relay marks events as sent (first manual run 2026-12-29).**

**The transaction boundary is the caller's, everywhere.** No adapter commits.
If a repository or publisher calls `commit()`, the invariant above is gone and
the test that proves it is `TestTheTransactionBelongsToTheCaller`. ADR 0013.

**Migrations are run, not written from memory.** `alembic revision
--autogenerate` does not work here and never will — ADR 0010 declined declared
models, so there is no metadata to diff. Write the SQL by hand, then prove it:
upgrade, probe each constraint with a row that violates it, downgrade, upgrade
again.

**Keep this section current.** It is the first thing a new session reads, and a
stale one sends the work in the wrong direction.

## The gate

This service must be **deployed with a public URL and green CI** before the
retrieval repository is created. If progress stalls, the correct response is to
finish this service, not to start the next one.

**The gate is passed (2026-11-21).** Green CI is done (`ROADMAP.md` 0.2) and the
public URL answers (7.2). The retrieval repository may be created.
