# Proposal: ingestion consumes indexing results

- **Status:** Approved by Carlos on 2026-12-29, the decisions marked *needs
  approval* as recommended, with the answers under "Answers" below. Step 1 of
  decision 8 is built, and step 2, the command (ADR 0032); step 3, the workflow
  step, is not. The body is as proposed:
  since it was written, contracts ADR 0012 has defined the events
  (`DocumentIndexed`, `DocumentIndexingFailed`, stream `documents.indexing`), in a
  release, `v0.4.0`, that had no tag on 2026-12-29.
- **Scope:** ingestion's side of `devtools-rag-contracts` ADR 0011, accepted by
  Carlos on 2026-12-12 **for the mechanism only**: retrieval publishes a result
  event per document to a **second Redis stream**, and ingestion consumes it with a
  `--once` command run from a scheduled GitHub Actions workflow, in the relay's
  family (ingestion ADR 0027). A conflicting `failed` then `indexed` is ignored and
  logged by catching `IllegalStatusTransitionError`. The handler calls
  `start_processing()` then `mark_indexed()` in one transaction, and `processing` is
  never observable. **None of that is reopened here.**
- **What this proposal settles for ingestion:** the port change, the use case, the
  inbound adapter and the command, where it runs, the Redis command budget, exit codes
  and the log line, what `pending` means in the meantime, and the order of work.
- **What it does not invent: the event.** Its class names, its fields, the stream's
  name and bound come from retrieval's Phase 8 and a later contracts ADR (ADR 0011
  says so). Everywhere this file needs one it uses a **placeholder in angle brackets**
  (`<RESULT_STREAM>`, `<indexed event>`, `<failed event>`) and says it is a
  placeholder. The one field the mechanism forces is `document_id`. The names
  `DocumentIndexed` and `DocumentIndexingFailed` are not approved.
- **Format:** follows `docs/proposals/relay-internals.md` and
  `docs/proposals/outbox-retention.md`. Decisions marked *needs approval* are ones
  `docs/COLLABORATION.md` section 4 lists. Guesses are marked as guesses.

## What is being decided

How a report that "document X is indexed" or "could not be indexed" becomes a change
of `documents.status`, safely, repeatably, and without waking anything that sleeps.

## Constraints, with sources

1. **The state machine** is `pending -> processing -> indexed | failed`, the last two
   terminal (`domain/document.py`). `mark_failed()` takes no reason, and `documents` has
   no column for one (ADR 0012). Nothing calls the three transitions today, so every
   stored document is `pending`.
2. **`failed` is not only a label.** The deduplication index excludes failed rows
   (ADR 0012, `exists_with_content_hash`), so marking one failed makes its content
   resubmittable. The consumer is the first code that can cause this.
3. **`DocumentRepository` can `add`, `get`, `exists_with_content_hash` and
   `count_in_collection`, and nothing can save a changed document** (`domain/ports.py`).
   The status column and its `CHECK` already exist; no migration is needed for the status.
4. **The caller owns the transaction; no adapter commits** (ADR 0013), and
   `relay.py` is the model: a non-autocommit connection, commit after a batch that
   succeeded, rollback after one that did not.
5. **Delivery is at-least-once and unordered** (contracts ADR 0003, ingestion ADR 0012).
   Duplicates and two different reports for one document can both arrive.
6. **Streams are bounded by count** (ADR 0029 for the first one). Whether the result stream
   has a bound, and what it is, is not decided (ADR 0011).
7. **Render's free plan has no background process** and the web service sleeps (ADR 0027),
   so the consumer is a scheduled `--once` command like the relay. GitHub's schedule is not
   a promise, and is disabled after 60 days without repository activity (ADR 0027).
8. **Upstash's free plan is unverified**: persistence, stream-command accounting and whether
   `XGROUP CREATE`, `XREADGROUP` and `XACK` behave normally. The runbook
   `docs/runbooks/upstash-stream-test.md` has not been run.
