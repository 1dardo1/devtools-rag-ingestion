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

**Phases 0 to 7 are done, and the service is in use.** Checked on 2026-12-30:

- **It is public** at https://devtools-rag-ingestion.onrender.com: Render for the API,
  Neon for PostgreSQL (ADR 0025). Creating anything needs `X-API-Key` (ADR 0033);
  reading is public.
- **It publishes and it consumes.** `.github/workflows/relay.yml` runs two commands in
  one job: the relay, which sends the outbox to `documents.events` (ADRs 0027 to 0030),
  then the indexing consumer, which turns retrieval's reports on `documents.indexing`
  into document status (ADR 0032). A Cloudflare Worker starts it every 30 minutes
  (`tools/cloudflare-relay-trigger`, pasted by hand into Cloudflare), because GitHub
  drops most scheduled runs. After a load, run it by hand. The same Worker's code can
  also start retrieval's `Consumer`, once Carlos sets it up (relay runbook, section 5).
- **The whole path has run.** 39 documentation pages were published, indexed by
  retrieval and recorded here as `indexed`.
- **A daily watchdog** opens an issue when something needs a person
  (`docs/runbooks/watchdog.md`).
- **`devtools-rag-contracts` is pinned by tag, `v0.4.0`.** Never `v0.2.0`: it has no
  `py.typed`, and `mypy --strict` refuses the import.

**What is next is in `OPEN-DECISIONS.md`.** The outbox cleanup (ADR 0031) is built, and
nothing runs it: scheduling it is Carlos's decision. Phase 13, security hardening, has
not started.

What each unit decided is in `docs/adr/`; how it got there is in `git log`. Do not
repeat either here, and do not write test or ADR counts: they go stale.

### Rules the code cannot show at a glance

- **No adapter commits.** The transaction belongs to the caller: `transaction_per_request`
  in `main.py`, or the command (ADRs 0013, 0017, 0028, 0032). The tests are named
  `TestTheTransactionBelongsToTheCaller`.
- **Both commands act, commit, and only then let go.** The relay publishes, marks and
  commits a batch; the consumer applies, commits and then acknowledges. A repeat is
  normal, a loss is not.
- **Every provider in `main.py` declares `Depends(unit_of_work, scope="function")`.**
  Without the scope, FastAPI commits after the response has been sent (ADR 0017).
- **The contract must never be stricter than the domain.** An event the contract refuses
  rolls the document back and answers `500` (ADR 0026).
- **The body cap and the document limit are different rules.** 7 MiB on the wire
  (`max_body_bytes`), 5 MiB decoded in the domain, both `413`, told apart by `code`
  (ADR 0018).
- **Never log a client library's error text.** It can name a host or hold a credential;
  log the class (ADR 0016). No f-strings in logging calls; fields go in `extra`.
- **The container never migrates at start** (ADR 0019). In production a person runs the
  `Migrate` workflow, from `main`.
- **Migrations are written by hand and proved**: upgrade, break each constraint with a
  row, downgrade, upgrade. `alembic revision --autogenerate` cannot work here, because
  there are no declared models (ADR 0010).

### Traps

- **Python 3.14.0rc2 cannot import Pydantic**: collection fails with `prefer_fwd_module`.
  Run `uvx uv@0.12.10 python install 3.14`, then `uvx uv@0.12.10 sync --locked
  --all-groups`.
- **A full relock drops `greenlet` wheels** for s390x and riscv64. Add only the lines the
  change needs to `uv.lock`, and check with `uv sync --locked`.
- **Integration tests without Docker**: start PostgreSQL 16 (as a non-root user) and
  Redis, and load a pytest plugin with `-p` that replaces
  `testcontainers.community.postgres.PostgresContainer` and
  `testcontainers.redis.RedisContainer` with stubs pointing at them. CI still decides.
- **Coverage fails its floor without Docker.** Pass `--fail-under=0` locally. One branch
  in `error_handling._handle_refusal` is uncovered on purpose (ADR 0024).
- **`DATABASE_URL` is a plain libpq URL.** `psycopg.connect` rejects
  `postgresql+psycopg://`; `migrations/env.py` adds that prefix itself.
- **Every domain refusal is raised before the first write**, so a refused request never
  exercises the rollback. To test it, drive the generator `transaction_per_request`
  returns.
- **`add_middleware` inserts at the front**, so the last one added runs first. The body
  cap has to be added last.
- **Every path `pyproject.toml` names must be in the image**, or hatchling fails the
  build (`LICENSE` was one). The build stage needs `git` for the contracts package.
- **`!cancelled()` belongs in CI's `checks` job, not in `image`**, whose steps are a
  sequence (ADR 0020).
- **`docker compose up --wait` takes a service with no health check as ready** as soon as
  its container runs.
- **The secret guard makes no exception for placeholders.** Write no URL with a password,
  not even as an example. In its patterns, `\b` does not match inside
  `POSTGRES_PASSWORD`, because `_` is a word character.
- **An entry the consumer cannot decode turns every relay run red** until a person deals
  with it (`docs/runbooks/relay-workflow.md`).

**Keep this section current, and short.** It is the first thing a new session reads, and
a stale one sends the work in the wrong direction.

## The gate

This service had to be deployed with a public URL and green CI before the retrieval
repository was created. **It passed on 2026-11-21**, and retrieval is now deployed too.
