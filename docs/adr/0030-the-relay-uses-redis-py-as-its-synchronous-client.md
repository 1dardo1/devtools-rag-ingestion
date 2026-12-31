# 30. The relay uses redis-py, the synchronous client, to talk to Redis

- **Status:** Accepted
- **Last revised:** 2026-12-31

## Context

ADR 0027 chose Upstash's free plan for Redis, with Redis Cloud's free plan as the
fallback. Upstash offers both the Redis protocol and a REST API. Which of the two
the relay speaks is the question this record answers.

**This record depended on the Upstash test in ADR 0027, and every command this
service sends has now passed through `redis-py` (corrected 2026-12-31).** The test of
2026-12-12 and 2026-12-13 showed that the free plan persists data and serves
`XADD`, `XGROUP CREATE`, `XREADGROUP` and `XACK`, but it ran in the console's command box, not through the protocol. On
2026-12-29 the first manual run of the relay workflow (GitHub Actions run
52477764288) succeeded over `rediss://` with the relay's own client (`connect` in
`infrastructure/redis/event_broker.py`): `outcome` ok, `published` 3, `unpublished`
0, 2.6 s.

- **Settled:** `redis-py` over `rediss://` connects to Upstash's free plan and
  publishes with `XADD`, which is all the relay sends. The REST path is not needed.
- **Also settled:** `XGROUP CREATE`, `XREADGROUP` and `XACK`. The indexing consumer
  (ADR 0032) uses the same client, and on 2026-12-30 it read and recorded 34 reports
  (GitHub Actions run 52740145975).
- **Not settled:** `XREADGROUP` with `BLOCK` has not been run against Upstash. Nothing in
  this service uses it.

Ports and adapters are synchronous (ADR 0007 and `CLAUDE.md`), so the relay's
client has to be synchronous too.

**Where the facts came from.** The approved proposal
`docs/proposals/relay-internals.md`, decision 7, approved by Carlos on 2026-11-26,
with the Upstash caveat stated in the proposal. Adding a dependency requires approval
under `docs/COLLABORATION.md`, section 4. The proposal records that approval. This
record does not restate the process.

## Options considered

- **redis-py, the synchronous client.** Chosen. It speaks the Redis protocol, it is
  synchronous, and only the Redis adapters import it.
- **Writing the RESP protocol by hand.** Rejected. It is not thirty lines once TLS,
  authentication and reconnection are included. It would also be ours to maintain
  for as long as the relay exists.
- **Upstash's REST API through `httpx`.** Rejected, for two reasons. It needs a
  dependency too, so it saves nothing on the count of dependencies. And it ties the
  adapter to one vendor's API, where the Redis protocol is the standard. It is the
  natural alternative if the Upstash test fails, and this record says so.

## Decision

Add redis-py as a runtime dependency. In the service it is imported only by the
Redis adapters in `infrastructure/`; outside it, `tools/watchdog.py` uses it too.
The relay depends on the broker port named in the proposal, and never on the client,
so the domain and the relay's use case do not import it.

## Consequences

**Negative: a new permanent dependency.** The project now depends on a third-party
package to keep up to date, and on its maintainers for security fixes. The cost is
named here, and is accepted in exchange for not maintaining a protocol
implementation.

**Negative: the proof against Upstash is the workflow's own runs.** CI tests the
adapters against a plain Redis, without TLS or a password (ADR 0021), so a change that
breaks only against Upstash shows after it is merged.

**Negative: the lockfile is a hazard for this change.** Adding the dependency
changes `uv.lock`. As `CLAUDE.md` records, a full relock with either `uv` version
used here drops `greenlet` wheels that SQLAlchemy never requests, on two
architectures. The pull request must add only the new package's lines and be checked
with `uv sync --locked`.

**Positive.** The client is synchronous, so it matches the ports and the rest of the
service. The Redis protocol is what the relay's tests and the integration tests
target, and a change of hosting that keeps the protocol changes nothing in the
relay.
