# Proposal: Redis and the relay in the compose stack

- **Status:** **Built** (ADR 0021). Accepted, 2026-12-13. It changes `compose.yaml` and CI, and adds a
  service that holds a connection string, so `COLLABORATION.md` section 4 required
  Carlos's approval. His answers to the questions below:
  1. image `redis:7`;
  2. relay restart policy `unless-stopped`;
  3. interval left at the command's default of 30 seconds, no override in compose;
  4. the assertion is `GET /outbox/backlog` showing `unpublished` 0, plus
     `XLEN documents.events` and a check of the entry's shape (`event_type` and
     `payload`), asserting the outcome and not container health;
  5. Redis has a `redis-data` volume;
  6. one pull request: `compose.yaml`, the CI job, the README and the correction in
     place of ADR 0021 (revised 2026-12-13);
  7. independent of the scheduled workflow, as proposed.
- **Scope:** two new services in `compose.yaml` (`redis` and `relay`), the new
  assertions in the CI job `compose`, and the README and ADR text that describe
  the stack. It is the half of `ROADMAP.md` 5.2 that ADR 0021 left out "until the
  change that can actually test it", and the relay now exists (#60, #62, #66, #67).
- **Nothing here is code.** The command, the adapters and the schema are untouched.
  Once approved, it becomes one pull request.

## What is being built

`docker compose up --wait` starts, besides `postgres`, `migrate` and `app`, a
`redis` and a `relay` running `python -m rag_ingestion.relay --loop`. A document
posted to `app` ends up as an entry on the `documents.events` stream, and the CI
job proves it by reading the stream, not by looking at containers.

This is for a developer's machine and for CI, as `compose.yaml` says of itself. It
is **not** the deployment: production's relay is the scheduled workflow
(`docs/proposals/relay-workflow.md`, ADR 0027), and nothing here is a template for
it.

## The trap ADR 0021 named, and how this design answers it

ADR 0021 left Redis out because **a Redis nothing reads from passes its health
check while making the outbox look drained**: both are up, and rows pile up in
`outbox` with the one piece that would say so missing. The rule that follows, and
that every decision below serves:

> Redis and the relay arrive together, and the CI job asserts the *consequence*, an
> entry on the stream and a row marked published, not that either container is
> healthy.

A health check on `redis` says only that Redis answers `PING`. It is necessary so
that `relay` does not start against a server that is not listening, and it proves
nothing about the pipeline. The assertion in decision 6 is what proves it.

## Decisions

### 1. The Redis image: `redis:7`, pinned as the tests pin it (needs approval)

`tests/integration/conftest.py` starts `redis:7` for the integration tests. The
compose service uses the same tag, so the stack and the tests are one Redis, for
ADR 0011's reason: behaviour that depends on when something was started cannot be
reasoned about, and `latest` moves.

**Rejected: `redis:latest`.** It moves.

**Rejected: a full digest or a patch tag.** Stricter than anything else in the file
(`postgres:16` is a major tag), and a digest is a value nobody can tell from a
secret at a glance. The consistent choice is the major tag. **Unverified here:**
that `redis:7` still resolves on Docker Hub when the pull request is written; the
pull request must show it pulled.

**Rejected: Valkey or another Redis-compatible server.** Upstash, the deployment's
broker, is the thing to be close to, and neither ADR 0027 nor ADR 0030 evaluated a
substitute.

### 2. Redis's health check and persistence (needs approval)

```yaml
redis:
  image: redis:7
  healthcheck:
    test: ["CMD", "redis-cli", "ping"]
    interval: 1s
    timeout: 3s
    retries: 30
  ports:
    - "127.0.0.1:6379:6379"
  volumes:
    - redis-data:/data
```

- **The check is `redis-cli ping`**, which is in the image, so no package is added
  for a probe (the reason `app` probes with `python3`). The numbers copy
  `postgres`'s and `app`'s, whose reasoning ADR 0021 gives.
- **The port is bound to `127.0.0.1`, as PostgreSQL's is**, for the same reason: a
  bare `6379:6379` publishes a password-less server to every interface and edits
  the firewall to do it. It is published at all so a developer can run
  `redis-cli XLEN documents.events`; without a published port that inspection needs
  `docker compose exec`.
