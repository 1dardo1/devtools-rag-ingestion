"""The relay command: `python -m rag_ingestion.relay --once | --loop`.

This is the second composition root, after `main.py`, and like it the one place
where real adapters meet real sockets. ADR 0027 decided what the command is, ADR
0028 how a batch is sent, and this module is the half of ADR 0013's rule that
the use case cannot hold: **the caller owns the transaction**. `RelayOutbox` claims,
sends and marks; this module commits after a batch that succeeded and rolls back
after one that did not, and nothing else does either.

**Four things here are load-bearing, and no type checker can check any of them.**

1. **The PostgreSQL connection is not in autocommit mode.** The row locks that
   keep two overlapping relays apart last until commit or rollback, and in
   autocommit mode they would be released the instant the claim returned, before
   one row was sent. Held by `test_the_rows_stay_locked_while_a_batch_is_sent`.
2. **A batch that fails is rolled back and never committed**, so a failure leaves
   every row of that batch unpublished. Held by
   `test_a_failing_broker_leaves_every_row_unpublished`.
3. **Only this module calls `connect()`**, so the Redis URL, which holds a
   credential, is read here and goes nowhere else.
4. **Nothing logged can name a host, a port or a credential.** A failure logs the
   exception's class, never its text, unless the class is one of the domain's own,
   whose messages are written to be read. ADR 0016.

**The exit status is the alert.** The scheduled workflow has no other channel
(ADR 0027): 0 is a run that did what it was asked, `EXIT_RELAY_FAILED` a run that
could not send, `EXIT_BAD_CONFIGURATION` a command that could not start, and
`EXIT_ALARM` a run that sent what it could while the oldest event still waits
longer than `--alarm-after-minutes`.
"""

import argparse
import logging
import signal
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from types import FrameType
from typing import Final
from urllib.parse import urlsplit

import psycopg
from pydantic import ValidationError

from rag_ingestion import observability
from rag_ingestion.application.get_event_backlog import (
    EventBacklogReport,
    GetEventBacklog,
)
from rag_ingestion.application.relay_outbox import RelayOutbox
from rag_ingestion.config import Settings
from rag_ingestion.domain.errors import DomainError, RelayFailedError
from rag_ingestion.infrastructure.postgres.event_backlog import PostgresEventBacklog
from rag_ingestion.infrastructure.postgres.outbox import PostgresOutbox
from rag_ingestion.infrastructure.redis.event_broker import RedisEventBroker, connect
from rag_ingestion.infrastructure.system_clock import SystemClock

EXIT_OK: Final = 0
EXIT_RELAY_FAILED: Final = 1
# 2 is also what `argparse` exits with for a command line it cannot read, which is
# the same kind of failure: the command was not started.
EXIT_BAD_CONFIGURATION: Final = 2
EXIT_ALARM: Final = 3

_REDIS_SCHEMES = frozenset({"redis", "rediss", "unix"})

# Named explicitly: this module is `__main__` when run with `-m`, and a logger
# named after `__name__` would then be called "__main__".
logger = logging.getLogger("rag_ingestion.relay")


@dataclass(frozen=True, slots=True)
class RunResources:
    """What one run works with, and the two things only its owner may do.

    `commit` and `rollback` are here and not on the use case on purpose: the use
    case never ends a transaction (ADR 0013, ADR 0028), so whoever opened the
    connection is the one who can.
    """

    relay: RelayOutbox
    backlog: GetEventBacklog
    commit: Callable[[], None]
    rollback: Callable[[], None]


type OpenRun = Callable[[], AbstractContextManager[RunResources]]


@dataclass(slots=True)
class _Progress:
    """What has been committed so far, which survives a failure part-way."""

    published: int = 0
    batches: int = 0
    stopped: bool = False


def _drain(resources: RunResources, progress: _Progress, stop: threading.Event) -> None:
    """Relay batches until the outbox has nothing to claim, or a stop is asked.

    The stop is read **between** batches and never during one: a batch is a
    transaction holding row locks, and abandoning it half-sent would only make the
    next run send its rows again.
    """
    while True:
        if stop.is_set():
            progress.stopped = True
            return
        try:
            report = resources.relay.execute()
        except BaseException:
            resources.rollback()
            raise
        try:
            resources.commit()
        except BaseException:
            # A commit that raised leaves the transaction open; end it, so the
            # connection is clean and the locks are released.
            resources.rollback()
            raise
        if report.published == 0:
            return
        progress.published += report.published
        progress.batches += 1


