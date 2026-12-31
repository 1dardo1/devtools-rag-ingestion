"""The watchdog script's decisions, and guards on the workflow that runs it."""

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import watchdog

_WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/watchdog.yml"
_NOW = datetime(2027, 3, 1, 12, tzinfo=UTC)


class FakeGitHub:
    """Answers the reads the script makes and records its writes."""

    def __init__(self, **case: Any) -> None:
        self.case: dict[str, Any] = {
            "state": "active",
            "ran": 1,
            "consumer_ran": 1,
            "quiet": 1,
            "issues": [],
        } | case
        self.writes: list[tuple[str, str, dict[str, object] | None]] = []

    def __call__(
        self, path: str, *, method: str = "GET", body: dict[str, object] | None = None
    ) -> Any:
        if method != "GET":
            self.writes.append((method, path, body))
            return {}
        if "/issues?" in path:
            return self.case["issues"]
        if "/runs?" in path:
            assert "event=" not in path  # Cloudflare's runs are not `schedule` runs
            consumer = "/devtools-rag-retrieval/actions/workflows/consumer.yml/"
            ran = self.case["consumer_ran" if consumer in path else "ran"]
            hours = [] if ran is None else [timedelta(hours=ran)]
            return {"workflow_runs": [{"created_at": str(_NOW - h)} for h in hours]}
        if path.endswith("/commits/main"):
            date = str(_NOW - timedelta(days=self.case["quiet"]))
            return {"commit": {"committer": {"date": date}}}
        name = "Consumer" if path.endswith("consumer.yml") else "Relay"
        return {"name": name, "state": self.case["state"]}


def _backlog(age: int | None) -> dict[str, object]:
    return {"unpublished": 2, "oldest_unpublished_age_seconds": age}


def _report(github: FakeGitHub, result: str, age: int | None = None) -> None:
    watchdog.report(github, "o/r", result, _NOW, backlog=lambda: _backlog(age))


def test_each_check_fails_only_past_its_threshold() -> None:
    def relay(**case: Any) -> str | None:
        return watchdog.relay_problem(FakeGitHub(**case), "o/r", _NOW)

    def activity(quiet: int) -> str | None:
        return watchdog.activity_problem(FakeGitHub(quiet=quiet), "o/r", _NOW)

    assert not watchdog.backlog_problem(_backlog(3600))
    assert watchdog.backlog_problem(_backlog(3601))
    assert not relay(ran=2)
    assert relay(ran=3)
    assert relay(ran=None)
    assert relay(state="disabled_inactivity")
    assert not activity(44)
    assert activity(45)


def test_a_problem_opens_an_assigned_issue_then_comments_then_closes() -> None:
    title = watchdog.TITLES["backlog"]
    new, existing = FakeGitHub(), FakeGitHub(issues=[{"number": 7, "title": title}])
    _report(new, "success", 9999)
    _report(existing, "success", 9999)
    _report(existing, "success")
    [(method, path, body)] = new.writes
    assert (method, path) == ("POST", "repos/o/r/issues")
    assert body is not None
    assert body["assignees"] == ["1dardo1"]
    assert str(body["body"]).startswith("@1dardo1 ")
    assert [write[:2] for write in existing.writes] == [
        ("POST", "repos/o/r/issues/7/comments"),
        ("PATCH", "repos/o/r/issues/7"),
    ]


def test_a_silent_consumer_has_an_issue_of_its_own_in_this_repository() -> None:
    github = FakeGitHub(consumer_ran=3)
    _report(github, "success")
    [(method, path, body)] = github.writes
    assert (method, path) == ("POST", "repos/o/r/issues")
    assert body is not None
    assert body["title"] == watchdog.TITLES["consumer"]
    assert "last successful Consumer run" in str(body["body"])


def test_a_day_without_keepalive_leaves_its_issue_alone() -> None:
    title = watchdog.TITLES["keepalive"]
    github = FakeGitHub(issues=[{"number": 3, "title": title}])
    _report(github, "skipped")
    assert github.writes == []


def test_a_check_that_cannot_run_is_reported_without_the_error_text() -> None:
    def unreachable() -> object:
        message = "text that must not be published"
        raise OSError(message)

    github = FakeGitHub()
    watchdog.report(github, "o/r", "success", _NOW, backlog=unreachable)
    [(_, _, body)] = github.writes
    assert "OSError" in str(body)
    assert "must not be published" not in str(body)


def test_keepalive_touches_only_its_own_key() -> None:
    client = MagicMock()
    watchdog.keepalive(client)
    client.set.assert_called_once_with("watchdog:keepalive", "1", ex=60)
    client.delete.assert_called_once_with("watchdog:keepalive")


def test_a_failed_keepalive_never_logs_the_url(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("REDIS_URL", "not-a-url-with-a-marker")
    assert watchdog.main(["keepalive"]) == 1
    assert "marker" not in caplog.text


def test_the_workflow_keeps_the_secret_and_the_write_permission_apart() -> None:
    lines = _WORKFLOW.read_text(encoding="utf-8").splitlines()
    code = "\n".join(line for line in lines if not line.lstrip().startswith("#"))
    keepalive, report = code.split("\n  report:\n")
    assert "secrets.REDIS_URL" in keepalive
    assert "write" not in keepalive
    assert "secrets." not in report
    assert "environment:" not in report
    assert re.findall(r"(\S+): write", report) == ["issues"]
    for use in re.findall(r"uses: (\S+)", code):
        assert re.search(r"@[0-9a-f]{40}$", use), use
