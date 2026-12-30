# Proposal: the scheduled workflow that runs the relay

- **Status:** Accepted (Carlos, 2026-12-13), with the answers recorded in "Decisions
  taken" below. **Built, and scheduled every 15 minutes**, not the 5 this body proposes
  (ADR 0027). The workflow now has a second step, the indexing consumer (ADR 0032).
- **Scope:** one new file, `.github/workflows/relay.yml`, which runs
  `python -m rag_ingestion.relay --once` every 5 minutes (ADR 0027), plus the
  GitHub Environment that holds its two secrets. It builds on ADR 0027, ADR 0028
  and ADR 0030, and on the command merged in #67, and does not revisit them.
- **Nothing here is code, and no workflow file exists yet.** Once approved, this
  becomes one pull request that adds the workflow and nothing else.

## Decisions taken (2026-12-13)

Carlos's answers to the questions at the end, in order:

1. **Environment:** a new `relay` Environment, holding `DATABASE_URL` and `REDIS_URL`.
   Carlos creates it and the secrets in GitHub's interface. Not `production`.
2. **Cadence:** `3-58/5 * * * *`, to be used by the second pull request. This file's
   `*/5` examples are superseded.
   **Changed on 2026-12-29:** every 15 minutes (ADR 0027). The minutes in force are in
   `.github/workflows/relay.yml`.
3. **Database role:** the owner's `DATABASE_URL` for now. A narrower role stays a
   known cost, recorded in ADR 0027.
4. **Timeout:** 10 minutes.
5. **Neon's compute allowance:** checked on 2026-12-29, and the reason for 15 minutes
   (ADR 0027).
6. **Activation:** two pull requests. This one adds the workflow without a schedule.
   The second adds the schedule after Carlos has run it by hand once, after the
   protocol check of ADR 0030 has passed and the Upstash database exists.
7. **The 60-day rule:** a calendar reminder only. **Superseded:** the `Watchdog`
   workflow warns at 45 days (`docs/runbooks/watchdog.md`).
8. **Notifications:** enabled on 2026-12-29. No failed run had been seen to arrive then.

The command line is `--once --alarm-after-minutes 30`, and the `relay` concurrency
group queues and never cancels, as proposed.

## What is being built

A workflow named `Relay`, started by a schedule and by hand. Each run checks out
`main`, installs the locked runtime dependencies, and runs the relay once. The
command drains the outbox into the `documents.events` stream on Redis, logs one
JSON line, and exits with a status the run turns into green or red (ADR 0027,
part 3). The workflow reads the repository and holds two secrets, and has no other
power.

## Preconditions: it must not be merged, or enabled, before these

1. **The protocol check passes.** ADR 0030 is not final until the relay's own
   client (`connect` in `infrastructure/redis/event_broker.py`) has spoken to the
   Upstash database over `rediss://`. The console test of 2026-12-12 and 13 proved
   the server, not the client. If the check fails, the broker or the adapter
   changes and this workflow would be written against the wrong thing.
2. **The Upstash database exists, and `REDIS_URL` is in the Environment** (below).
   The workflow would otherwise fail with exit 2 on every run.
3. **Carlos has run the dry run of decision 7**, by hand, before the schedule is
   trusted.

The pull request may be reviewed and merged earlier only if the schedule line
stays out of it; decision 7 says how.

## Decisions

### 1. Triggers: `schedule` every 5 minutes, and `workflow_dispatch` (needs approval)

```yaml
on:
  schedule:
    - cron: "*/5 * * * *"
  workflow_dispatch:
```

ADR 0027 chose the cadence. Three facts about GitHub's schedule shape the rest:

- **It is not a promise.** GitHub may start a run late or skip it, and community
  reports describe delays of hours. The workflow cannot fix that, so it does not
  try: the alarm of decision 4 is the defence, and ADR 0027 already names the
  latency as a cost.
- **A schedule only runs from the default branch**, so `main` is the only code the
  schedule ever runs. A pull request cannot test the schedule, only the manual
  trigger.
- **`*/5` and GitHub's load.** Minute multiples of 5 are the busiest instants of
  the hour. A less round cadence (`3-58/5`) would be less often delayed. This is a
  guess from reports, not a measurement, and it is a question below, not a
  decision.

**Rejected: an external scheduler calling `workflow_dispatch` through the API.** It
is steadier than GitHub's own cron, but it needs a second account and a token able
to start workflows, which is a new secret and a new dependency for a gain nobody
has measured. **Reversed on 2026-12-30:** the gain was measured, and Carlos approved it
(ADR 0027).

### 2. One run at a time: a `concurrency` group that queues, never cancels (needs approval)