def _measure(resources: RunResources) -> EventBacklogReport:
    report = resources.backlog.execute()
    resources.commit()  # A read still opens a transaction; end it.
    return report


def _failure_context(error: Exception) -> dict[str, object]:
    """Describe a failure without repeating what a client library wrote.

    A client's message can name a host, a port or the whole URL, and the URL holds
    a credential. So the class is logged, and its text only when the class is the
    domain's own, whose messages are built from ids and counts. The root cause's
    class is added because `RelayFailedError` alone does not say whether Redis
    refused or was unreachable.
    """
    context: dict[str, object] = {"error_class": type(error).__name__}
    if isinstance(error, DomainError):
        context["error_message"] = str(error)
    else:
        context["error_message"] = (
            "unexpected error; its text is withheld because a client's message"
            " can name a host or a port"
        )
    if isinstance(error, RelayFailedError):
        context["outbox_id"] = error.outbox_id
    root: BaseException = error
    while root.__cause__ is not None:
        root = root.__cause__
    if root is not error:
        context["cause_class"] = type(root).__name__
    return context


def run_cycle(
    open_run: OpenRun,
    *,
    stop: threading.Event,
    alarm_after_seconds: float | None,
    monotonic: Callable[[], float] = time.monotonic,
) -> int:
    """Drain the outbox once, log one line about it, and return the exit status.

    **One line per run, whatever happened** (ADR 0027): it is what makes "nothing
    was waiting" distinguishable from "the relay did not run". The backlog is
    measured after a failure too, so the line that reports a failure also says how
    long the oldest event has waited because of it.

    A failure outranks the alarm, since a run that could not send already fails
    the workflow and its line says why.
    """
    started = monotonic()
    progress = _Progress()
    error: Exception | None = None
    backlog: EventBacklogReport | None = None
    try:
        with open_run() as resources:
            try:
                _drain(resources, progress, stop)
            except Exception as failure:
                error = failure
            # Never after a failed batch: the connection's state is unknown, and
            # ending a measurement means a commit, which nothing may attempt once
            # a batch has failed. The failure's own line says why the run failed.
            if error is None:
                try:
                    backlog = _measure(resources)
                except Exception as failure:
                    error = failure
    except Exception as failure:
        error = error or failure

    age = backlog.oldest_unpublished_age_seconds if backlog else None
    alarmed = (
        error is None
        and alarm_after_seconds is not None
        and age is not None
        and age > alarm_after_seconds
    )
    if error is not None:
        outcome, status = "relay_failed", EXIT_RELAY_FAILED
    elif alarmed:
        outcome, status = "alarm_threshold_exceeded", EXIT_ALARM
    elif progress.stopped:
        outcome, status = "stopped", EXIT_OK
    else:
        outcome, status = "ok", EXIT_OK

    context: dict[str, object] = {
        "outcome": outcome,
        "published": progress.published,
        "batches": progress.batches,
        "unpublished": backlog.unpublished if backlog else None,
        "oldest_unpublished_age_seconds": age,
        "duration_seconds": round(monotonic() - started, 3),
    }
    if error is not None:
        context.update(_failure_context(error))
    logger.log(
        logging.INFO if status == EXIT_OK else logging.ERROR, "relay run", extra=context
    )
    return status


def run_loop(
    open_run: OpenRun,
    *,
    stop: threading.Event,
    interval_seconds: float,
    wait: Callable[[float], bool] | None = None,
) -> int:
    """Run, wait, run again, until a stop is asked.

    **A run that fails is logged and the loop goes on**: the next run starts over
    from the oldest unpublished row (the proposal, section 4), and a relay that
    dies on the first Redis blip is the relay whose silence ADR 0027 worries about.
    The loop never alarms; the age is in every line, for whatever watches them.
    The wait ends the moment a stop is asked, so SIGTERM is not held for an
    interval.
    """
    wait_for = wait if wait is not None else stop.wait
    while not stop.is_set():
        run_cycle(open_run, stop=stop, alarm_after_seconds=None)
        wait_for(interval_seconds)
    return EXIT_OK


@dataclass(frozen=True, slots=True)
class Arguments:
    """The command line, parsed."""

    once: bool
    loop: bool
    alarm_after_minutes: float
    interval_seconds: float


def _positive(text: str) -> float:
    value = float(text)
    if value <= 0:
        message = "must be greater than zero"
        raise argparse.ArgumentTypeError(message)
    return value


