# Runbook: the watchdog

- **The files:** `.github/workflows/watchdog.yml` and `tools/watchdog.py`.
- **When:** daily at 13:17 UTC (GitHub may start it late), and by hand from `main`.

## What it checks

| Issue title | Opens when | What to do |
|---|---|---|
| `[RAG] Outbox backlog needs attention` | The oldest unpublished event is over 1 hour old, or `GET /outbox/backlog` does not answer after three tries. | Read the Relay runs, then Render and Neon. |
| `[RAG] The Relay workflow is not running` | The workflow is disabled, or no run has succeeded in 2 hours. A manual run counts. | Actions tab, `Relay`: enable it, or read the failed run. No runs at all: the Cloudflare trigger or its token (`relay-workflow.md`, section 5). A red run may be the indexing consumer's step while events are still being sent (`relay-workflow.md`, section 4). |
| `[RAG] The Consumer workflow is not running` | The same, for retrieval's `Consumer` workflow. | In the retrieval repository, Actions tab, `Consumer`. No runs at all: the Cloudflare trigger, its second cron line, or the token's access to that repository (`relay-workflow.md`, section 5). A red run may be one document that cannot be indexed: its log says which. |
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
  **not confirmed**. Every relay run also sends a few commands, from its second step. If the warning arrives, neither is enough.
- **Not covered:** the watchdog is scheduled too, so GitHub can drop or disable it and
  nothing says so; it only warns at 45 quiet days, using the last commit as a stand-in
  for GitHub's undefined "repository activity". No automatic commit resets the clock.
- **Not covered:** Neon's usage (needs an API key, not stored here; look at its usage
  page, 100 free compute hours a month) and Render's limits.
