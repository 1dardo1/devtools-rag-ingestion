# Runbook: the watchdog

- **The files:** `.github/workflows/watchdog.yml` and `tools/watchdog.py`.
- **When:** daily at 13:17 UTC (GitHub may start it late), and by hand from `main`.

## What it checks

| Issue title | Opens when | What to do |
|---|---|---|
| `[RAG] Outbox backlog needs attention` | The oldest unpublished event is over 1 hour old, or `GET /outbox/backlog` does not answer after three tries. | Read the Relay runs, then Render and Neon. |
| `[RAG] The Relay workflow is not running` | The workflow is disabled, or no scheduled run has succeeded in 6 hours. A manual run does not count. | Actions tab, `Relay`: enable it, or read the failed run. A red run may be the indexing consumer's step while events are still being sent (`relay-workflow.md`, section 4). |
| `[RAG] GitHub will soon disable the scheduled workflows` | No commit on `main` for 45 days. | Merge a real change. If already disabled, press "Enable workflow". |
| `[RAG] The Redis keep-alive failed` | The Monday or Thursday job did not succeed. | Read its log (error class only), then Upstash's console. |

The issue mentions you, gets a comment each time it still fails, and closes on a pass.

## Email, Upstash and limits

- GitHub sends the email, if your notification settings have email on for "Participating,
  @mentions and custom". A Gmail filter `from:(notifications@github.com) subject:(RAG)`
  can label it. Neither the delivery nor the filter has been seen working yet.
- Upstash's FAQ: free databases "that receive no requests are deleted after about 30
  days of inactivity", warned by email at about 15. It does not say which requests
  count, so that a `SET` and `DEL` of `watchdog:keepalive` twice a week are enough is
  **not confirmed**. If the warning arrives, they are not.
- **Not covered:** the watchdog is scheduled too, so GitHub can drop or disable it and
  nothing says so; it only warns at 45 quiet days, using the last commit as a stand-in
  for GitHub's undefined "repository activity". No automatic commit resets the clock.
- **Not covered:** Neon's usage (needs an API key, not stored here; look at its usage
  page, 100 free compute hours a month) and Render's limits.

## A second keep-alive, outside GitHub

A Cloudflare Worker, `tools/cloudflare-keepalive/worker.js`, writes and deletes
`cloudflare:keepalive` through Upstash's REST API on Wednesdays and Saturdays, so the
database still gets requests if GitHub disables or drops its schedules. Everything below
is done in a browser, a tablet's included. **The repository file is not deployed
automatically:** after it changes, paste it again.

Read on vendor pages on 2026-12-29, not tried on an account:

- Workers Free: 5 Cron Triggers per account, 10 ms of CPU per run, 50 outgoing requests
  per run. Cloudflare's product page says "no credit card required". This uses one
  trigger and one request. Do not accept a paid plan if a screen offers one.
- Upstash's Read-Only token permits only reads, so the Worker needs the **Standard**
  token, which can run any command on the database.
- **Not confirmed:** that these requests reset Upstash's inactivity clock, the exact
  dashboard labels, and that a thrown error shows as a failed run.

### Set it up

1. Sign up or in at `dash.cloudflare.com`.
2. **Workers & Pages**, **Create application**, **Start with Hello World**. Name it
   `upstash-keepalive` and **Deploy**.
3. **Edit code**. Delete everything, paste the whole of `worker.js`, **Deploy**. The
   preview may complain that there is no `fetch` handler: that is intended.
4. The Worker's **Settings**, **Domains & Routes**: disable the `workers.dev` route and
   the Preview URLs. A scheduled Worker needs no address.
5. In the Upstash console, open the database, **Connect**, tab **REST**.
6. **Settings**, **Variables and Secrets**, **Add**, type **Secret**, twice:
   `UPSTASH_REDIS_REST_URL` (starts with `https://`) and `UPSTASH_REDIS_REST_TOKEN`
   (Read-Only switch off). Copy each value without quotes, then **Deploy**. They go
   nowhere else: not a chat, not the repository, not the code.

### Add the cron and test it

The documentation shows no button to run a cron by hand, so test with a short one.

1. **Settings**, **Triggers** (or **Trigger Events**), **Cron Triggers**, add
   `*/5 * * * *`.
2. A change takes up to 15 minutes to apply, and a new Worker's events up to 30 to show.
3. **Settings**, **Trigger Events**, **View events**: a run must show success. The
   Worker's logs must show `keep-alive: ok`.
4. **Edit** that trigger to `41 10 * * WED,SAT` (UTC). Use the day names: Cloudflare
   numbers Sunday as 1, unlike GitHub. Check that only this one trigger is left.

### When it fails

The run shows as failed in **View events**, and the logs show one of these:

| Message | What to do |
|---|---|
| `a binding is missing or the URL is not https` | Check the two secrets' names and the URL, then **Deploy**. |
| `Upstash answered HTTP 401` | The token is wrong or was revoked. Set it again. |
| `Upstash answered HTTP` and another number, or `no readable reply` | Check in Upstash's console that the database exists and is not restarting. |
| `Upstash refused a command` | Usually the Read-Only token. Use the Standard one. |

**Nothing here sends an email.** Look at **View events** now and then. Upstash's
inactivity warning, if it ever arrives, means that neither keep-alive is working.

### Rotate the token

There is no separate reset for the REST token: resetting the database's **password** in
Upstash revokes it. That **also changes `REDIS_URL`**, and the database restarts.

1. Upstash console, the database, reset the password.
2. In GitHub, **Settings**, **Environments**, `relay`: update `REDIS_URL`.
3. In Cloudflare, edit `UPSTASH_REDIS_REST_TOKEN` and **Deploy**.
4. Run `Relay` and `Watchdog` by hand from `main`, and test the Worker as above.
5. Update any local `.env` that holds the old URL.
