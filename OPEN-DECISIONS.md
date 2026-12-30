# Open decisions

**What this is.** Everything that is not finished in this repository and needs a
choice or a check, in plain language: what the problem is, what it costs to leave
alone, and who can decide it.

[`docs/adr/`](docs/adr/) records decisions already *made*, and
[`docs/ROADMAP.md`](docs/ROADMAP.md) the work in order. The items this file used to
open with are settled: the public deployment (ADR 0025), the relay (ADRs 0027 to 0030)
and how its silence is read (ADR 0027).

Last updated: 2026-12-30. Numbers 4.1 to 5.4 are kept because other files cite them.

---

## 1. The outbox table is never cleaned

**Waiting on Carlos.** A row that has been sent stays in the `outbox` table for ever, on
a free database. Carlos accepted three points in principle on 2026-12-12: delete sent
rows, after 30 days, with a separate command. The rest is
[ADR 0031](docs/adr/0031-published-outbox-rows-are-deleted-after-thirty-days.md), still
**Proposed**: the command's name and options, the batch size, the port and use case, and
the dry run. How and when it would run is not proposed yet.

**Cost of waiting:** low. A row takes about 1 KB (measured on a local PostgreSQL).

## 2. The relay depends on a schedule nobody guarantees

GitHub does not guarantee that a scheduled run starts on time, or at all. A document
waits for the next run, and `Relay` can be run by hand. The rejected alternatives are in
[ADR 0027](docs/adr/0027-the-relay-runs-as-a-scheduled-command-and-its-silence-is-measured-by-backlog-age.md);
its paid one, an always-on worker, needs only a change of host.

## 3. Things only a person can check

| Check | Why |
|---|---|
| Neon's usage page, some days into the schedule | The estimate is 60 of 100 free compute hours a month. It has not been compared with a real figure. |
| That a failed run's email arrives | Emails are enabled. None had been seen to arrive on 2026-12-29. |
| That the keep-alive requests count for Upstash | It deletes free databases left unused for about 30 days, and does not say which requests count. |
| Upstash's command chart against the relay's own count | On 2026-12-13 its usage card disagreed with its chart, and nobody knows why (ADR 0027). |

---

## 4. Decisions waiting on Carlos, smallest first

None of them blocks anything.

### 4.1 A health endpoint

The compose stack and Render check whether the service is alive by asking for
`/openapi.json`, the route that serves the API's description. It works, but it cannot see
a broken database, and that route could be turned off for unrelated reasons.

**What it would take:** a few lines and a test. It is an addition to the public API, so it
needs approval. If it touches the database, Render's probe must not use it, or it would
keep Neon awake (ADR 0027).

### 4.2 Should the two `413` refusals share a status code?

`document_too_large` is the domain's 5 MiB rule. `request_too_large` is a request refused
before it is read. Both answer `413` and the `code` field tells them apart. That is what
the field is for, but a client that looks only at the status cannot distinguish them, so
it is worth a confirmation.

### 4.3 The strict reading of "no secrets in the repository"

[`docs/BUILD-PLAN.md`](docs/BUILD-PLAN.md) asks that no password, key **or connection
string** be written down. A connection string *is* written down, in `compose.yaml` and
`.env.example`, naming a local database with no password. It was read as "no secret". The
stricter reading would stop `docker compose up` from working on a clean machine until
someone creates a file first.

### 4.4 Make the two other CI jobs required

CI has three jobs. Only `Lint, types, tests` can block a merge (read from the `main`
ruleset on 2026-12-30). `Image builds and starts` and `Compose starts the stack` report
their result and nothing enforces it. Render does wait for every check before it deploys.
**Only Carlos can change this**, in GitHub's settings.

### 4.5 A duplicated fixture in two test files

The setup that restores the logging configuration after a test exists in both
`tests/unit/test_observability.py` and `tests/unit/test_body_cap_wiring.py`. The tidy fix
is a shared file. It edits existing tests, which needs approval. Minor.

### 4.6 A narrower database user for the scheduled commands

The relay and the indexing consumer connect with the owner's `DATABASE_URL`. A user that
can only do what they need would limit the damage of a leak. A known cost, recorded in
ADR 0027.

---

## 5. Deferred on purpose, with the trigger written down

### 5.1 A secret scanner

A test searches every file for credential-shaped text. **It only finds shapes it knows**,
and it does not read git history. A scanner such as gitleaks does both, and was declined
twice as one more tool to pin and audit (ADRs 0022 and 0025).

**Its trigger has fired: "the first credential of a shape the guard does not know".** Two
exist now. `WRITE_API_KEY` is a random string with no recognisable form. And the hosted
`REDIS_URL` begins with `rediss://`, which the guard's pattern for `redis://` does not
match (checked on 2026-12-30). Neither is in the repository. Adding `rediss` to the
pattern is one word; the scanner is the larger choice. **Both wait on Carlos.**

### 5.2 Coverage measurement

**Done.** ADR 0024.

### 5.3 A database connection pool

Every request opens a new database connection. A pool waits for a measurement that says it
is needed, by the architecture's own rule. The tool (`psycopg-pool`) is well known.

### 5.4 A CI failure that was analysed but not fixed

CI failed once because Docker Hub did not answer. The likely cause is three jobs
downloading at once, and the fix, running them one after another, would slow every change.
The analysis is in pull request #38. **The trigger is a second occurrence.**

### 5.5 Security hardening (Phase 13)

Rate limiting on both services and an audit of every secret. Not started. The write key
(ADR 0033) and the body cap (ADR 0018) came early because the service is public. Nothing
limits the rate of requests or of guesses at the key.

---

## A short glossary

- **Outbox** — a table where an outgoing announcement is stored *in the same transaction*
  as the thing it announces, so the two can never disagree.
- **The relay** — the command that sends those announcements to Redis and marks them.
- **The indexing consumer** — the command that reads what the retrieval service reports
  and records it as a document's status.
- **The watchdog** — a daily workflow that opens an issue when something needs a person.
- **Required check** — a CI job GitHub refuses to merge without. Set in its settings.
- **Guard** — a test that holds a rule somebody would otherwise have to remember.
- **ADR** — Architecture Decision Record: one document per non-obvious decision, with the
  alternatives rejected and what the choice costs.