- **A named volume `redis-data` on `/data`**, so a restart keeps the stream, as
  `postgres-data` keeps the database. The image's default is a snapshot on disk
  under `/data`, which is enough for a development stream. **It is weaker than
  Upstash's persistence** (ADR 0027), and nothing here claims to model it.
  `docker compose down --volumes` discards it, which is what the CI job and the
  README already tell a developer to run.

**Rejected: no volume.** Every restart would be a fresh stream while `outbox` rows
stay marked published, which is a state no real deployment is ever in, and it makes
the relay look broken for a reason that has nothing to do with it.

**Rejected: `appendonly yes`.** More durable, and a decision about durability the
file has no use for. A development stream is not the event store.

### 3. No password on Redis, and why that is not a secret in the file (needs approval)

Redis here has no password, bound to loopback, exactly as PostgreSQL uses
`POSTGRES_HOST_AUTH_METHOD: trust` (ADR 0021). The relay's URL in the compose file
is `redis://redis:6379/0`: **no user, no password**. ADR 0022's guard in
`tests/unit/test_no_secret_is_committed.py` matches a Redis URL with a user and a password before the host, so the
file passes it by having nothing to match, and **no allowance is added to the
guard**: ADR 0022 refuses placeholder exceptions, and this change needs none.

`.env.example` already shows `REDIS_URL=redis://localhost:6379/0` for the same
reason. The hosted Upstash URL carries a password and never appears in this
repository.

**Rejected: `requirepass` with a development password in the file.** It is a
secret-shaped string in version control, the thing ADR 0022 exists to prevent, and
it protects nothing a loopback bind does not.

**Rejected: taking the password from a `.env` file.** `docker compose up` alone
would fail until someone copied the example, which fails the criterion ADR 0021
set for the stack.

**Consequence:** the stack cannot be pointed at a hosted Redis with TLS and a
password by editing it. That is deliberate. A developer who wants to test against
Upstash runs the relay from their shell with `REDIS_URL` in their own `.env`.

### 4. The `relay` service: same image, `--loop`, waits for both stores (needs approval)

```yaml
relay:
  build: .
  command: ["python", "-m", "rag_ingestion.relay", "--loop"]
  environment:
    DATABASE_URL: postgresql://postgres@postgres:5432/ingestion
    REDIS_URL: redis://redis:6379/0
    LOG_LEVEL: INFO
  depends_on:
    migrate:
      condition: service_completed_successfully
    redis:
      condition: service_healthy
  restart: unless-stopped
```

- **The same image as `app` and `migrate`**, built from the same `Dockerfile`, so
  the code that writes the outbox and the code that drains it are one commit. The
  image's `CMD` is uvicorn; the compose `command` overrides it, which also leaves
  the image's behaviour untouched (ADR 0019).
  **Verified from the `Dockerfile`:** `/app/.venv/bin` is on `PATH`, so
  `python -m rag_ingestion.relay` resolves. **Unverified:** that the module
  starts in the image; the CI job is what proves it.
- **`depends_on` `migrate` completed**, because the relay reads `outbox` and a
  relay that starts before the schema exists fails its first run. It does not wait
  for `app`: the two processes share no lifecycle (`CLAUDE.md`), and a stack where
  the relay needed the API up would say otherwise.
- **`restart: unless-stopped`**, unlike `migrate`'s `"no"`. `--loop` logs a failed
  run and goes on (ADR 0027), so a restart is for a process that died, not for a
  Redis blip. The cost is a crashloop if the relay exits at start (bad
  configuration exits 2); `docker compose logs relay` shows the JSON line that
  says which setting. **The alternative `restart: "no"` was considered**: it makes
  a dead relay visible as an exited container. It is a question below.
- **No health check on `relay`**, and that is on purpose. It has no port, and a
  check such as "the process exists" is exactly the false comfort the trap is about.
  Without one, `docker compose up --wait` treats it as ready when it is running,
  **which is why decision 6 does not rely on `--wait` for it.**
