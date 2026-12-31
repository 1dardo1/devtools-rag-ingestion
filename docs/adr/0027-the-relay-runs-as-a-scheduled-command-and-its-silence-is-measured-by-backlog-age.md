# 27. The relay runs as a scheduled command, and its silence is measured by backlog age

- **Status:** Accepted
- **Last revised:** 2026-12-31

## Context

4.3, the relay, is the last unit of Phase 4. It was blocked on two questions, and
this record answers both because they are one problem seen from two sides.

**Where it runs.** ADR 0025 put the API on Render's free web service and the
database on Neon's free plan, under the developer's constraint of **no payment
barrier**. It recorded that "the relay will not fit": Render's free plan covers web
services only, and a free web service sleeps after 15 idle minutes. `CLAUDE.md`
also says the relay and the API do not share a lifecycle, so running the relay
inside the web service is not an option even if it stayed awake. The relay also
needs a broker to publish to, and ADR 0021 left Redis out of the compose stack
because nothing read from it.

**How its silence becomes legible.** ADR 0016 settled the logging mechanism and
split out the other half: a crashed relay and an idle relay both write nothing. It
proposed measuring the age of the oldest unpublished outbox row, through state the
API and the relay already share. That was "a proposal, not a decision"; this
record decides it. The principle that settles the design is that **what matters is
not whether the relay is alive but whether rows have been waiting too long.** A
dead relay with an empty outbox loses nothing.

**Where the facts came from.** Carlos approved both decisions in conversation on
2026-11-24, after a written proposal that named the alternatives. The provider
facts were gathered the same day by web search of vendor documentation and of
third-party comparisons, and some sources are vendor or competitor pages. They
were not exercised against an account, except where marked below. Free tiers
change every few months, so these are the reasons the choice was made, not a
guarantee. The sources:

- `https://render.com/docs/free`
- `https://upstash.com/pricing/redis`
- `https://upstash.com/docs/redis/commands/streams/overview.md`
- `https://redis.io/docs/latest/operate/rc/databases/create-database/create-free-database/`
- `https://docs.github.com/en/actions/reference/usage-limits-billing-and-administration`
- `https://flaviocopes.com/hosting-free-tiers/`
- `https://community.render.com/t/web-worker-not-part-of-the-free-plan/24555`

**The Upstash test was run (corrected 2026-12-13).** This record first said that
persistence and the counting of stream commands were not verified. Carlos ran the
test of `docs/runbooks/upstash-stream-test.md` on a free database in AWS Frankfurt
on 2026-12-12 and 2026-12-13, **through the console's command box, not through the
Redis protocol over TLS**. Results:

- **Passed:** sign-up with no card, `PING`, `XADD`, `XGROUP CREATE`, `XREADGROUP`,
  `XPENDING`, `XACK` (pending 2, then 1, then 0; `XLEN` stays 2 after `XACK`),
  trimming (`MAXLEN ~ 100` let the stream reach 200 before trimming to 100 or 101;
  `MAXLEN 3` left exactly 3), and **persistence**: an entry written on
  2026-12-12 was intact after reconnecting and about 23 hours later. Eviction is
  off by default.
- **Command counting is closed by documentation and a chart, not by the usage
  card.** Upstash's billing page says one command is one billable request and
  lists `AUTH`, `HELLO`, `RESET`, `PING`, `SELECT`, `QUIT`, `INFO`, `CONFIG` and
  `COMMAND` as not billed; streams are not special. The console's "Top Commands
  Usage" chart recorded all 256 commands sent, and exactly 20 more for 20 `XLEN`.
  **The "Commands" card on the dashboard stayed at 100 (writes 100, reads 0)
  against about 253 billable commands sent, and the cause is unknown.** Once the
  relay runs, compare the chart's total with the relay's own count of commands and
  record the result here.
- **The protocol, for what the relay does, passed on 2026-12-29.** The console box
  proved the server can do all of the above, not that `redis-py` over `rediss://`
  can. The first manual run of the workflow sent three events with the relay's own
  client. That exercises `XADD` only. The consumer group commands passed the same way
  on 2026-12-30, from the indexing consumer's step. See ADR 0030.

