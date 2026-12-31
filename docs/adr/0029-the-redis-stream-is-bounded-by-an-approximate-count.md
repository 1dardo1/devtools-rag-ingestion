# 29. The Redis stream is bounded by an approximate count of 100000 messages

- **Status:** Accepted
- **Last revised:** 2026-12-31

## Context

ADR 0028 has the relay send every event to a Redis stream before its row is
marked published. Nothing in the relay removes a message from the stream, and
nothing else in this repository does either. The consumer group's acknowledgement
does not help: `XACK` does not delete a message. That was checked against a local
Redis on 2026-11-26. A stream therefore only grows, and something has to bound it.

The bound is needed because of the broker's free plan. ADR 0027 records Upstash's
figures as 256 MB and 500K commands a month, from Upstash's pricing page. **The
test of 2026-12-12 read the limits literally (corrected 2026-12-13): the pricing
page says 250 MB and the comparison table says 256 MB, so 250 MB is used here.**
The limit itself was not exercised. Stream commands count as ordinary commands
according to Upstash's billing page (see ADR 0027 for the usage card that
disagrees). The count of 100000 is kept: the trimming behaviour it relies on was
observed on Upstash itself.

The per-event size of 1 KB is an estimate, not a measurement. It is the basis of the
number 100000, which comes to about 100 MB at that estimate.

The fallback broker, Redis Cloud's free plan, has 30 MB, as ADR 0027 records. At the
same estimate, 100000 events do not fit in it. The bound below is therefore tied to
the Upstash choice, and would have to be recomputed before a switch.

The retention a consumer needs is not known. The retrieval service is built and
consumes this stream, in runs started by hand for now (its ADR 0011), and it has not
stated how long it can be down.

**Where the facts came from.** The approved proposal
`docs/proposals/relay-internals.md`, decision 5, approved by Carlos on 2026-11-26,
which decided the bound. The `XACK` behaviour was checked against a local Redis on
2026-11-26. The plan limits are from ADR 0027.

## Options considered

- **An approximate count of 100000 messages.** Chosen. It bounds storage with one
  number, and it does not depend on any consumer's position.
- **Trimming by age, with `MINID`.** Rejected for now. It is the more honest bound
  for a consumer that may be down for a week, because it states how long a message
  is kept. It needs the retention window agreed with the retrieval service, and that
  service did not exist yet, so the window would be a guess dressed as an agreement.
- **No trimming.** Rejected. The stream reaches the plan's limit in time, and then
  every `XADD` fails. The relay can no longer publish, the backlog grows, and the
  failure arrives when the service is least able to absorb it.

## Decision

Every publish is an `XADD` with `MAXLEN ~ 100000` on the stream. The stream is
the contract's, `rag_contracts.events.STREAM_NAME` (`documents.events`), which the
Redis adapter uses and the relay does not override. *Corrected 2026-12-12: this
record said `rag:events`, changeable through `RELAY_STREAM_NAME`; neither exists.*

The count is approximate, because the `~` form is cheaper for Redis than an exact
bound. Redis's documentation describes the approximate form as allowed to keep
somewhat more than the count. The test of 2026-12-12 saw it on Upstash: `MAXLEN ~ 100`
let a stream reach 200 before trimming it to 100 or 101 (ADR 0027).

## Consequences

**Negative: the bound discards events that nobody has read.** `MAXLEN` removes the
oldest messages whether or not a consumer has read them. If the retrieval service is
down for longer than the stream holds, the events it missed are gone, and nothing
reports the loss. The stream holds a number of events, not a span of time, so how
long a consumer may be down depends on the ingestion rate, which has not been
measured. Nothing in this record detects a trim that removed unread events.

**Negative: the number is decided before the figure it depends on.** Carlos decided
the bound on 2026-11-26, before the retrieval service has said how long it can be
down. This record is expected to be corrected in place when that happens, which is
the rule of ADR 0001. The likely correction is either to replace the count with a
bound by age, `MINID`, or to size the count from the outage the retrieval service
states. Either way, this record is a provisional decision, and it says so.

**Negative: the figure rests on two numbers that are still estimates.** The 100000
comes from a 1 KB estimate, and the bound is safe only while the plan's 250 MB
limit holds. The outbox payload was measured at about 410 bytes of JSON, but the
size of a stream entry on Upstash was not measured, so the 100 MB figure stands
as an estimate. If the
real payload is larger, the stream can reach the plan's limit before the count does,
and `XADD` fails. If the fallback broker is needed, 100000 events at the estimate do
not fit its 30 MB, so the count must be recomputed before the switch.

**Negative: this record bounds the stream and not the outbox.** The rows in the
PostgreSQL `outbox` table are not removed by this decision. ADR 0031 deletes the
published ones after 30 days, with a command that nothing runs yet. The free
database's limit is recorded in ADR 0025.

**Positive.** The stream's storage is bounded by one number, and the plan's limit is
not reached by a stream that no one reads. Publishing keeps working for as long as
the stream's entries fit the bound and the size estimate holds.