- **`--interval-seconds` is left at the command's default, 30.** A shorter interval
  would make the CI assertion faster; it is a flag the pull request could pass for
  CI only, and the question is whether the stack should differ from what a
  developer runs (question 3).
- **`--loop`, not `--once`.** ADR 0027 assigns `--loop` to the compose stack. Each
  run opens its own connections, so a Redis restart does not outlive an interval.

**Rejected: a one-shot `relay` run by the developer by hand.** It would work and
would leave `docker compose up` producing a pipeline whose last stage is a
reminder.

**Rejected: running the relay inside `app`.** `CLAUDE.md` forbids sharing the
lifecycle, and ADR 0027 already rejected it for production.

### 5. The relay's alarm is not used here (not a decision; stated)

`--alarm-after-minutes` applies to `--once` only, and `--loop` never alarms
(`relay.py`). The compose relay's silence is read from its log line and from
`GET /outbox/backlog`, whose age is in every line. Nothing in the stack turns a
stuck relay red, which is acceptable for a developer's machine and is the reason
decision 6 asserts progress positively.

### 6. What the CI `compose` job asserts about the relay (needs approval)

The job today starts the stack with `--wait`, posts a collection and a document,
and prints the logs. It would gain one step after the post, and the existing steps
stay as they are:

1. **Wait for the entry.** Poll, rather than sleep a fixed time (the same reasoning
   as the `image` job), for the stream's length, with a deadline sized to a few
   multiples of the relay's interval:

   ```sh
   docker compose exec -T redis redis-cli XLEN documents.events
   ```

   It passes when the length is at least 1. `redis-cli` is inside the image, so
   the runner needs nothing installed. **The stream name is the contract's,
   `STREAM_NAME`, `documents.events`**; the pull request reads it from the
   installed contracts package rather than copying the literal into the workflow,
   or says in a comment why it did not. **Unverified:** that `docker compose exec`
   needs no TTY flag beyond `-T`; the first CI run settles it.
2. **Check the entry's shape**, not only that one exists:
   `XRANGE documents.events - + COUNT 1` has two fields, `event_type` equal to
   `DocumentIngested` and a `payload` containing the posted document's id. A relay
   writing nonsense to the right stream should fail the job.
3. **Check the other end: the row is marked.** Query the outbox with
   `docker compose exec -T postgres psql -U postgres -d ingestion` for
   `SELECT count(*) FROM outbox WHERE published_at IS NULL`, expecting 0. This is
   what separates "published" from "rows piled up behind a Redis that merely
   answers". **`GET /outbox/backlog` is the better check** since it is the
   service's own report and needs only `curl`: `unpublished` must be 0. The pull
   request would use it (question 4).
4. **Fail loudly with evidence.** On a timeout, print the relay's logs and the
   backlog, so the failed job shows whether the relay never ran, failed, or sent
   to the wrong stream. The existing `docker compose logs` step already runs
   under `always()`.

The job's name, `Compose starts the stack`, stays true. **It is not a required
check** (that is the `main` ruleset in the GitHub interface, as ADR 0020 notes),
and the pull request does not change that.

**Rejected: asserting only that `docker compose ps` shows `relay` running.** It is
exactly the check that passes with a relay that fails every run, since `--loop`
logs and carries on.

**Rejected: a new, separate CI job for the relay.** ADR 0021's reasoning for a
job that repeats no setup applies here the other way: this one needs the whole
stack the `compose` job already starts, and a second job would start it twice.

**Rejected: `redis-cli --raw` plus text parsing in the workflow.** It couples the
workflow to the output format. Step 2 should be a short, readable command, and if
it is not, the better place is a unit test of a helper (a Python change, so a
separate proposal).

### 7. The documents that describe the stack (needs approval)

The pull request also changes, and tests keep honest:

- **`compose.yaml`'s header comment**, which says the relay and Redis are absent.
  It would be rewritten to say why they are present now and keep the loopback and
  "not the deployment" warnings.
- **ADR 0021**, corrected in place (`COLLABORATION.md` section 8): its "which
  services" section and its closing consequence ("Redis and the relay arrive with
  4.3") become history that the file no longer matches. The decision to keep the
  stack's passwordless local services stands.
