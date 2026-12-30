"""The cleanup command: arguments, exit statuses, commits and the log line."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from rag_ingestion import outbox_retention
from rag_ingestion.application.prune_outbox import PruneOutbox
from rag_ingestion.outbox_retention import OpenRun, RunResources, main, run

_NOW = datetime(2026, 12, 30, 10, 0, tzinfo=UTC)


class World:
    """An outbox of `old` deletable rows, and what the command did to it."""

    def __init__(
        self, old: int, fail_on_batch: int | None = None, *, commit_fails: bool = False
    ) -> None:
        self.old = old
        self._commit_fails = commit_fails
        self.calls: list[str] = []
        self._fail_on_batch = fail_on_batch

    def now(self) -> datetime:
        return _NOW

    def delete_published_before(self, cutoff: datetime, limit: int) -> int:
        assert cutoff == _NOW - timedelta(days=30)
        self.calls.append("delete")
        if self.calls.count("delete") == self._fail_on_batch:
            message = "connection to db.internal.example lost"
            raise OSError(message)
        size = min(self.old, limit)
        self.old -= size
        return size

    def commit(self) -> None:
        self.calls.append("commit")
        if self._commit_fails:
            raise OSError

    def count_published_before(self, cutoff: datetime) -> int:
        assert cutoff == _NOW - timedelta(days=30)
        self.calls.append("count")
        return self.old

    @contextmanager
    def open_run(self) -> Iterator[RunResources]:
        yield RunResources(
            prune=PruneOutbox(self, self, timedelta(days=30), batch_size=2),
            commit=self.commit,
            rollback=lambda: self.calls.append("rollback"),
        )


def _line(caplog: pytest.LogCaptureFixture) -> dict[str, Any]:
    [record] = [r for r in caplog.records if r.name == "rag_ingestion.outbox_retention"]
    return vars(record)


def test_each_batch_is_committed_until_one_is_empty(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    world = World(old=3)

    assert run(world.open_run, dry_run=False) == 0

    assert world.calls == ["delete", "commit"] * 3
    line = _line(caplog)
    assert (line["outcome"], line["deleted"], line["batches"]) == ("ok", 3, 2)
    assert line["cutoff"] == "2026-11-30T10:00:00+00:00"


def test_a_dry_run_counts_and_deletes_nothing(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    world = World(old=3)

    assert run(world.open_run, dry_run=True) == 0

    assert world.calls == ["count"]
    line = _line(caplog)
    assert (line["would_delete"], line["deleted"]) == (3, 0)


def test_a_failed_batch_is_rolled_back_and_reported_without_the_clients_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    world = World(old=5, fail_on_batch=2)

    assert run(world.open_run, dry_run=False) == 1

    assert world.calls == ["delete", "commit", "delete", "rollback"]
    line = _line(caplog)
    assert line["outcome"] == "retention_failed"
    assert line["deleted"] == 2
    assert line["error_class"] == "OSError"
    assert "db.internal.example" not in str(line)


def test_a_batch_whose_commit_fails_is_rolled_back_and_not_counted(
    caplog: pytest.LogCaptureFixture,
) -> None:
    world = World(old=5, commit_fails=True)

    assert run(world.open_run, dry_run=False) == 1

    assert world.calls == ["delete", "commit", "rollback"]
    assert _line(caplog)["deleted"] == 0


@pytest.mark.parametrize("days", ["0", "-1", "3651", "soon"])
def test_a_retention_that_makes_no_sense_is_refused(days: str) -> None:
    assert main(["--older-than-days", days]) == 2


def test_without_a_database_it_does_not_start(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    assert main([], configure_logging=lambda _: None) == 2

    assert _line(caplog)["settings"] == ["database_url"]


@pytest.mark.parametrize(
    ("argv", "days", "dry_run"),
    [([], 30, False), (["--older-than-days", "45", "--dry-run"], 45, True)],
)
def test_the_command_line_reaches_the_run(
    argv: list[str], days: int, dry_run: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept: list[timedelta] = []
    asked: list[bool] = []

    def open_run_for(database_url: str, keep: timedelta) -> OpenRun:
        kept.append(keep)
        return World(old=0).open_run

    def fake_run(open_run: OpenRun, *, dry_run: bool) -> int:
        asked.append(dry_run)
        return 0

    monkeypatch.setenv("DATABASE_URL", "postgresql://postgres@localhost:5432/x")
    monkeypatch.setattr(outbox_retention, "_open_run_for", open_run_for)
    monkeypatch.setattr(outbox_retention, "run", fake_run)

    assert main(argv, configure_logging=lambda _: None) == 0
    assert kept == [timedelta(days=days)]
    assert asked == [dry_run]