Carlos enabled GitHub's emails for failed workflows (2026-12-29). No failed run has
yet been seen to reach his inbox.

**The workflow and GitHub's schedule for it (2026-12-29).**
`.github/workflows/relay.yml` was first added with `workflow_dispatch` only, after
Carlos approved `docs/proposals/relay-workflow.md`. It runs from a GitHub Environment
named `relay` that holds `DATABASE_URL` and `REDIS_URL`, uses the owner's database URL
(a narrower role is a known cost, not done), passes `--once --alarm-after-minutes
30`, times out at 10 minutes and queues runs in a `relay` concurrency group without
cancelling. The first manual run succeeded on 2026-12-29 (GitHub Actions run
52477764288: `outcome` ok, `published` 3, `unpublished` 0, 2.6 s). The same day Carlos
approved a schedule of every 15 minutes, off the busiest minutes; in the file it is now
`4-59/15 * * * *`, and only a fallback (below). For the 60-day rule, the daily `Watchdog`
workflow warns at 45 days without a commit on `main`. The steps are in
`docs/runbooks/relay-workflow.md`.

**Neon's allowance decided the cadence.** Carlos read these in Neon's console on
2026-12-29: the Free plan gives 100 compute hours and 1 GB of storage per project,
compute from 0.25 to 2 CU, and 0.04 CU-hours had been used since 1 December. The
monthly figures below are **estimates, not measurements**. They assume compute at
0.25 CU and a suspension after 5 idle minutes (ADR 0025), and leave out API traffic.

**GitHub dropped most of the schedule (measured 2026-12-30).** From 2026-12-29 09:03 UTC,
when the schedule reached `main`, to 15:22 UTC the next day, 121 runs were due and **3 were
created**. The daily watchdog started 7.5 hours late. No run failed: the missing ones were
never created. Others have reported the same on GitHub's forum since August 2026. So Carlos
approved a Cloudflare Worker that starts the workflow (below).

**The Worker keeps its schedule (measured 2026-12-31).** Its first run by itself was at
16:36 UTC on 2026-12-30 (GitHub Actions run 52793318006). By 09:06 UTC the next day all 34
runs due at minutes 6 and 36 had been created, and all succeeded.

## Options considered

### What starts the workflow

- **A Cloudflare Worker on the free plan, every 30 minutes, through `workflow_dispatch`.**
  Chosen on 2026-12-30. The job still runs in Actions, so no process or command changes.
  By estimate it uses about 30 of Neon's 100 CU-hours a month.
- **GitHub's schedule alone.** Rejected as the only trigger, on the measurement above. It
  stays as a fallback: it costs nothing, and the `relay` group stops overlaps.
- **The same Worker every 15 minutes.** Rejected for now. About 60 CU-hours a month by
  estimate, and at the limit Neon suspends the database, which takes the API down.
- **cron-job.org.** Rejected. The same token in the hands of one more provider.
- **Another cron line.** Rejected. It was changed once, on 2026-12-29, with no effect.

### Where the relay runs

- **A scheduled GitHub Actions workflow running the relay with `--once`, every 15
  minutes.** Chosen; since 2026-12-30 it is started every 30 minutes (above). In a
  public repository the minutes cost nothing, and it is still a separate process
  from the API, as `CLAUDE.md` requires. By estimate it uses about 60 of Neon's 100
  free CU-hours a month, before API traffic.
- **The same, every 5 minutes.** Rejected, though it was first chosen. At 0.25 CU it
  would keep Neon awake nearly all month, about 180 CU-hours by estimate against the
  free plan's 100.
- **The same, every 10 minutes.** Rejected. About 94 CU-hours by estimate, which
  leaves no margin for the API's own traffic.
- **A Render background worker.** Rejected, and only for one reason: it costs
  about 7 USD a month, and ADR 0025 records the no-payment constraint. It is the
  simplest and most reliable answer, and **if the constraint relaxes it is the
  clean way out.** Because the command has two modes (below), taking it is a
  change of host and not of code. The question will return anyway: the retrieval
  service will also need always-on processes.