- **`README.md`'s compose section** and `ROADMAP.md` 5.2 and `docs/BUILD-PLAN.md`,
  which say the relay half is outstanding. `tests/unit/test_the_readme_describes_the_real_api.py`
  (ADR 0023) guards the README and must still pass.
- **`CLAUDE.md` "Next"**, which lists this unit.

Whether that is all one pull request, or the ADR and README follow in a second,
is a question: `COLLABORATION.md` section 5 asks for one concern per pull request
and under 400 lines, and these are one concern.

## Costs, not decided here

- **The stack now needs a third container pulled and a fourth started**, which adds
  seconds to every `docker compose up` and to the `compose` job. Not measured.
- **The compose relay and the production relay differ on purpose**: a loop against a
  password-less local Redis, against a scheduled `--once` against Upstash with TLS
  and a password. The stack therefore **does not exercise `rediss://`** or the
  secret handling, which is ADR 0030's open check and the workflow proposal's
  precondition. A green `compose` job says the relay works against a Redis, not
  against Upstash.
- **`restart: unless-stopped` can mask a relay that exits at start** by restarting
  it, until someone reads the logs. See decision 4.
- **Redis's published port can collide** with a Redis already on a developer's
  machine at `6379`, as `5432` can with PostgreSQL.

## What this does NOT include

- **The scheduled workflow**, in `docs/proposals/relay-workflow.md`.
- **Any change to the relay, its settings or `config.py`.** `REDIS_URL` and
  `RELAY_BATCH_SIZE` already exist, and `.env.example` already names both.
- **Redis authentication, TLS, or a hosted Redis in the stack.**
- **The retrieval service.** Nothing here reads the stream; a consumer on the
  stack would be Phase 9 and a second compose file in another repository.
- **An external monitor, or an alarm for the loop.**
- **A change to `render.yaml`**, since the relay is not a Render service (ADR 0027).

## Test plan

- **Locally, without Docker:** `uv run ruff format --check .` and the unit suite
  (`tests/unit/test_no_secret_is_committed.py` covers `compose.yaml` and
  `.env.example`). This environment has a Docker client and no daemon, so **the
  stack cannot be started here**, as with 5.1 and 5.2.
- **In CI:** the `compose` job is the proof, and the pull request is not called
  done until it has been green with the new step. A first red run is a plausible
  and useful outcome (ADR 0020 and ADR 0021 both recorded one).
- **A mutation worth doing once, by hand:** stop the `relay` service in a local
  stack, post a document, and see that the assertion fails. A check that cannot
  fail proves nothing.

## Why this way (teaching notes)

- **The pattern is a smoke test that asserts an outcome across a boundary**, as
  opposed to a readiness probe. Look up "readiness vs end-to-end smoke tests".
  The C# analogue is a `docker-compose` integration test in a `WebApplicationFactory`
  suite that checks a message reached the queue, not that the queue container
  started.
- **`depends_on` with a condition is an ordering guarantee, not a liveness one.**
  It says when a service may start, and nothing about whether it is doing its
  job. The trap in ADR 0021 is believing otherwise.
- **What this choice makes easy:** a developer gets the whole write path from one
  command, and a regression in the relay fails a pull request. **What it makes
  hard:** the stack's Redis is more forgiving than Upstash's, so a pass here
  does not mean a pass there.

## Questions for the reviewer

1. **Image tag:** `redis:7`, matching the integration tests, or something stricter?
2. **Restart policy:** `unless-stopped`, or `"no"` so a relay that cannot start is a
   visibly exited container?
3. **Interval:** the command's default of 30 seconds, or a shorter value passed in
   compose so the CI assertion is fast? The stack would then differ from what a
   developer runs.
4. **The assertion:** `GET /outbox/backlog` and `XLEN` with a shape check, as in
   decision 6, or the SQL query? Is the shape check of step 2 worth its brittleness?
5. **Persistence:** is a volume for Redis wanted, or a throwaway stream for a
   development stack?
6. **Scope of the pull request:** compose and CI together with the README and ADR
   0021 correction, or the documents in a second pull request?
7. **Order against the workflow:** this proposal is independent of the scheduled
   workflow and of the Upstash protocol check. Either may go first.