```yaml
concurrency:
  group: relay
  cancel-in-progress: false
```

A run that is slow must not be killed by the next one: cancelling it mid-batch
discards a transaction that was about to commit and republishes its rows (safe,
since delivery is at-least-once, but wasteful). With `cancel-in-progress: false`
the next run waits. GitHub keeps **at most one** waiting run per group and replaces
an older waiting run with a newer one, which is what is wanted here: a queue of
five stale runs would add nothing.

ADR 0028's `FOR UPDATE SKIP LOCKED` already stops two overlapping runs from
publishing a row twice in the common case. The group is the first lock and the row
lock is the second, and neither relies on the other. The manual trigger shares the
group, so a person pressing the button during a scheduled run waits too.

**Rejected: `cancel-in-progress: true`.** It is what `ci.yml` does for pull
requests, where a newer push makes the older answer irrelevant. Here the older run
may be the one holding the work.

**Rejected: no group, relying on `SKIP LOCKED` alone.** It works, but then a slow
Redis would put several runners on the same locked batch, each spending its
minutes waiting for retries.

### 3. A GitHub Environment named `relay`, holding two secrets (needs approval)

The job declares `environment: relay`. The Environment holds:

| Secret | What it is |
|---|---|
| `DATABASE_URL` | Neon's direct URL for the production database. The same kind of value the `production` Environment holds for the `Migrate` workflow. |
| `REDIS_URL` | Upstash's `rediss://` URL, which carries the database's password. |

Names only. **No value is written in any file, comment, ADR, pull request or
log**, and the guard in `tests/unit/test_no_secret_is_committed.py` stays
unmodified and passing. The values are entered by Carlos in GitHub's interface.

The Environment's "deployment branches" rule, set in the interface and not in the
repository, restricts it to `main`, as `migrate.yml` explains for `production`.
The workflow also refuses a manual run from another branch, with the same first
step `migrate.yml` uses, so a dropdown choice cannot run unmerged code against
the production database.

**Rejected: reuse `production`.** It would work with one fewer thing to create,
but then `Migrate` can read the Redis password and `Relay` can read nothing it
needs less than the database: two workflows with different jobs sharing one
blast radius. A second Environment costs five minutes of clicking.

**Rejected: repository-level secrets.** Any workflow in the repository, including
one added in a pull request, could read them. An Environment with a branch rule
is the lock `migrate.yml` already relies on.

**Open (question 3):** whether `DATABASE_URL` should be the same database role as
`Migrate`'s. The relay needs `SELECT` and `UPDATE` on `outbox` only, and the API's
role is the owner. A narrower role is better and is also a decision about the
database, so this proposal does not take it.

### 4. The command line, the alarm and the timeout (needs approval)

```yaml
run: uv run --no-sync python -m rag_ingestion.relay --once --alarm-after-minutes 30
timeout-minutes: 10
```

- **`--alarm-after-minutes 30`**, passed explicitly even though it is the default
  (Carlos, 2026-12-12). A reader of the workflow should see the threshold without
  opening `relay.py`, and a change of default in the command should not silently
  change an alert. It sits well above the 5-minute cadence plus GitHub's usual
  lateness; a delay beyond 30 minutes is a false alarm, as ADR 0027 records.
- **`timeout-minutes: 10`.** A normal run lasts seconds. The worst bounded case is
  one failing row: 1, 2 and 4 seconds of waiting, then the run fails (ADR 0028).
  A large backlog is the other long case, and 100 rows a batch drains quickly
  against a healthy Redis. Ten minutes is twice the cadence, so a stuck connection
  cannot hold the group past two schedule slots. The `Migrate` workflow also uses
  10. **A guess, not a measurement**: the log line's `duration_seconds` is what
  would justify changing it after the first week.

  What a timeout does: the job is cancelled, the process gets a termination
  signal (the command stops between batches on SIGTERM and SIGINT) and is then
  killed, the open transaction is never committed, and the rows stay unpublished.
  The next run sends them again. That is the at-least-once trade ADR 0028 made.
  **Unverified:** how long GitHub waits between the signal and the kill.

### 5. How Python and `uv` are set up: mirror `ci.yml` (needs approval)

Same pinned actions and tool version as `ci.yml` and `migrate.yml`, copied
verbatim from them in the pull request, not retyped:

- `actions/checkout` at the commit `ci.yml` pins, with
  `persist-credentials: false` (nothing here pushes).
- `astral-sh/setup-uv` at the commit `ci.yml` pins, `version: "0.12.10"`.
- `uv sync --locked --no-dev`, which also fetches Python 3.14 from
  `.python-version` and the contracts package from its pinned Git tag. The runner
  has `git`, so the build-stage caveat of the `Dockerfile` does not apply.
