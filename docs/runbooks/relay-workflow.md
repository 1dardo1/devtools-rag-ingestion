# Runbook: the relay workflow

- **Status:** The workflow is scheduled every 15 minutes, which GitHub does not
  guarantee, and runs by hand. Both of its steps have done real work.
- **For:** Carlos.
- **Where it comes from:** `docs/proposals/relay-workflow.md` and ADR 0027.
- **The file:** `.github/workflows/relay.yml`. It runs, on `main`, in two steps of one
  job: `python -m rag_ingestion.relay --once --alarm-after-minutes 30`, then
  `python -m rag_ingestion.indexing_consumer --once` (ADR 0032). Each runs even if the
  other failed; the run is red if either did, so **first see which step failed**.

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

## 2. What has been proved

- The Upstash database exists and `REDIS_URL` is set.
- The first manual run, 2026-12-29 (GitHub Actions run 52477764288), succeeded over
  `rediss://` with the relay's own client: `outcome` ok, `published` 3, `unpublished`
  0, 2.6 s. It exercises `XADD` only (ADR 0030).
- The consumer's step read and recorded reports through the same client on 2026-12-30
  (run 52740145975: `read` 34, `applied` 34, 14.4 s), which exercises the consumer group
  too.

## 3. Run it by hand

Actions tab, workflow `Relay`, "Run workflow", branch `main`. It is safe at any time: runs
queue and never overlap. Each step ends with one JSON line:

- `Run the relay once`: expect `outcome` `ok` and `unpublished` 0. `published` is how many
  events it sent.
- `Record indexing reports`: expect `outcome` `ok`. `applied` is how many documents changed
  status. The other counts are repeats and oddities, and none of them fails the run
  except `undecodable`.

**To take new documents all the way,** run `Relay`, then the retrieval repository's
`Consumer` workflow, then `Relay` again: the first sends the events, the second indexes,
and the third records the results. `GET /documents/{document_id}` then says `indexed` or
`failed`. For a `failed` one, the `indexing failed` line of the second step holds the
`reason`.

## 4. What each exit code means

The relay step, `Run the relay once`:

| Code | `outcome` | Meaning | Look at |
|---|---|---|---|
| 0 | `ok` or `stopped` | The outbox was drained, or the run was asked to stop between batches. | Nothing. |
| 1 | `relay_failed` | A batch could not be sent or committed; it rolled back and its rows are still unpublished. | `error_class`, `cause_class`, `outbox_id` in the line. Client error text is withheld on purpose. |
| 2 | `bad_configuration` | The command could not start. | The Environment's secrets, and that `REDIS_URL` begins `redis://`, `rediss://` or `unix://`. The line names settings, never values. |
| 3 | `alarm_threshold_exceeded` | Events were sent, but the oldest one waiting is older than 30 minutes. | `unpublished` and `oldest_unpublished_age_seconds`, and `GET /outbox/backlog`. It clears on the first run after the oldest row is sent. A run that is merely late does not cause it: the age is read after the drain. |

If a run is cancelled at the 10-minute timeout no line is written. Nothing was
committed, and the next run sends the rows again.

The second step, `Record indexing reports`:

| Code | `outcome` | Meaning | Look at |
|---|---|---|---|
| 0 | `ok` | Every report read was dealt with. Also when there is nothing to read: the first run creates the empty stream `documents.indexing` and its group. | Nothing. |
| 1 | `undecodable_entries` | An entry could not be decoded. The others were applied; this one stays pending and fails **every** run. | The `entry cannot be decoded` lines, which carry `entry_id`. See below. |
| 1 | `failed` | Redis or PostgreSQL failed. Nothing unacknowledged is lost; the next run retries it. | `error_class`, `cause_class`. |
| 2 | `bad_configuration` | The command could not start. | The Environment's secrets. |

### An entry that cannot be decoded

In Upstash's console, with the `entry_id` from the log:

```
XRANGE documents.indexing <entry_id> <entry_id>
```

If it is a valid report from a newer version of the contracts package, do **not**
acknowledge it: move the pin in ingestion, and a later run applies it. If it is broken,
acknowledge it by hand:

```
XACK documents.indexing ingestion <entry_id>
```

It answers `1`. The report is then never applied, so its document, if the entry names
one, stays `pending`. `XPENDING documents.indexing ingestion - + 10` lists what is
still waiting.

## 5. The schedule

```yaml
  schedule:
    - cron: "4-59/15 * * * *"
```

A schedule runs only from `main`, so it cannot be tested from a branch. **GitHub does not
guarantee schedules:** a run can start late or not at all. `GET /outbox/backlog` says
whether anything is waiting, and a run by hand always works.

**The alarm and the schedule.** The threshold is 30 minutes, two intervals. `--once`
reads the age after draining, so a run GitHub delays past the threshold sends the
rows and stays green. A green run does not mean the runs are on time.

## Checks

- **Neon's compute allowance: checked on 2026-12-29.** Free plan, 100 compute hours
  and 1 GB of storage per project, compute 0.25 to 2 CU, 0.04 CU-hours used since
  1 December. By **estimate**, at 0.25 CU and without API traffic, a month costs about
  180 CU-hours at 5 minutes, 94 at 10 and 60 at 15, so the schedule is 15 (ADR 0027).
  **To do:** look at Neon's usage page some days after the schedule started and compare.
- **Failed-run emails: enabled on 2026-12-29.** For a scheduled run GitHub notifies
  whoever last edited the cron line, as documented. No failed run has yet been seen
  to arrive. A safe test: run the workflow by hand from a branch other than `main`;
  the first step fails and nothing touches the database.

## The 60-day rule

GitHub disables scheduled workflows in a public repository after 60 days without
repository activity. Nothing fails when it happens. The `Watchdog` workflow warns at
45 days without a commit on `main`, and checks the relay daily
(`docs/runbooks/watchdog.md`).

Related: a free Upstash database that receives no requests is deleted after about 30
days (ADR 0027).
