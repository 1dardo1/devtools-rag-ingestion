"""The relay command: arguments, exit statuses, the log line and the loop.

Everything runs against in-memory fakes, with no database, no Redis and no
waiting. What the command does with real ones is in
`tests/integration/test_relay_with_real_services.py`.
"""

import json
import logging
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from rag_ingestion import relay
from rag_ingestion.application.get_event_backlog import GetEventBacklog
from rag_ingestion.application.relay_outbox import RelayOutbox
from rag_ingestion.domain.errors import EventBrokerError
from rag_ingestion.domain.outbox_row import OutboxRow
from rag_ingestion.domain.unpublished_events import UnpublishedEvents
from rag_ingestion.relay import (
    EXIT_ALARM,
    EXIT_BAD_CONFIGURATION,
    EXIT_OK,
    EXIT_RELAY_FAILED,
    RunResources,
    run_cycle,
    run_loop,
)

_NOW = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)
# Assembled from pieces, so that no line of source is itself credential-shaped
# (`test_no_secret_is_committed` allows no exception, and this is not one).
_SECRET_URL = "redis://relay-user" + ":" + "hunter2" + "@redis.internal.example:6380/0"


class FixedClock:
    def now(self) -> datetime:
        return _NOW


def _row(outbox_id: int) -> OutboxRow:
    return OutboxRow(
        outbox_id=outbox_id,
        event_type="DocumentIngested",
        payload={"n": outbox_id},
        occurred_at=_NOW - timedelta(minutes=outbox_id),
    )


class World:
    """An outbox, a broker, and a record of what the command did to them."""

    def __init__(
        self,
        count: int = 0,
        *,
        failing: Exception | None = None,
        batch_size: int = 2,
    ) -> None:
        self.waiting = [_row(n) for n in range(1, count + 1)]
        self.published: list[int] = []
        self.calls: list[str] = []
        self.failing = failing
        self.batch_size = batch_size
        self.opened = 0
        self.claims_nothing = False
        self.commit_fails = False
        self.rollback_fails = False
        self.mark_fails = False
        self.fail_row: int | None = None
        self.stop: threading.Event | None = None
        self.stop_after_batches: int | None = None
        self._batches = 0

    # -- the Outbox port
    def claim_unpublished(self, limit: int) -> Sequence[OutboxRow]:
        return [] if self.claims_nothing else self.waiting[:limit]

    def mark_published(self, outbox_ids: Sequence[int], published_at: datetime) -> None:
        if self.mark_fails:
            raise OSError
        self.calls.append("mark")
        self._marked = list(outbox_ids)
        self.waiting = [r for r in self.waiting if r.outbox_id not in outbox_ids]

    # -- the EventBroker port
    def publish(self, row: OutboxRow) -> None:
        if self.failing is not None or row.outbox_id == self.fail_row:
            raise self.failing or EventBrokerError
        self.published.append(row.outbox_id)

    # -- the EventBacklog port
    def unpublished(self) -> UnpublishedEvents:
        if not self.waiting:
            return UnpublishedEvents(count=0)
        oldest = min(r.occurred_at for r in self.waiting)
        return UnpublishedEvents(count=len(self.waiting), oldest_occurred_at=oldest)

    @contextmanager
    def open_run(self) -> Iterator[RunResources]:
        self.opened += 1

        def commit() -> None:
            self.calls.append("commit")
            if self.commit_fails:
                raise OSError
            self._batches += 1
            if self.stop is not None and self._batches == self.stop_after_batches:
                self.stop.set()

        def rollback() -> None:
            self.calls.append("rollback")
            if self.rollback_fails:
                raise OSError

        yield RunResources(
            relay=RelayOutbox(
                outbox=self,
                broker=self,
                clock=FixedClock(),
                sleep=lambda _: None,
                batch_size=self.batch_size,
            ),
            backlog=GetEventBacklog(backlog=self, clock=FixedClock()),
            commit=commit,
            rollback=rollback,
        )