9. **Retrieval has no outbox**, so its report can arrive twice, late, or not at all
   (ADR 0011). A report lost to the bound leaves `pending`, a stale value and never a wrong one.
10. **The relay command's rules carry over** (`relay.py`): the Redis URL is read in one
    place, nothing logged names a host, port or credential, a failure logs its class and
    not its text, the exit status is the only alert.

## Decisions

### 1. The port: a narrow `DocumentStatusRecorder`, with a lock (needs approval)

A new `Protocol` in `domain/ports.py` (name is a guess) with two methods:
one that **reads a document for update**, locking its row until the caller's transaction
ends, and returns `Document | None`; one that **saves the status** of a document it was
given. A new adapter in `infrastructure/postgres/` takes a connection and never commits
(ADR 0013). The `UPDATE` touches the `status` column only and never names `content`.

**Why the lock is part of the port.** Two overlapping runs, or one run holding two entries
for the same document, can both read `pending`. Without a lock, the run that applies
`indexed` and the run that applies `failed` race, and the later write wins, which breaks
ADR 0011's rule that `failed` then `indexed` keeps `failed`. `SELECT ... FOR UPDATE` on the
document's row serialises them, which is the idiom the relay already uses (ADR 0028).

**Rejected: a single `save(document)` on `DocumentRepository`, read with the existing
`get`.** It is the smallest change and it has the lost update above. It also widens a port
that the API's use cases depend on, for a writer only the consumer needs.

**Rejected: one conditional `UPDATE ... WHERE status = <expected>` with no read.** It is
race-free without a lock and one round trip, but it moves the state machine into SQL: the
rule "which transitions are legal" would live in `domain/document.py` and again in a query,
and ADR 0012 says the schema deliberately does not enforce transitions. The domain's
`IllegalStatusTransitionError` is what ADR 0011 relies on, so the entity must make the
decision.

**Rejected: a method on `DocumentRepository` for the lock and a second for the save.**
Equivalent to the recommendation in behaviour, and the same objection as the first
rejection applies: it enlarges a port shared with the API. If Carlos prefers a single port
it is a small change, see the questions.

### 2. The use case: `RecordIndexingResult` (needs approval; the name is a guess)

One call per report. Its input is a **domain-level command**: a `DocumentId` and an outcome
(`indexed` or `failed`). It carries nothing from the wire, so it does not depend on the
event's eventual shape; the command decodes the entry and builds the command.

The steps, in one transaction the caller owns:

1. Read the document for update. **Unknown document:** nothing to apply; the outcome is
   `unknown_document`, and the entry is acknowledged anyway (see decision 4).
2. **Already at the target status:** a redelivery; the outcome is `already_recorded`; nothing
   is written. This is the idempotency, and it is by status, as ADR 0011 says.
3. Otherwise, if the document is `pending`, `start_processing()`, then `mark_indexed()` or
   `mark_failed()`, and save.
4. `IllegalStatusTransitionError` (for example `failed`, then an `indexed` arrives) is
   **caught, not raised**: nothing is written for that report and the outcome is
   `conflicting_report`. The command logs it with the `document_id`. No domain change.

It returns the outcome as a small enum, which the command counts into its log line. It
reads no clock (nothing here is timestamped) and does not log: the command logs, like the
relay.

**Rejected: raising for an unknown document or a conflict.** Both are ordinary,
expected outcomes of at-least-once delivery, and an exception would make the run fail and
the entry retry for ever, over something a retry cannot fix.

**Rejected: a use case per outcome** (`MarkIndexed` and `MarkFailed`). Two near-identical
classes, one per event type, for a difference of one method call.

### 3. The inbound adapter and the command (needs approval; module and port names are guesses)

A synchronous `Protocol` in the domain for **reading results and acknowledging them**
(name a guess: `IndexingResultStream`), with one method that returns up to `limit` entries,
oldest first, each with its entry id and the decoded `document_id` and outcome, and one that
acknowledges entry ids. A Redis adapter in `infrastructure/redis/` implements it with
`redis-py` (ADR 0030), reusing `connect()` from the broker module so the URL's secrecy and the
timeouts, no client retries, are the same.