- **Render's free Key Value as the broker.** Rejected. It is 25 MB, memory only,
  and may restart and lose data. Once the relay has marked an outbox row sent, a
  message lost from the broker is a lost event, so the broker has to be durable.
- **The relay inside the free web service.** Rejected. It sleeps after 15 idle
  minutes, so the relay would sleep with it, and it would share the API's
  lifecycle, which `CLAUDE.md` forbids.
- **An external cron that calls an API endpoint to trigger the relay.** Rejected.
  It would put the relay inside the API process, which is the same objection by a
  longer route.
- **Fly.io and Railway.** Not pursued. A 2026 comparison (`flaviocopes.com`, a
  third-party source) says neither has a permanent free always-on tier any more.
  ADR 0025 had already rejected Fly.io for new accounts.

### Where Redis lives

- **Upstash, free plan.** Chosen; the test above passed, and so did the protocol check
  (ADR 0030). Its pricing page says 500K commands a month, **250 MB** (the comparison
  table on the same site says 256 MB; the pricing figure is the one used) and one
  free database per account, and its
  command list includes `XADD`, `XREADGROUP`, `XACK` and `XGROUP`. A batch relay
  fits that budget. A relay polling every second would use about 2.6 million
  commands a month, five times the allowance, which is the reason the schedule is
  batch and not continuous.
- **Redis Cloud, free plan.** The fallback, not the choice. One 30 MB database,
  which Redis describes as for learning and prototypes.

### How the relay's silence is made legible

- **A heartbeat table the relay updates.** Rejected. It needs a migration, and it
  measures liveness, which is not the harm. A live relay that fails every publish
  would keep it fresh while the backlog grew.
- **Logs only.** Rejected as the whole answer. Nobody reads logs until something
  has already failed. Logs stay, as the second of the three parts below.
- **An external monitoring service such as Sentry or Datadog.** Rejected. It is an
  account and a dependency for something the shared state already provides.
- **The age of the oldest unpublished outbox row, reported three ways.** Chosen.

## Decision

### The relay is a command with two modes

`python -m rag_ingestion.relay`, with `--once` (drain the outbox, then exit) and
`--loop` (keep running). The same code serves both, so changing host rewrites
nothing.

- `--once` runs from a workflow that a Cloudflare Worker starts every 30 minutes
  (`tools/cloudflare-relay-trigger/worker.js`). GitHub's 15-minute schedule stays as a
  fallback.
- `--loop` is for the local compose stack and for a future always-on host.
- Secrets for Neon and Upstash live in a GitHub Environment, the
  `relay` Environment, separate from `production`, which `Migrate` uses (ADR 0025).

### Redis is Upstash's free plan

Redis Cloud's free plan is the fallback; the protocol check passed. Neither goes into
`render.yaml`, because the relay is not a Render service.

### The silence is measured in three parts

1. **A read-only endpoint, `GET /outbox/backlog`**, returning
   `{"unpublished": n, "oldest_unpublished_age_seconds": s}`, with a null age when
   nothing is waiting. It is the measure ADR 0016 proposed. It is an API change, so
   it gets its own pull request, and ADR 0015 and the README guard
   (`tests/unit/test_the_readme_describes_the_real_api.py`, ADR 0023) apply.
   The endpoint's internal design was not decided here. It is built, with the port
   `EventBacklog` and the use case `GetEventBacklog`.
2. **The relay writes one JSON log line per run** with the same two numbers (ADR
   0016's mechanism), so "nothing pending" is distinguishable from "did not run".
3. **`--once` exits non-zero if, after its run, the oldest unpublished row is older
   than a threshold**, so the failed workflow run is the alert. The threshold is
   30 minutes, the command's default and what the workflow passes.

The health check Render uses stays `/openapi.json` and must not touch the
database, or it would keep Neon awake (ADR 0025). The new endpoint is separate
from it.

### What this does not decide

The relay's internals (`FOR UPDATE SKIP LOCKED`, publish-then-mark, batch size,
retries) got their own proposal and are ADRs 0028 to 0030. The retrieval service's
hosting is that repository's ADR 0011.