def _lines(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    return [
        vars(record)
        for record in caplog.records
        if record.name == "rag_ingestion.relay"
    ]


def _cycle(
    world: World,
    *,
    alarm_after_seconds: float | None = 1800,
    stop: threading.Event | None = None,
) -> int:
    ticks = iter([100.0, 100.25])
    return run_cycle(
        world.open_run,
        stop=stop or threading.Event(),
        alarm_after_seconds=alarm_after_seconds,
        monotonic=lambda: next(ticks),
    )


@pytest.fixture(autouse=True)
def _capture(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="rag_ingestion.relay")


class TestOneCycle:
    def test_it_drains_every_batch_and_commits_after_each(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        world = World(count=5, batch_size=2)

        status = _cycle(world)

        assert status == EXIT_OK
        assert world.published == [1, 2, 3, 4, 5]
        # Three batches that sent something, then the empty one that ends the run.
        assert world.calls == ["mark", "commit"] * 3 + ["commit", "commit"]
        (line,) = _lines(caplog)
        assert line["outcome"] == "ok"
        assert line["published"] == 5
        assert line["batches"] == 3

    def test_an_empty_outbox_is_logged_as_empty_and_not_as_silence(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        status = _cycle(World(count=0))

        assert status == EXIT_OK
        (line,) = _lines(caplog)
        assert line["published"] == 0
        assert line["batches"] == 0
        assert line["unpublished"] == 0
        assert line["oldest_unpublished_age_seconds"] is None
        assert line["duration_seconds"] == 0.25

    def test_a_failing_batch_is_rolled_back_never_committed(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        world = World(count=3, failing=EventBrokerError("down"))

        status = _cycle(world)

        assert status == EXIT_RELAY_FAILED
        assert "commit" not in world.calls[: world.calls.index("rollback")]
        assert world.calls[0] == "rollback"
        (line,) = _lines(caplog)
        assert line["outcome"] == "relay_failed"
        assert line["published"] == 0
        assert line["outbox_id"] == 1
        assert line["error_class"] == "RelayFailedError"
        assert line["cause_class"] == "EventBrokerError"
        # No measurement after a failed batch (see `test_nothing_is_committed...`).
        assert line["unpublished"] is None
        assert line["oldest_unpublished_age_seconds"] is None

    def test_batches_committed_before_a_failure_are_counted(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        world = World(count=4, batch_size=2)
        world.fail_row = 3

        assert _cycle(world) == EXIT_RELAY_FAILED
        (line,) = _lines(caplog)
        assert line["published"] == 2
        assert line["batches"] == 1

    def test_a_failure_logs_the_class_and_never_the_message_of_a_foreign_error(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        world = World(count=1, failing=ConnectionError(_SECRET_URL))

        # A client error that escapes the adapter's translation: the command must
        # not repeat what it says, because it can name a host, a port or a URL.
        assert _cycle(world) == EXIT_RELAY_FAILED

        text = json.dumps([_printable(line) for line in _lines(caplog)])
        assert "hunter2" not in text
        assert "redis.internal.example" not in text
        (line,) = _lines(caplog)
        assert line["error_class"] == "ConnectionError"
        assert "unexpected error" in line["error_message"]

    def test_failing_to_open_the_run_is_a_relay_failure(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        class Unreachable:
            def __enter__(self) -> RunResources:
                raise OSError(_SECRET_URL)

            def __exit__(self, *exc: object) -> None:
                return None

        def unreachable() -> Unreachable:
            return Unreachable()

        status = run_cycle(
            unreachable,
            stop=threading.Event(),
            alarm_after_seconds=None,
            monotonic=iter([1.0, 2.0]).__next__,
        )

        assert status == EXIT_RELAY_FAILED
        (line,) = _lines(caplog)
        assert line["error_class"] == "OSError"
        assert line["unpublished"] is None
        assert "hunter2" not in json.dumps(_printable(line))


class TestAFailureInTheTransactionsEnd:
    def test_a_commit_that_raises_is_rolled_back(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        world = World(count=2)
        world.commit_fails = True

        assert _cycle(world) == EXIT_RELAY_FAILED

        # claim, send and mark, then the failing commit, then the rollback.
        assert world.calls == ["mark", "commit", "rollback"]
        (line,) = _lines(caplog)
        assert line["published"] == 0

    def test_a_failure_marking_after_the_sends_rolls_back_and_never_commits(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        world = World(count=2)
        world.mark_fails = True

        assert _cycle(world) == EXIT_RELAY_FAILED

        assert world.published == [1, 2]  # really sent, and so sent again next run
        assert world.calls == ["rollback"]
        (line,) = _lines(caplog)
        assert line["error_class"] == "OSError"
        assert line["published"] == 0

    def test_nothing_is_committed_after_a_rollback_that_itself_failed(
        self,
    ) -> None:
        world = World(count=1, failing=EventBrokerError("down"))
        world.rollback_fails = True

        assert _cycle(world) == EXIT_RELAY_FAILED

        assert world.calls == ["rollback"]

    def test_nothing_is_committed_after_a_failed_batch_at_all(self) -> None:
        world = World(count=1, failing=EventBrokerError("down"))

        assert _cycle(world) == EXIT_RELAY_FAILED

        assert world.calls == ["rollback"]


class TestTheAlarm:
    def test_an_old_enough_backlog_exits_with_the_alarm_status(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        # The claim returns nothing while a row 31 minutes old still waits (a row
        # another run holds locked, say), so the run succeeds and the *measure* is
        # what is under test.
        world = World(count=0)
        world.waiting = [_row(31)]
        world.claims_nothing = True

        assert _cycle(world, alarm_after_seconds=30 * 60) == EXIT_ALARM
        (line,) = _lines(caplog)
        assert line["outcome"] == "alarm_threshold_exceeded"
        assert line["oldest_unpublished_age_seconds"] == 31 * 60

    def test_exactly_the_threshold_is_not_an_alarm(self) -> None:
        world = World(count=0)
        world.waiting = [_row(30)]
        world.claims_nothing = True

        assert _cycle(world, alarm_after_seconds=30 * 60) == EXIT_OK

    def test_without_a_threshold_nothing_alarms(self) -> None:
        world = World(count=0)
        world.waiting = [_row(500)]
        world.claims_nothing = True

        assert _cycle(world, alarm_after_seconds=None) == EXIT_OK


class TestStopping:
    def test_a_stop_between_batches_ends_the_run_with_the_rest_waiting(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        world = World(count=6, batch_size=2)
        stop = threading.Event()
        world.stop = stop
        world.stop_after_batches = 1

        status = _cycle(world, stop=stop, alarm_after_seconds=None)

        assert status == EXIT_OK
        assert world.published == [1, 2]
        (line,) = _lines(caplog)
        assert line["outcome"] == "stopped"
        assert line["unpublished"] == 4


class TestTheLoop:
    def test_it_runs_until_stopped_and_waits_between_runs(self) -> None:
        world = World(count=0)
        stop = threading.Event()
        waits: list[float] = []

        def wait(seconds: float) -> bool:
            waits.append(seconds)
            if len(waits) == 3:
                stop.set()
            return stop.is_set()

        status = run_loop(world.open_run, stop=stop, interval_seconds=7.5, wait=wait)

        assert status == EXIT_OK
        assert world.opened == 3
        assert waits == [7.5, 7.5, 7.5]

    def test_one_failed_run_is_logged_and_the_loop_goes_on(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        world = World(count=1, failing=EventBrokerError("down"))
        stop = threading.Event()
        runs = 0

        def wait(seconds: float) -> bool:
            nonlocal runs
            runs += 1
            if runs == 1:
                world.failing = None  # Redis is back
            else:
                stop.set()
            return stop.is_set()

        status = run_loop(world.open_run, stop=stop, interval_seconds=1, wait=wait)

        assert status == EXIT_OK
        outcomes = [line["outcome"] for line in _lines(caplog)]
        assert outcomes == ["relay_failed", "ok"]
        assert world.published == [1]

    def test_the_loop_never_alarms(self) -> None:
        world = World(count=0)
        world.waiting = [_row(500)]
        world.claims_nothing = True
        stop = threading.Event()

        def wait(seconds: float) -> bool:
            stop.set()
            return True

        assert run_loop(world.open_run, stop=stop, interval_seconds=1, wait=wait) == (
            EXIT_OK
        )

    def test_a_stop_already_requested_runs_nothing(self) -> None:
        world = World(count=1)
        stop = threading.Event()
        stop.set()

        assert run_loop(world.open_run, stop=stop, interval_seconds=1) == EXIT_OK
        assert world.opened == 0


def _no_logging(level: str) -> None:
    del level


def _printable(record: dict[str, Any]) -> dict[str, str]:
    return {key: repr(value) for key, value in record.items()}


class TestArguments:
    @pytest.mark.parametrize(
        "argv",
        [[], ["--once", "--loop"], ["--once", "--alarm-after-minutes", "0"]],
    )
    def test_a_bad_command_line_is_a_configuration_error(self, argv: list[str]) -> None:
        assert relay.main(argv) == EXIT_BAD_CONFIGURATION

    def test_the_defaults_are_thirty_minutes_and_thirty_seconds(self) -> None:
        arguments = relay.parse_arguments(["--once"])

        assert arguments.alarm_after_minutes == 30
        assert arguments.interval_seconds == 30
        assert arguments.once is True
        assert arguments.loop is False

    def test_the_loop_and_its_interval_are_read(self) -> None:
        arguments = relay.parse_arguments(
            ["--loop", "--interval-seconds", "5", "--alarm-after-minutes", "10"]
        )

        assert arguments.loop is True
        assert arguments.interval_seconds == 5
        assert arguments.alarm_after_minutes == 10


class TestConfiguration:
    @pytest.fixture(autouse=True)
    def _clean_environment(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        monkeypatch.chdir(tmp_path)  # no `.env` to read
        for name in ("DATABASE_URL", "REDIS_URL", "RELAY_BATCH_SIZE"):
            monkeypatch.delenv(name, raising=False)

    def test_a_missing_database_url_is_a_configuration_error(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")

        assert (
            relay.main(["--once"], configure_logging=_no_logging)
            == EXIT_BAD_CONFIGURATION
        )
        (line,) = _lines(caplog)
        assert line["outcome"] == "bad_configuration"
        assert line["settings"] == ["database_url"]

    def test_a_missing_redis_url_is_a_configuration_error(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/ingestion")

        assert (
            relay.main(["--once"], configure_logging=_no_logging)
            == EXIT_BAD_CONFIGURATION
        )
        (line,) = _lines(caplog)
        assert line["settings"] == ["redis_url"]

    def test_a_malformed_value_never_reaches_the_log(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/ingestion")
        monkeypatch.setenv("REDIS_URL", _SECRET_URL)
        monkeypatch.setenv("RELAY_BATCH_SIZE", "many")

        assert (
            relay.main(["--once"], configure_logging=_no_logging)
            == EXIT_BAD_CONFIGURATION
        )
        text = json.dumps([_printable(line) for line in _lines(caplog)])
        assert "many" not in text
        assert "hunter2" not in text

    def test_a_url_that_cannot_be_parsed_is_a_configuration_error(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/ingestion")
        monkeypatch.setenv("REDIS_URL", "redis://:x@[bad")

        assert relay.main(["--once"], configure_logging=_no_logging) == (
            EXIT_BAD_CONFIGURATION
        )
        (line,) = _lines(caplog)
        assert line["outcome"] == "bad_configuration"
        assert line["settings"] == ["redis_url"]

    def test_a_url_that_is_not_redis_is_refused_without_echoing_it(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/ingestion")
        monkeypatch.setenv(
            "REDIS_URL", "http://relay-user" + ":" + "hunter2" + "@example.test/"
        )

        assert (
            relay.main(["--once"], configure_logging=_no_logging)
            == EXIT_BAD_CONFIGURATION
        )
        text = json.dumps([_printable(line) for line in _lines(caplog)])
        assert "hunter2" not in text
        assert "example.test" not in text


def test_a_failed_run_outranks_the_alarm(caplog: pytest.LogCaptureFixture) -> None:
    world = World(count=0, failing=EventBrokerError("down"))
    world.waiting = [_row(31)]  # 31 minutes old, and it cannot be sent

    assert _cycle(world, alarm_after_seconds=30 * 60) == EXIT_RELAY_FAILED