**The decode step is blocked.** The entry's field names and the event classes are not
defined. The adapter will parse through `rag_contracts` once it has the classes (a contracts
release, then a move of ingestion's pin, which is itself a dependency change needing approval),
and not by hand: principle 6 says the shape lives only there. The unit tests with fakes and
the use case do not need it.

**The command** is modelled on `relay.py`: `python -m rag_ingestion.<module> --once` (module
name a guess), one run per invocation, the same signals handling is unnecessary for `--once`,
a non-autocommit PostgreSQL connection, one Redis client per run, closed at its end.

**The group.** A consumer group created with `XGROUP CREATE <RESULT_STREAM> <group> 0
MKSTREAM`, so entries published before the group exists are not skipped and the command can
run before the stream does (decision 8's order). A `BUSYGROUP` reply means the group exists
and is not a failure. The group's name and a fixed consumer name are **guesses** (a fixed
name, because a name per run would leave pending entries under names no one reads again).

**Each run:** first re-read this consumer's own pending entries (`XREADGROUP` with id `0`),
which are entries delivered by an earlier run that did not acknowledge them, then new ones
(`>`), in batches of a size given by `--batch-size` (default 100, a guess matching the relay;
a command-line argument so no setting is added, which section 4 would require approval for).
No `BLOCK`: `--once` must return.

**Per batch, in this order:**

1. Apply every entry's report through the use case, in one PostgreSQL transaction.
2. **Commit.**
3. **Only then `XACK`** all the batch's entry ids, in one command.

**Why this order.** A crash after the commit and before the `XACK` redelivers the batch, and
the redelivery is a no-op by status (`already_recorded`). Acknowledging first would lose a
report if the commit then failed, which is the at-most-once failure the architecture forbids.
A failure during the transaction rolls it back and leaves every entry unacknowledged, so the
next run starts with them.

**Rejected: acknowledging each entry as it is applied, committing per entry.** More commits and
more `XACK`s per run on a database that may have to be woken and a command budget that is
counted, for no gain: a redelivery is cheap and safe.

**Rejected: `XREAD` without a group, remembering the last id in a table.** It needs a
migration (a table for a cursor) and invents the pending-entries machinery Redis already has.

**Open, an entry that cannot be decoded** (a poison entry, once the shape exists). The
relay's precedent (relay-internals section 4) is to fail the run and block, so the alarm
fires; here that would stall every status behind one entry. The alternatives are to
acknowledge and log it, losing it from the group but not from the stream while the stream holds
it, or to leave it unacknowledged, skip it and exit non-zero. **A question, not a decision,**
and it cannot be answered until the entry exists.

**Rejected: a dead-letter stream.** The same reason as the relay's dead-letter table: no
failure mode yet needs it, and it is a second stream on a command budget.

### 4. An entry about an unknown document is acknowledged (needs approval)

If no row exists for the `document_id`, the report can never be applied, however often it is
redelivered. It is logged with the id, counted as `unknown_document`, and acknowledged.
Today this should not happen (nothing deletes documents) and could occur if a stream is
read against a different database. Not acknowledging it would make it return at the head of
every run for ever.

**Rejected: failing the run.** It would raise the alarm every five minutes for a report that
no operator can fix, and block the stream behind it.

### 5. Where it runs: a question, with both options

Both touch CI and deployment (section 4), so the workflow is **its own pull request** and not
part of any code pull request below. The relay's workflow is not written either.

- **Option A: a second step in the relay's scheduled workflow.** One schedule, one checkout and
  one dependency install, one set of secrets, and the relay's workflow pull request can include
  it. Failure handling: the consumer step must run even if the relay step failed (and the other
  way round), and the job must still fail if either failed, or one outage hides the other. The
  trade-off is correlated risk: if GitHub does not run that workflow, **both** directions go
  silent together, and one workflow's failure shows as one red job covering two causes.
- **Option B: a second workflow with its own schedule.** Independent failure, its own red run,
  its own disabling and its own concurrency group, and it can be offset from the relay's run
  (the offset is a guess). It costs a second install of dependencies per run and a second place
  where "disabled after 60 days without repository activity" can bite. The inactivity rule
  applies to both workflows alike, so B does not reduce that risk, only isolates the symptom.

**No recommendation is made.** The tie-breaker that is not a feature of either option is
ordering: if the relay's workflow is written first, A is a one-step addition and B is a new file,
and if the consumer ships first, B is the only possibility.

Either way the **consumer does not wake the API** (it talks to PostgreSQL and Redis only), which
keeps the property the relay has.

### 6. A cheap idle run: open PostgreSQL only if there is something to apply (needs approval)

An idle run (nothing waiting in the stream) is the common case. The consumer should read Redis
first and **connect to PostgreSQL only when a read returned entries**, so an empty run never
touches Neon. The relay cannot do this, because it has to ask the database whether anything is
unpublished. Whether the relay's own five-minute connection already keeps Neon awake, and what
Neon's free compute allowance is, is outside this proposal and **unverified**; the point is only
that this command need not add to it.

**Rejected: connecting first, as the relay does.** Simpler code, one connection path, and a
connection per run to a database that may be suspended, for nothing to do.

### 7. Exit codes, log line and silence (needs approval; the alarm is a question)

Consistent with `relay.py`: **0** a run that did what it was asked, **1** a run that could not
(Redis or PostgreSQL failure), **2** a command that could not start (bad configuration, or an
argument `argparse` cannot read; `REDIS_URL` and `DATABASE_URL` are the existing settings, no new
one). One JSON line per run, through `observability` (ADR 0016), whatever happened:
`outcome`, `read`, `applied`, `already_recorded`, `conflicting_report`, `unknown_document`,
`pending_entries_redelivered`, `batches`, `duration_seconds`. A failure adds the exception's class
and never its text, and `document_id`s for conflicts are logged as their own lines. Nothing names a
host, a port or a credential.

**The silence problem, again (ADR 0016, ADR 0027).** A crashed consumer and an idle one both write
nothing. The relay answers with an exit status 3 when the oldest event is too old. Two ways to answer
here, **not decided**:

- **An alarm from the stream:** the age of the oldest pending or unread entry, from one `XPENDING`
  summary (entry ids carry a millisecond timestamp, so the age needs no extra stored data), exiting
  with a fourth code past a threshold. Costs one more command per run. Whether Upstash answers it is
  unverified.
- **An alarm from the database:** documents `pending` for longer than a threshold. It needs no Redis
  command but conflates "retrieval is slow or down" with "the consumer is stuck", and `pending` means
  "no report received" (decision 9), so it would fire whenever retrieval is idle.

Alternatively **no alarm in the first version**, with the log line only, on the argument that a
consumer which falls behind makes statuses stale and never wrong, and that nothing reads `status` yet
except `GET /documents/{id}`. That reading is a guess and is the cheapest option; it is also the one
that leaves "if GitHub stops running the workflow nothing fails" unaddressed for this direction.

### 8. The order of work, from ADR 0011 (needs approval)

ADR 0011 says the consumer ships **before** retrieval starts publishing, so entries never wait on a
stream that may trim them. Reading it against what is blocked:

1. **Not blocked on Phase 8, only on approval:** the port, the use case and the PostgreSQL adapter, with
   unit tests (fakes) and integration tests (real PostgreSQL). They depend on the state machine and a
   `DocumentId`, not on the wire. (Whether to build them before the event exists is a question: it is
   not inventing a shape, but it is code with no caller.)
2. **Blocked on Phase 8 and a contracts release:** the Redis adapter's decode step, the command, and the
   pin move. Needs the event classes, the stream's name and its bound.
3. **Blocked on 2 and on the Upstash test:** the workflow, which is also the first time the command runs
   against a real Redis that keeps its data.
4. Retrieval starts publishing only after 3.

Each of 1 to 3 is a pull request under the 400-line target; the proposal's implementation is not one pull
request.

### 9. What `pending` means until reports arrive

Today `pending` reads as "not indexed yet". After this ships it means **"no report received"**, which is
not the same: a document can be indexed and still `pending` for up to about ten minutes (relay's schedule,
retrieval's indexing time, the consumer's schedule, ADR 0011), or for ever if a report is lost to the
stream's bound. The wording of the README, of `IngestionStatusResponse`'s documentation and of the `202`
explanation is corrected in the implementation pull request that makes the consumer real, because the
README guard (ADR 0023) holds claims about the API. Until retrieval publishes, every document stays
`pending`, exactly as now, and nothing is less true than it is today. The fallback ADR 0011 names, redefining
`pending` and doing nothing else, remains available and this proposal does not close it.

### 10. Failure reason

**Out of scope.** The domain's `mark_failed()` takes none and the table has no column. Adding one is a
domain change and a migration, and the event does not carry one yet. If retrieval's Phase 8 produces one worth
storing, it is a proposal of its own.

## The Redis command budget (arithmetic, a guess; the Upstash test has not been run)

These figures assume one run every five minutes; the relay's schedule is now every 15
(ADR 0027), which would divide them by about three.

At one run every five minutes: 12 an hour, 288 a day, about **8,640 a month**.

- **An idle run:** the group check (`XGROUP CREATE`, answered `BUSYGROUP`), one `XREADGROUP` for the
  consumer's own pending entries and one for new ones: **about 3 commands**, or about 2 if the group is
  created only after a `NOGROUP` reply. The connection's own handshake (`AUTH`, `HELLO`, `SELECT`) may be
  counted too, **unknown**.
- **A run with entries:** the same, plus one `XACK` per batch and the data reads. Entries add commands only
  per batch of 100.
- **Idle total:** 8,640 x 2 to 3 = **about 17,000 to 26,000 a month**, against the free plan's 500,000 as
  ADR 0027 quotes it (from a search on 2026-11-24; plans change). That is **3 to 5 percent**, on top of the
  relay's own.
- **Caveats, all unmeasured:** whether Upstash counts a reply to a blocking-free `XREADGROUP`, a `BUSYGROUP`
  error or a connection setup as commands; whether the monthly figure is still 500,000. A daily
  schedule or a longer interval cuts the figure proportionally, and each costs latency.

## Effects on what already exists

- **Ports and domain.** One new `Protocol` for the recorder and one for reading results (names are guesses).
  `DocumentRepository` and every existing fake are unchanged. `Document` is unchanged.
- **Schema.** None. No migration.
- **The API.** `GET /documents/{id}` starts to return `indexed` and `failed` once reports arrive; its response
  model already allows every status. `processing` is never observed. No new endpoint.
- **Deduplication.** The first time a `failed` document exists, resubmitting its content must be accepted. That
  is documented behaviour (ADR 0012) that no production path has ever exercised, so it is a test of this work:
  see the test plan.
- **The relay and the event.** Untouched. The contracts package gains events and ingestion's pin moves, later.
- **Dependencies.** None new: `redis-py` is already in (ADR 0030). The move of the `rag_contracts` pin is a
  dependency change and needs approval when it comes, with only the new package's lines added to `uv.lock`
  (see `CLAUDE.md` on relocking).
- **Documents that change in the implementation pull requests:** `ARCHITECTURE.md` and `COLLABORATION.md` are kept
  identical across repositories, and `ARCHITECTURE.md` describes ingestion as a producer only. Per ADR 0011 that is
  a pair of pull requests in both repositories, and is not part of this one.
- **`CLAUDE.md` of this repository** says ingestion "only records that they exist" and never calls retrieval. Both
  stay true: it still never calls retrieval. "Producer only" is in the architecture document and corrected there.

## What this does NOT include

- Any code, migration, workflow or compose service, and the scheduled workflow itself (decision 5).
- The event's shape, the stream's name and bound, the group's final name, and the contracts release.
- A `--loop` mode. ADR 0011 chose `--once`; a loop is for an always-on host that does not exist.
- A failure reason, a retry path for a failed document, or a status other than the three transitions.
- Changes to the relay, the outbox, retention or `GET /outbox/backlog`.
- The content route (`docs/proposals/content-route.md`), which is independent.
- Measuring anything on Upstash.

## Test plan, once approved

- **Unit tests with in-memory fakes** for the recorder and the stream: `pending` goes to `indexed` and to `failed`;
  the same report twice leaves one change (`already_recorded`); `failed` then `indexed` leaves `failed` and
  reports `conflicting_report` (and the opposite order the same); an unknown document is `unknown_document`; the
  use case never commits; for the command, a commit that fails leaves entries unacknowledged, and **an
  acknowledgement that fails after a commit leaves the status applied and the entry to be redelivered**, which the
  next run turns into `already_recorded`. Exit codes 0, 1 and 2, the one log line, and that no log line contains
  the Redis URL.
- **Integration tests with real PostgreSQL** (ADR 0011): the lock really serialises two connections racing to
  apply `indexed` and `failed` to one row, and the result is `failed` if that was first. The status is the only
  column written. **A `failed` document's content, resubmitted through the real route, is accepted `202`.**
- **Integration tests with a real Redis container:** a stand-in producer writes entries (with a placeholder shape
  until the contract exists), a run applies them and acknowledges them, a crash before `XACK` is redelivered from
  the pending list, and an idle run never opens a PostgreSQL connection (decision 6).
- **Not tested here:** Upstash itself (the runbook), GitHub's scheduler, and the real latency.

## Why this way (teaching notes)

- **The trade-off.** A queue read at intervals instead of a listener: ingestion stays asleep-safe and free, and the
  status is always late. The pattern is a **consumer group with an inbox that is idempotent by state** (the
  **idempotent receiver**), the mirror image of the relay's **transactional outbox**. Look up "idempotent
  consumer" and "at-least-once".
- **C# and Java.** The consumer is a hosted `BackgroundService` or a `@KafkaListener` that has been turned into a
  cron job, and `XACK` after commit is acknowledging a message after the transaction, as an `AckMode.MANUAL`
  listener does. The row lock is `SELECT ... FOR UPDATE`, which `LockModeType.PESSIMISTIC_WRITE` generates in JPA.
- **What it makes easy, what it makes hard.** Easy: the status finally moves, with no new public write surface. Hard:
  `pending` becomes "no report received" and a lost report is a stale value that nothing repairs.
- **Why the port is narrow.** The API's use cases never write a status, and a writer that only one process needs
  should not sit on the port that all of them share.

## Questions for the reviewer

1. **Narrow port with a lock, or two methods on `DocumentRepository`?** The proposal prefers the narrow port.
2. **Second step of the relay's workflow, or a second workflow?** (Decision 5.) No recommendation is given.
3. **Is an alarm needed in the first version, and from which side?** (Decision 7.) The cheapest answer is none.
4. **A poison entry, once the shape exists:** block, acknowledge and log, or skip and exit non-zero?
5. **Build step 1 now (port, use case, adapter), or wait for Phase 8?** It invents no wire shape but has no caller
   until the command exists.
6. **Is `--batch-size` as a command-line argument acceptable,** or should the consumer have a setting like
   `RELAY_BATCH_SIZE`, which section 4 puts behind approval?
7. **Should the Upstash test be run before any of steps 2 and 3, as the relay's was?** It is the same unknown.

## Answers (Carlos, 2026-12-29)

1. The narrow `DocumentStatusRecorder` port, with a row lock.
2. A second step of the relay's workflow. Either step failing fails the job, and
   each runs even if the other failed.
3. No alarm in the first version.
4. A poison entry is left unacknowledged and skipped, and the run exits non-zero.
5. Build step 1 now.
6. `--batch-size` as a command-line argument, default 100.
7. No separate Upstash test.
