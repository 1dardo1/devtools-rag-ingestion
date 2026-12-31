# Runbook: the relay workflow

- **Status:** Both steps of the workflow have done real work. The Cloudflare trigger of
  section 5 is set up and has started the workflow every 30 minutes since 2026-12-30.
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

## 5. What starts it

**A Cloudflare Worker, every 30 minutes**, at minutes 6 and 36:
`tools/cloudflare-relay-trigger/worker.js` asks GitHub to run the workflow. GitHub's own
schedule stays in the file as a fallback, but it created only 3 of its first 121 runs
(ADR 0027). The Worker's first run was at 16:36 UTC on 2026-12-30, and it has missed none
of the 34 due by 09:06 UTC on 2026-12-31. `GET /outbox/backlog` says whether anything is
waiting, and a run by hand always works.

**The repository file is not deployed automatically:** after it changes, paste it again.

### Start retrieval's consumer too

**Not set up yet.** The same Worker can start the `Consumer` workflow of
`devtools-rag-retrieval`, at minutes 16 and 46, so that new documents are indexed without
a person. About ten minutes, in this order:

1. **Check that Upstash counts deliveries**, because the consumer's limit on attempts
   relies on it (retrieval ADR 0010). In Upstash's console, the database's **CLI** tab,
   one line at a time:

   ```
   XGROUP CREATE check:deliveries g 0 MKSTREAM
   XADD check:deliveries * a b
   XREADGROUP GROUP g c COUNT 1 STREAMS check:deliveries >
   XREADGROUP GROUP g c COUNT 1 STREAMS check:deliveries 0
   XPENDING check:deliveries g - + 10
   ```

   The last answer ends with the number of deliveries. **It must be 2.** If it is not,
   stop here and say so. Then copy the entry's id, the first value of that answer, into
   `XCLAIM check:deliveries g c 0 <id> RETRYCOUNT 7 JUSTID`, repeat the `XPENDING` line,
   and check that it now says 7. Finish with `DEL check:deliveries`.
2. **Let the token start it.** In GitHub: Settings, Developer settings, Personal access
   tokens, Fine-grained tokens, `relay-trigger`, **Edit**. Under **Repository access**
   add `devtools-rag-retrieval`, and **Update**. Do not press **Regenerate**: the token
   stays the same, so nothing changes in Cloudflare.
3. **Paste the new code.** In Cloudflare, `relay-trigger`, **Edit code**: delete
   everything, paste the whole of `worker.js`, **Deploy**.
4. **Add the second time.** **Settings**, **Triggers**, **Cron Triggers**, add
   `16,46 * * * *`, written exactly like that: the code compares it. Keep `6,36 * * * *`.

**Check it:** after the next minute 16 or 46, the Actions tab of the retrieval repository
shows a new, green `Consumer` run. If `Relay` runs then instead, the cron line is not
written as above.

### Create the GitHub token

It can start, cancel and delete workflow runs of the repositories it is given, `Migrate`
included. It cannot read the secrets or change code.

1. Open
   <https://github.com/settings/personal-access-tokens/new?name=relay-trigger&target_name=1dardo1&expires_in=365&actions=write>.
   It fills in the name, the expiry (a year) and the permission. If the page is empty, go
   to Settings, Developer settings, Personal access tokens, Fine-grained tokens, Generate
   new token, and fill them in.
2. **Repository access**: "Only select repositories", and choose
   `devtools-rag-ingestion`, and `devtools-rag-retrieval` for the consumer.
3. **Permissions**: check that `Actions` says **Read and write**. GitHub adds `Metadata`,
   read-only. Nothing else.
4. **Generate token** and leave the page open: it is shown once. Put a reminder in the
   calendar a week before it expires.

### Create the Worker

1. At `dash.cloudflare.com`: **Workers & Pages**, **Create application**, **Start with
   Hello World**. Name it `relay-trigger` and **Deploy**. Do not accept a paid plan.
2. **Edit code**. Delete everything, paste the whole of `worker.js`, **Deploy**. The
   preview may complain that there is no `fetch` handler: that is intended.
3. **Domains**, a tab at the top beside **Settings**: disable the `workers.dev` route and
   the Preview URLs. A scheduled Worker needs no address. (Seen on 2026-12-30.
   Cloudflare's documentation still says **Settings**, **Domains & Routes**.)
4. **Settings**, **Variables and Secrets**, **Add**, type **Secret**, name
   `GITHUB_TOKEN`, paste the token, **Deploy**. It goes nowhere else.
5. **Settings**, **Triggers**, **Cron Triggers**, add `6,36 * * * *`, and the consumer's
   line above. Cloudflare uses UTC
   and a change takes up to 15 minutes to apply.

**Check it:** after the next minute 6 or 36, the Actions tab shows a new `Relay` run,
started by hand as far as GitHub can tell (`workflow_dispatch`), and it is green. The
Worker's **Settings**, **Trigger Events**, **View events** shows a success.

### When the trigger fails

The Worker's logs show one of these, after `relay trigger:` or `consumer trigger:`. Nothing sends an email: the watchdog opens an issue
once no run has succeeded for 2 hours, when it next runs.

| Message | What to do |
|---|---|
| `the GITHUB_TOKEN secret is missing` | Check the secret's name, then **Deploy**. |
| `GitHub answered HTTP 401` | The token expired or was revoked. Make a new one and replace the secret. |
| `HTTP 403` or `HTTP 404` | The token lacks `Actions: write`, or does not include that repository. |
| `HTTP 422` | Check in the Actions tab that the workflow is enabled. |
| `no reply from GitHub`, or another number | Usually passes by itself. See githubstatus.com. |

**To undo it,** delete the Worker and revoke the token. GitHub's schedule goes on as before.

**The alarm.** The threshold is 30 minutes. `--once` reads the age after draining, so a
late run sends the rows and stays green. A green run does not mean the runs are on time.

## Checks

- **Neon's compute allowance: checked on 2026-12-29.** Free plan, 100 compute hours
  and 1 GB of storage per project, compute 0.25 to 2 CU, 0.04 CU-hours used since
  1 December. By **estimate**, at 0.25 CU and without API traffic, a month costs about
  60 CU-hours at 15 minutes and 30 at 30 (ADR 0027). **To do:** look at Neon's usage page
  a week after the trigger starts and compare.
- **Failed-run emails: enabled on 2026-12-29.** For a scheduled run GitHub notifies
  whoever last edited the cron line, as documented. No failed run has yet been seen
  to arrive. A safe test: run the workflow by hand from a branch other than `main`;
  the first step fails and nothing touches the database.

## The 60-day rule

GitHub disables scheduled workflows in a public repository after 60 days without
repository activity. Nothing fails when it happens, and the Cloudflare trigger would
probably be refused too, since the workflow itself is disabled (not confirmed). The `Watchdog` workflow warns at
45 days without a commit on `main`, and checks the relay daily
(`docs/runbooks/watchdog.md`).

Related: a free Upstash database that receives no requests is deleted after about 30
days (ADR 0027).
