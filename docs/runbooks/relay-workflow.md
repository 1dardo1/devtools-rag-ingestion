# Runbook: the relay workflow

- **Status:** The workflow exists and runs by hand only. There is no schedule yet.
- **For:** Carlos.
- **Where it comes from:** `docs/proposals/relay-workflow.md` and ADR 0027.
- **The file:** `.github/workflows/relay.yml`. It runs
  `python -m rag_ingestion.relay --once --alarm-after-minutes 30` on `main`.

## Ground rules

- **Never paste a credential into a chat, an issue, a pull request, a commit or a
  file in this repository.** That includes both URLs below, which contain passwords.
- The workflow refuses to run from any branch but `main`.

## 1. Create the Environment and its secrets (once)

In the repository on GitHub, Settings, Environments:

1. New environment, named exactly `relay`.
2. Under "Deployment branches and tags", choose "Selected branches and tags" and add
   `main`. This is the lock that keeps other branches away from the secrets.
3. Add two environment secrets, names exactly as written:
   - `DATABASE_URL`: Neon's direct URL for the production database, the same kind of
     value as in the `production` Environment.
   - `REDIS_URL`: the Upstash database's `rediss://` URL.
   The `relay` Environment does not share anything with `production`; enter both.

## 2. Before the first run

- ADR 0030's protocol check has passed: the relay's own client, over `rediss://`.
  The console test did not prove it.
- The Upstash database exists and `REDIS_URL` is set.

## 3. Run it by hand

Actions tab, workflow `Relay`, "Run workflow", branch `main`. Best done with an empty
outbox or one test document. Read the run's last log line, a JSON object with
`outcome`, `published`, `unpublished`, `oldest_unpublished_age_seconds` and
`duration_seconds`. Expect `outcome: ok` and `unpublished: 0`. Then confirm the entry
in Upstash's console (`XLEN documents.events`).

Run it a few times and note `duration_seconds`: it is what would justify changing the
10-minute timeout.

## 4. What each exit code means

| Code | `outcome` | Meaning | Look at |
|---|---|---|---|
| 0 | `ok` or `stopped` | The outbox was drained, or the run was asked to stop between batches. | Nothing. |
| 1 | `relay_failed` | A batch could not be sent or committed; it rolled back and its rows are still unpublished. | `error_class`, `cause_class`, `outbox_id` in the line. Client error text is withheld on purpose. |
| 2 | `bad_configuration` | The command could not start. | The Environment's secrets, and that `REDIS_URL` begins `redis://`, `rediss://` or `unix://`. The line names settings, never values. |
| 3 | `alarm_threshold_exceeded` | Events were sent, but the oldest one waiting is older than 30 minutes. | `unpublished` and `oldest_unpublished_age_seconds`, and `GET /outbox/backlog`. It clears on the first run after the oldest row is sent. |

If a run is cancelled at the 10-minute timeout no line is written. Nothing was
committed, and the next run sends the rows again.

## 5. Adding the schedule (a second pull request)

Only after step 3 has passed, and after the two open checks below. The pull request
adds this to `on:` and nothing else:

```yaml
  schedule:
    - cron: "3-58/5 * * * *"
```

A schedule runs only from `main`, so it cannot be tested from a branch.

## Open checks, which are Carlos's

- **Neon's compute allowance.** A connection every 5 minutes keeps the free compute
  awake nearly all day (ADR 0025: it suspends after 5 idle minutes). Check Neon's
  current plan limits before the schedule is enabled. If the allowance is too small,
  options are a longer interval or a paid always-on host (ADR 0027).
- **Failed-run emails.** In GitHub's notification settings, "Actions", email for
  failed workflows. For a scheduled run GitHub notifies whoever last edited the cron
  line, as documented. Until a failed run has reached the inbox, assume the alert is
  silent. A safe test: run the workflow by hand from a branch other than `main`; the
  first step fails and nothing touches the database.

## The 60-day rule

GitHub disables scheduled workflows in a public repository after 60 days without
repository activity, and the workflow's own runs do not count. Nothing fails when it
happens. **Set a calendar reminder every 50 days** to look at the workflow's page in
the Actions tab for a "disabled" banner, and at `GET /outbox/backlog`: an
`oldest_unpublished_age_seconds` that only grows is the sign. Re-enabling is one
click, and any commit to `main` resets the clock. This reminder is the only
mitigation; no monitor is built.

Related: a free Upstash database that receives no requests is deleted after about 30
days (ADR 0027).