- `uv run --no-sync` for the command, as `migrate.yml` does, so nothing resolves
  at run time.
- `permissions: contents: read`, as in both existing workflows.

**Rejected: running the relay from the container image.** It would need the image
built and stored somewhere on every schedule tick, or pulled from a registry the
project does not have. The locked install is small enough that its time is worth measuring before it is worth avoiding.

**Rejected: caching the virtual environment.** Principle 10: not before
measurement. The install time is in the first run's log; add the cache only if it
is what the minutes go on.

The `Revision before` pattern of `migrate.yml` is not copied: the relay is not
changing a schema and one JSON line per run is already its record.

### 6. The exit codes, and what a red run means (not a decision; stated so the alert is legible)

| Code | Outcome in the JSON line | Meaning | First thing to look at |
|---|---|---|---|
| 0 | `ok` or `stopped` | The outbox was drained, or the run was asked to stop between batches. | Nothing. |
| 1 | `relay_failed` | A batch could not be sent or committed, or a connection could not be opened. The batch rolled back; its rows are unpublished. | `error_class`, `cause_class` and `outbox_id` in the line. The text of a client's error is withheld on purpose. |
| 2 | `bad_configuration` | The command could not start: a setting is missing or unusable. The line lists setting names, never values. | The Environment's secrets, and whether `REDIS_URL` has a `redis`, `rediss` or `unix` scheme. |
| 3 | `alarm_threshold_exceeded` | The run sent what it could, and the oldest event still waiting is older than 30 minutes. | `unpublished` and `oldest_unpublished_age_seconds`, and `GET /outbox/backlog`. |

A red run therefore always means one of two things: **the relay cannot do its job
(1, 2), or it did it and events are still too old (3)**. Exit 3 is the case where
nothing crashed: it usually follows a long GitHub outage of the schedule or a
backlog the relay is draining slowly, and it clears itself on the first run after
the oldest row is sent.

An empty outbox is a green run. A run that never started is not red at all, which
is the residual hole below.

**One caveat to check on the first run:** a connection that cannot be opened
before the first batch (Neon waking, a wrong host) is caught by the command and
reported as exit 1. Whether psycopg waits for the whole `timeout-minutes` on an
unreachable host, rather than failing sooner, was not measured; if it does, the
run is cancelled at 10 minutes and the line is never written. Adding a connect
timeout to the command would be a code change and a proposal of its own.

### 7. A safe first activation: a dry run before the schedule (needs approval)

`workflow_dispatch` is in the file from the start, so the first run is a person's.

1. **The pull request lands without the `schedule:` block**, with only
   `workflow_dispatch`. Merged, it does nothing by itself.
2. Carlos runs it by hand from the Actions tab, on `main`, with an empty outbox
   or a single test document ingested for the purpose. He reads the log line:
   `outcome: ok`, `published` equal to what he expects, `unpublished: 0`.
3. He checks the entry in Upstash's console (`XLEN documents.events`), which is
   also the moment ADR 0030's protocol check is confirmed in the real workflow.
4. A second pull request adds the `schedule:` block. It is one line, and the first
   scheduled run is then the third run of the same code.

**A dry run that publishes nothing is not offered.** The command has no
`--dry-run` flag, and adding one is a change to the relay and an approval of its
own. The alternative above is a real run against a controlled outbox.

**Rejected: shipping the schedule and the file together.** If anything is wrong,
the first sign is a red run five minutes after merge, repeated every five minutes
until someone reads it.

### 8. Keeping the schedule alive: the 60-day rule (not decided here; options named)

GitHub disables scheduled workflows in a public repository after 60 days without
repository activity (ADR 0027). The workflow's own runs do not count as activity.
Nothing fails when that happens. **The one thing that can be said now is how to
notice:**

- **Look at the Actions tab.** A disabled scheduled workflow shows a banner on its
  page and its run list stops. GitHub is also documented to email a notice when it
  disables one, but **that email was not verified** and may go to whoever last
  edited the cron line.
- **`GET /outbox/backlog`** shows `oldest_unpublished_age_seconds` growing without
  bound, which is the only signal that does not depend on GitHub.
- **Re-enabling** is one click, and pushing any commit to the default branch
  resets the clock.

**Rejected here: a keep-alive step that commits to the repository, or a second
workflow that calls the API to re-enable this one.** Both make a workflow write to
the repository or hold a token that can edit workflows, which is the opposite of
`contents: read`, to solve a problem that a calendar reminder or an external
monitor on the endpoint (ADR 0027, not evaluated) also solves. If Carlos wants
either, it is a separate proposal.

