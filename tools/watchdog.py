"""The daily checks Carlos used to make by hand. Runbook: docs/runbooks/watchdog.md.

Nothing here logs or publishes a credential, or the text of an error that may hold one.
"""

import json
import logging
import os
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from redis import Redis

BACKLOG_URL = "https://devtools-rag-ingestion.onrender.com/outbox/backlog"
BACKLOG_ATTEMPTS = 3
MAX_BACKLOG_AGE_SECONDS = 3600
# Cloudflare starts both every 30 minutes (ADR 0027): this is four in a row missed.
# GitHub's own schedule still starts a few relay runs, so a longer limit could hide a
# dead trigger.
MAX_SILENCE = timedelta(hours=2)
# GitHub disables schedules after 60 days without repository activity.
MAX_QUIET_DAYS = 45
# Never `documents.events`: that is the stream the services use.
KEEPALIVE_KEY = "watchdog:keepalive"
OWNER = "1dardo1"
RETRIEVAL = f"{OWNER}/devtools-rag-retrieval"
TITLES = {
    "backlog": "[RAG] Outbox backlog needs attention",
    "relay": "[RAG] The Relay workflow is not running",
    "consumer": "[RAG] The Consumer workflow is not running",
    "activity": "[RAG] GitHub will soon disable the scheduled workflows",
    "keepalive": "[RAG] The Redis keep-alive failed",
}

type Gh = Callable[..., Any]

logger = logging.getLogger("watchdog")


