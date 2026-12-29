# 32. Indexing reports are recorded through a narrow port that locks the document

- **Status:** Accepted
- **Last revised:** 2026-12-29

## Context

Contracts ADR 0011 has retrieval report back through a second Redis stream, and
contracts ADR 0012 defines the two events and the consumer's rules: delivery is
at-least-once and unordered, a report for the status already held changes
nothing, and the first report applied wins. This record is ingestion's side of
applying a report to `documents.status`. Carlos approved it on 2026-12-29 with the
answers in `docs/proposals/indexing-result-consumer.md`.

`DocumentRepository` had no way to save a changed document, and nothing called
the three status transitions. The status column exists (ADR 0012), so there is no
migration.

## Options considered

### The port

- **A narrow `DocumentStatusRecorder`, `get_for_update` and `save_status`.**
  Chosen. Only the consumer writes a status, so only the consumer sees it.
- **`save(document)` on `DocumentRepository`, read with `get`.** Rejected. Two
  runs can both read `pending`, and the later of `indexed` and `failed` wins.
- **Two more methods on `DocumentRepository`.** Rejected. Same behaviour, but it
  widens a port the API's use cases depend on.
- **One conditional `UPDATE ... WHERE status = ...`.** Rejected. It needs no
  lock, but the rule of which moves are legal would live in SQL as well as in
  `Document`.

### The outcome of a report

- **A returned `RecordingResult`.** Chosen. Unknown document, repeated report and
  conflicting report are ordinary under at-least-once delivery.
- **Exceptions for them.** Rejected. A retry cannot fix any of them.
- **One use case per outcome.** Rejected. Two classes that differ in one call.

## Decision

`RecordIndexingResult` takes a `DocumentId` and an `IndexingOutcome`, nothing from
the wire. It reads the document locked, moves a `pending` one through
`processing` to `indexed` or `failed`, and catches
`IllegalStatusTransitionError` as a conflicting report. The entity decides.

`PostgresDocumentStatusRecorder` locks with `SELECT ... FOR UPDATE`, reads through
`PostgresDocumentRepository.get`, and updates the `status` column only. It never
commits (ADR 0013): the caller commits, and acknowledges only after that.

Also approved, and not built yet:

- The consumer is a second step of the relay's workflow. Either step failing
  fails the job, and each runs even if the other failed. A separate workflow was
  rejected: a second schedule and a second dependency install.
- No alarm in the first version: a late consumer leaves statuses stale, never
  wrong.
- An entry that cannot be decoded is left unacknowledged and skipped, and the run
  exits non-zero. Blocking the stream, or acknowledging it away, were rejected.
- The batch size is a `--batch-size` argument, default 100, not a setting.
- No separate Upstash test.

## Consequences

**Positive.** A status can move, safely under repeats and overlapping runs.

**Negative: a report is two statements**, a lock and a read, so that the mapping
from a row to a `Document` stays in one place. It also relies on PostgreSQL's
default `READ COMMITTED`.

**Negative: locks are held until the caller commits**, so a second run reaching
the same document waits. Two runs that lock the same documents in different
orders can deadlock; PostgreSQL aborts one, whose entries are delivered again.

**Negative: the code has no caller** until the command exists.

**Negative: a `failed` document is now possible**, which makes its content
submittable again (ADR 0012). An integration test holds that.

**Negative: with no alarm, a consumer that never runs goes unnoticed.**
