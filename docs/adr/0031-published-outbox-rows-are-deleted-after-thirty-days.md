# 31. Published outbox rows are deleted after 30 days, by a separate command

- **Status:** Proposed. Carlos accepted three points in principle on 2026-12-12:
  deleting published rows, the 30 days, and a separate command. The rest of this
  record awaits approval. No code follows until then.
- **Last revised:** 2026-12-30

## Context

Nothing deletes a published outbox row, so the `outbox` table grows with every
event on a free database of 0.5 GB (ADR 0025). ADR 0029 bounds the Redis stream and
says that it does not bound the table. ADR 0012 rejected deleting a row once
published, because it destroys the audit trail: "was this ever published?" would
have no answer. That reason still holds for recent events.

A row takes about 1 KB with its indexes once written, marked and vacuumed. That was
measured on a local PostgreSQL 16 with migration `0001`'s table, not on Neon. The
event rate is unknown. `docs/proposals/outbox-retention.md` keeps the figures and
the full comparison.

## Options considered

- **Delete published rows older than 30 days.** Chosen. The table stops growing,
  and no migration is needed.
- **Keep every row, with a size alarm.** Rejected. It keeps the audit trail, but a
  full database refuses inserts, which refuses documents.
- **Move old rows to an archive table.** Rejected. It needs a migration and frees
  nothing while the archive is in the same database.
- **Partition the table by time.** Rejected. It changes the primary key and needs
  partitions created ahead of time, more machinery than this volume justifies.
- **Keep the row and empty its payload.** Rejected. It saves most of the space but
  loses which document the row was about, and still grows.
- **7 days, or 90 or more.** Rejected. 7 saves little and shortens the time to
  investigate a problem. 90 is close to keeping everything.
- **Run it at the end of each relay run.** Rejected. A retention failure would
  raise the relay's alarm for something unrelated to a waiting event.
- **An API endpoint.** Rejected. It would be one more thing to protect, and the
  service's only authentication is the optional write key (ADR 0033).
- **A SQL statement run by hand.** Rejected. A step done by hand gets forgotten.
- **One `DELETE` of everything old, or `TRUNCATE`.** Rejected. The first holds one
  long transaction; the second also removes unpublished events.
- **SQL straight in the command, with no port.** Rejected. The rule that protects
  unpublished rows could then only be tested against a real PostgreSQL.

## Decision

Only three points are accepted in principle: published rows are deleted, after 30
days, by a separate command. Everything else below is proposed and awaits approval:
the command's name and options, points 1 to 5, and the rejected options that
concern them.

A command, `python -m rag_ingestion.outbox_retention --older-than-days 30`, deletes
rows whose `published_at` is older than the cutoff.

1. **An unpublished row is never deleted, whatever its age.** A test must hold
   this.
2. The cutoff is computed from the `Clock` port (ADR 0009) and compared with
   `published_at`, not `occurred_at`.
3. It deletes in batches of 1000 (a guess), and the command commits each batch. The
   adapter never commits (ADR 0013).
4. A port, `OutboxRetention`, and a use case, `PruneOutbox`, so that rule 1 is also
   tested with an in-memory fake.
5. `--dry-run` reports what would be deleted. Each run writes one JSON log line
   (ADR 0016).

**Not decided here:** how and when the command runs. That changes CI or deployment
and is a proposal of its own.

## Consequences

**Negative: after 30 days, "when was this published?" has no answer.** Whether it
was published can still be inferred: a document and its row are written together,
and only published rows are deleted. The inference stops holding if a row is ever
removed by hand.

**Negative: an old event can no longer be sent again** by clearing `published_at`.
The Redis stream holds recent events only as far as its bound (ADR 0029).

**Negative: the space is reused, not returned.** `DELETE` and `VACUUM` stop the
table growing. They do not shrink a table that is already large.

**Negative: a new command that nothing runs does nothing.** Until the schedule is
decided, someone has to start it.

**Positive.** The table's size settles at about the daily event rate times 30 KB.

**When this is accepted,** ADR 0012's paragraph that rejects deleting published
rows, and the consequences of ADRs 0028 and 0029 that call the outbox unbounded,
are corrected in place (ADR 0001).