def gh(path: str, *, method: str = "GET", body: dict[str, object] | None = None) -> Any:
    """Call the GitHub REST API through ``gh``, which reads ``GH_TOKEN``."""
    command = ["gh", "api", "--method", method, path]
    command += [] if body is None else ["--input", "-"]
    done = subprocess.run(  # noqa: S603 - fixed program, no shell
        command,
        input=None if body is None else json.dumps(body),
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return json.loads(done.stdout)


def fetch_backlog() -> Any:
    """Read the backlog, waiting out the cold starts of Render and Neon."""
    for attempt in range(1, BACKLOG_ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(BACKLOG_URL, timeout=100) as response:
                return json.load(response)
        except OSError, ValueError:
            if attempt == BACKLOG_ATTEMPTS:
                raise
            time.sleep(20)


def backlog_problem(backlog: Any) -> str | None:
    """Say what is wrong with what ``GET /outbox/backlog`` answered."""
    age = backlog["oldest_unpublished_age_seconds"]
    if age is None or age <= MAX_BACKLOG_AGE_SECONDS:
        return None
    return (
        f"{int(backlog['unpublished'])} events are unpublished and the oldest has "
        f"waited {int(age)} seconds. Read the last runs of the Relay workflow."
    )


# A red run is not proof that the relay failed: the workflow has a second step.
_EITHER_STEP = (
    " A failed run may come from the indexing consumer step, with events still being"
    " sent: see `docs/runbooks/relay-workflow.md`, also for how to `XACK` a bad entry."
)


_CONSUMER_FAILED = (
    " A failed run may be one document that cannot be indexed: read its log. The"
    " workflow is in the retrieval repository."
)


def workflow_problem(
    api: Gh, repository: str, file: str, now: datetime, hint: str
) -> str | None:
    """Say whether a workflow is off, or has stopped succeeding."""
    workflow = f"repos/{repository}/actions/workflows/{file}"
    answer = api(workflow)
    name, state = answer["name"], answer["state"]
    if state != "active":
        return f"The {name} workflow is `{state}`. Enable it in the Actions tab."
    # Any event: Cloudflare's runs and a person's are both `workflow_dispatch`.
    query = "branch=main&status=success&per_page=1"
    runs = api(f"{workflow}/runs?{query}")["workflow_runs"]
    if not runs:
        return f"The {name} workflow has no successful run yet." + hint
    last = datetime.fromisoformat(runs[0]["created_at"])
    if now - last <= MAX_SILENCE:
        return None
    started = f"The last successful {name} run started at {last.isoformat()}."
    return started + " Check the Cloudflare trigger and its token too." + hint


def relay_problem(api: Gh, repository: str, now: datetime) -> str | None:
    """Check this repository's Relay workflow."""
    return workflow_problem(api, repository, "relay.yml", now, _EITHER_STEP)


def consumer_problem(api: Gh, now: datetime) -> str | None:
    """Check retrieval's Consumer workflow; its runs are public."""
    return workflow_problem(api, RETRIEVAL, "consumer.yml", now, _CONSUMER_FAILED)


def activity_problem(api: Gh, repository: str, now: datetime) -> str | None:
    """Warn before GitHub's 60 days, using the last commit on ``main`` as the clock."""
    commit = api(f"repos/{repository}/commits/main")["commit"]
    quiet = (now - datetime.fromisoformat(commit["committer"]["date"])).days
    if quiet < MAX_QUIET_DAYS:
        return None
    return (
        f"No commit on `main` for {quiet} days. At 60 days without activity GitHub "
        "disables scheduled workflows, this one included. Merge any real change."
    )


def sync_issue(api: Gh, repository: str, title: str, problem: str | None) -> None:
    """Open or comment on the check's issue while it fails, close it when it passes."""
    # Only issues this workflow opened: anyone can open one with the same title here.
    query = "state=open&creator=github-actions%5Bbot%5D&per_page=100"
    found = [
        issue["number"]
        for issue in api(f"repos/{repository}/issues?{query}")
        if issue["title"] == title and "pull_request" not in issue
    ]
    issues = f"repos/{repository}/issues"
    if problem is None:
        for number in found:
            api(f"{issues}/{number}", method="PATCH", body={"state": "closed"})
        return
    text = f"@{OWNER} {problem}\n\nSee `docs/runbooks/watchdog.md`."
    if found:
        api(f"{issues}/{found[0]}/comments", method="POST", body={"body": text})
    else:
        new: dict[str, object] = {"title": title, "body": text, "assignees": [OWNER]}
        api(issues, method="POST", body=new)


def report(
    api: Gh,
    repository: str,
    keepalive_result: str,
    now: datetime,
    backlog: Callable[[], Any] = fetch_backlog,
) -> None:
    """Run every check and bring its issue up to date."""
    checks: dict[str, Callable[[], str | None]] = {
        "backlog": lambda: backlog_problem(backlog()),
        "relay": lambda: relay_problem(api, repository, now),
        "consumer": lambda: consumer_problem(api, now),
        "activity": lambda: activity_problem(api, repository, now),
    }
    # `skipped` means this was not a keep-alive day, so its issue is left alone.
    if keepalive_result != "skipped":
        checks["keepalive"] = lambda: (
            None
            if keepalive_result == "success"
            else "The Redis keep-alive job did not succeed. Read its log, and Upstash."
        )
    for name, check in checks.items():
        try:
            problem = check()
        except Exception as error:  # a check that cannot run is a problem too
            problem = f"The check could not run: `{type(error).__name__}`."
        logger.info("%s: %s", name, problem or "ok")
        sync_issue(api, repository, TITLES[name], problem)


def keepalive(client: Redis) -> None:
    """Send two requests Upstash can count, leaving nothing behind."""
    client.set(KEEPALIVE_KEY, "1", ex=60)
    client.delete(KEEPALIVE_KEY)


def main(argv: list[str]) -> int:
    """Run ``keepalive`` or ``report``. A red run means the job itself failed."""
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    if argv == ["report"]:
        repository = os.environ["GITHUB_REPOSITORY"]
        result = os.environ["KEEPALIVE_RESULT"]
        report(gh, repository, result, datetime.now(UTC))
        return 0
    try:
        url = os.environ["REDIS_URL"]
        with Redis.from_url(url, socket_connect_timeout=10, socket_timeout=20) as r:
            keepalive(r)
    except Exception as error:  # the text may hold the URL: the class only
        logger.error("keep-alive failed: %s", type(error).__name__)  # noqa: TRY400
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