def parse_arguments(argv: Sequence[str] | None = None) -> Arguments:
    """Read the command line; `argparse` exits with 2 on one it cannot read."""
    parser = argparse.ArgumentParser(
        prog="python -m rag_ingestion.relay",
        description="Send the outbox's events to Redis.",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true", help="drain the outbox, then exit")
    mode.add_argument("--loop", action="store_true", help="keep running until stopped")
    parser.add_argument(
        "--alarm-after-minutes",
        type=_positive,
        default=30,
        help="--once exits 3 if the oldest unsent event is older (default 30)",
    )
    parser.add_argument(
        "--interval-seconds",
        type=_positive,
        default=30,
        help="--loop waits this long between runs (default 30)",
    )
    parsed = parser.parse_args(argv)
    return Arguments(
        once=parsed.once,
        loop=parsed.loop,
        alarm_after_minutes=parsed.alarm_after_minutes,
        interval_seconds=parsed.interval_seconds,
    )


def _load_settings() -> Settings | list[str]:
    """Return the settings, or the names (never the values) of the unusable ones."""
    try:
        # `database_url` is required and `pydantic-settings` fills it from the
        # environment, which `mypy` cannot see. As in `main.py`.
        settings = Settings()  # type: ignore[call-arg]
    except ValidationError as error:
        return sorted(
            {".".join(str(part) for part in e["loc"]) for e in error.errors()}
        )
    if settings.redis_url is None:
        return ["redis_url"]
    try:
        scheme = urlsplit(settings.redis_url.get_secret_value()).scheme
    except ValueError:
        # A malformed URL (an unclosed IPv6 bracket, say). Its text is not logged.
        return ["redis_url"]
    if scheme not in _REDIS_SCHEMES:
        return ["redis_url"]
    return settings


def _open_run_for(settings: Settings, sleep: Callable[[float], None]) -> OpenRun:
    assert settings.redis_url is not None  # noqa: S101 - `_load_settings` checked
    redis_url = settings.redis_url.get_secret_value()

    @contextmanager
    def open_run() -> Iterator[RunResources]:
        clock = SystemClock()
        # One connection and one Redis client per run, closed at its end. A loop
        # opens new ones each time, so a connection the server dropped between
        # runs is not a failure that outlives the interval.
        # `autocommit=False` is point 1 of the module's docstring.
        connection = psycopg.connect(settings.database_url, autocommit=False)
        try:
            client = connect(redis_url)
            try:
                yield RunResources(
                    relay=RelayOutbox(
                        outbox=PostgresOutbox(connection),
                        broker=RedisEventBroker(client),
                        clock=clock,
                        sleep=sleep,
                        batch_size=settings.relay_batch_size,
                    ),
                    backlog=GetEventBacklog(
                        backlog=PostgresEventBacklog(connection), clock=clock
                    ),
                    commit=connection.commit,
                    rollback=connection.rollback,
                )
            finally:
                client.close()
        finally:
            connection.close()

    return open_run


@contextmanager
def _stop_on_signals(stop: threading.Event) -> Iterator[None]:
    """Ask for a stop on SIGTERM and SIGINT, and put the old handlers back."""

    def request_stop(signal_number: int, frame: FrameType | None) -> None:
        del signal_number, frame
        stop.set()

    previous = {
        number: signal.signal(number, request_stop)
        for number in (signal.SIGTERM, signal.SIGINT)
    }
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def main(
    argv: Sequence[str] | None = None,
    *,
    sleep: Callable[[float], None] = time.sleep,
    configure_logging: Callable[[str], None] = observability.configure,
) -> int:
    """Run the command and return its exit status.

    `sleep` and `configure_logging` are arguments so that a test neither waits
    seven seconds for the retries nor replaces the handlers its own log capture
    needs.
    """
    try:
        arguments = parse_arguments(argv)
    except SystemExit as exit_request:
        return exit_request.code if isinstance(exit_request.code, int) else EXIT_OK

    settings = _load_settings()
    configure_logging("INFO" if isinstance(settings, list) else settings.log_level)
    if isinstance(settings, list):
        logger.error(
            "relay configuration is not usable",
            extra={"outcome": "bad_configuration", "settings": settings},
        )
        return EXIT_BAD_CONFIGURATION

    open_run = _open_run_for(settings, sleep)
    stop = threading.Event()
    with _stop_on_signals(stop):
        if arguments.loop:
            return run_loop(
                open_run, stop=stop, interval_seconds=arguments.interval_seconds
            )
        return run_cycle(
            open_run,
            stop=stop,
            alarm_after_seconds=arguments.alarm_after_minutes * 60,
        )


if __name__ == "__main__":
    raise SystemExit(main())