## Consequences

**Positive.** The relay costs nothing and the API process is untouched by it. A
move to an always-on host is a change of where `--loop` runs. The measure is the
harm itself, an event waiting too long, and needs no new channel or table.

**Negative: an event can wait about 30 minutes**, and longer if the trigger stops, when
only GitHub's schedule is left.

**Negative: Cloudflare holds a GitHub token.** It is limited to this repository and to
`Actions: write`. On 2026-12-31 Carlos approved that the same Worker also start
retrieval's `Consumer`, at minutes 16 and 46 (retrieval ADR 0011), which needs that
repository added to the token. Leaked, it could start any workflow that can be started by
hand, `Migrate` included, or delete runs and their logs; it cannot read secrets or change
code. It expires, and an expired token fails silently except for the watchdog. The
Worker's code is pasted by hand, so it can drift from the repository.

**Negative: GitHub disables scheduled workflows in a public repository after 60
days without repository activity** (GitHub's documentation). A finished project
would stop relaying without any change on our side.

**Negative, the residual hole: if GitHub stops running the workflow, nothing
fails, and the silence returns.** Whether disabled or skipped, no run fails and so
no alert fires. `GET /outbox/backlog` shows it to whoever looks, and the daily
`Watchdog` workflow opens an issue when the backlog is over an hour old or no relay run
has succeeded for two hours. **The hole is narrower, not closed:** GitHub starts the
watchdog too. A free external monitor polling the endpoint would close it. **It was not
evaluated and is not part of this decision.**

**Negative: the age alarm sees less than it seems to.** `--once` drains the outbox
first and reads the age afterwards. A run that GitHub starts late therefore sends
the waiting rows and finds nothing old: **lateness alone does not fail it**, even
beyond the 30-minute threshold, and nothing else reports the delay. A broker that
refuses fails the run with exit 1, without waiting for the threshold. Exit 3 is left
for old rows that the drain could not take, such as rows another relay holds locked.

**Negative: the free plan has costs the test found (2026-12-13).** There is **no
replication** on the free tier: one instance with disk persistence, so a lost
instance is a lost stream. **Free databases that receive no requests are deleted
after about 30 days**, with an email warning at 15 days and another 7 days later,
and a restorable copy is kept. An idle relay run sends no Redis command, so if
nothing is ingested for 30 days the database goes with any events not yet read.
Accepted as a known cost with no mitigation now; the 15-day email is the only
alarm. The usage card disagrees with the chart (above), and the budget margin
is estimated, not measured, at 17 to 26 thousand of the 500 thousand commands a
month. The fallback's 30 MB is much smaller.

**Corrected 2026-12-29:** the inactivity deletion now has a mitigation. The `Watchdog`
workflow writes and deletes a test key twice a week (`docs/runbooks/watchdog.md`).
That this counts as activity is not confirmed by Upstash's documentation.

**The second keep-alive was dropped (2026-12-30), before it was set up.** It was a
Cloudflare Worker with an Upstash token that could run any command. Every relay run now
sends Redis a few commands, from the indexing consumer's step (ADR 0032), so it adds
little. What is lost: a keep-alive that does not depend on GitHub at all.

**Negative: a second place for secrets.** Neon and Upstash credentials now sit in
a GitHub Environment as well as in their providers' consoles and the developer's
gitignored `.env`. The guard `tests/unit/test_no_secret_is_committed.py` covers
the repository, and nothing covers the Environment.

**Negative: the paid answer was rejected, and it is the better one.** A background
worker is simpler and more reliable than a schedule. This record chooses against
it because of a constraint, and will be corrected in place if the constraint goes.

**Negative: that a failed run reaches the owner is not proved.** The emails are
enabled, and no failure has been seen to arrive. For a scheduled run GitHub
notifies whoever last edited the cron line, as its documentation says.

**Other files.** This record corrects ADR 0016 and ADR 0025 in place. It changes
no code. The unit's outcome is for `docs/BUILD-PLAN.md` and `CLAUDE.md` to carry
once the pull request merges.