### 9. Whether a failed run reaches Carlos (unverified; a question, not a decision)

ADR 0027 records that this was not checked, and it still is not. What is known is
what to check, in GitHub's notification settings: "Actions" under Notifications,
with email on for "Failed workflows only" (and, for a scheduled run, the
notification goes to the user who last modified the cron expression, as GitHub's
documentation describes it, which would be whoever merges the workflow).
**Until Carlos has seen a failed run arrive in his inbox, assume the alert is
silent.** A deliberate way to test it: run the workflow by hand from a branch
that is not `main` and let the refusal step of decision 3 fail it. That proves
the mail without touching the database.

## Costs this workflow adds, not decided here

- **A run every 5 minutes keeps Neon's compute awake nearly all day.** ADR 0025
  records that Neon suspends after 5 idle minutes, and a connection every 5
  minutes is the opposite of idle. Whether the free plan's monthly compute
  allowance covers that was **not checked** and must be, against Neon's current
  pricing page, before the schedule is enabled. If it does not, the options are a
  lower cadence (a longer interval, at the price of more latency) or the paid
  Render worker ADR 0027 already names as the clean way out.
- **Upstash receives no command from an idle run** (ADR 0027), and an unused free
  database is deleted after about 30 days. This workflow does not change that.
- **GitHub's minutes are free for a public repository.** ADR 0027 depends on that.
  If the repository ever goes private the cost is 288 runs a day.

## What this does NOT include

- **Redis and the relay in `compose.yaml`** and the CI job that asserts them: a
  separate proposal, `docs/proposals/compose-relay.md`.
- **A change to the relay's code**: no new flag, no connect timeout, no dry-run
  mode.
- **An external monitor on `GET /outbox/backlog`**, which would close ADR 0027's
  residual hole and is not evaluated.
- **The outbox retention command**, and anything about Retrieval's consumption.
- **A change to any ADR.** ADR 0027 already says what this workflow is. If Carlos
  approves a different cadence or a different Environment, the pull request
  corrects ADR 0027 in place, as `COLLABORATION.md` section 8 asks.

## Test plan

- **Before merge:** the workflow file is read by `actionlint` if Carlos accepts a
  local run of it (it is not a dependency of the project), and by reading it
  against `ci.yml` and `migrate.yml`. `uv run ruff format --check .` and the unit
  suite are unaffected, since the pull request has no Python.
- **After merge, with no schedule:** the manual run of decision 7, from `main`.
- **After the schedule is added:** the first three scheduled runs are read by hand,
  for `duration_seconds`, the exit status and the log line's shape.
- **Not testable here:** GitHub's scheduler itself, the email, and anything that
  needs the secrets. Only the first manual run proves the Environment is wired.

## Why this way (teaching notes)

- **The pattern is a scheduled batch job with a dead-man alarm.** Look up
  "cron job monitoring" and "dead man's switch". The usual shape is a job that pings
  a monitor when it works, so silence is the alarm. This design inverts it: the job
  is silent when it works and loud when the data is old, which measures the harm and
  not the heartbeat, and is why the hole in decision 8 exists.
- **A `concurrency` group is a named mutex across runs**, like `lock` or
  `SemaphoreSlim` in C#, except it spans processes and queues at most one waiter.
- **A GitHub Environment is a scoped secret store with a gate**, closer to a Key
  Vault access policy than to a plain config setting.
- **What this choice makes easy:** a free relay that needs no server, and a
  one-click move to an always-on host later, since the command has two modes. **What
  it makes hard:** anything that needs latency under a few minutes, and certainty
  that the schedule ran.

## Questions for the reviewer

1. **Environment:** a new `relay` Environment, or reuse `production`? (Decision 3.)
2. **Cadence:** `*/5 * * * *`, or an off-round one such as `3-58/5 * * * *` to dodge
   the busiest instants? (Decision 1.)
3. **Database role:** is a narrower role for the relay in scope, or the owner's URL
   for now? (Decision 3.)
4. **Timeout:** 10 minutes, or shorter? (Decision 4.)
5. **Neon's compute allowance:** will Carlos check it before the schedule is
   enabled, or does he accept the risk? (Costs.)
6. **Activation:** is the two-pull-request order of decision 7 acceptable, with the
   schedule added only after a manual run and the protocol check?
7. **The 60-day rule:** a calendar reminder is the only mitigation proposed. Is that
   enough, or should an external monitor on `GET /outbox/backlog` be evaluated?
8. **Notifications:** will Carlos check that failed runs reach him, and tell the
   result so ADR 0027 can be corrected?
