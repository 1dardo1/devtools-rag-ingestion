"""The consumer command: `python -m rag_ingestion.indexing_consumer --once`.

The third composition root, after `main.py` and `relay.py`: it turns retrieval's
reports into document statuses (ADR 0032). Like the relay, it owns the
transaction, and nothing it logs can name a host, a port or a credential.

**Per batch: apply, commit, and only then acknowledge.** A failure rolls back and
acknowledges nothing, so the next run starts with those entries. PostgreSQL is
not connected to until there is a report to apply, so an idle run never wakes it.

Exit status: 0 done; 1 the run failed, or left an entry it could not decode;
2 the command could not start.
"""

import argparse
import logging
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import dataclass, fields

import psycopg

from rag_ingestion import observability
from rag_ingestion.application.record_indexing_result import (
    RecordIndexingResult,
    RecordingResult,
)
from rag_ingestion.config import Settings
from rag_ingestion.domain.indexing_report import (
    IndexingOutcome,
    IndexingReport,
    MissingEntry,
    StreamEntry,
    UndecodableEntry,
    UnknownEventEntry,
)
from rag_ingestion.domain.ports import IndexingResultStream
from rag_ingestion.infrastructure.postgres.document_status_recorder import (
    PostgresDocumentStatusRecorder,
)
from rag_ingestion.infrastructure.redis.event_broker import connect
from rag_ingestion.infrastructure.redis.indexing_result_stream import (
    RedisIndexingResultStream,
)
from rag_ingestion.relay import (
    EXIT_BAD_CONFIGURATION,
    EXIT_OK,
    EXIT_RELAY_FAILED,
    failure_context,
    load_settings,
)

logger = logging.getLogger("rag_ingestion.indexing_consumer")


@dataclass(frozen=True, slots=True)
class RunResources:
    """The use case, and the two things only the connection's owner may do."""

    record: RecordIndexingResult
    commit: Callable[[], None]
    rollback: Callable[[], None]


type OpenStream = Callable[[], AbstractContextManager[IndexingResultStream]]
type OpenDatabase = Callable[[], AbstractContextManager[RunResources]]


@dataclass(slots=True)
class _Counts:
    """What the run's one log line reports."""

    read: int = 0
    applied: int = 0
    already_recorded: int = 0
    conflicting_report: int = 0
    unknown_document: int = 0
    unknown_event_type: int = 0
    undecodable: int = 0
    missing: int = 0
    pending_entries_redelivered: int = 0
    batches: int = 0


def _apply(
    database: RunResources, reports: Sequence[IndexingReport], counts: _Counts
) -> None:
    """Apply one batch's reports in a transaction of their own.

    **In document order**, so that two overlapping runs lock rows in the same
    order and cannot deadlock. The sort is stable: two reports about one document
    keep the order they arrived in, and the first still wins.
    """
    ordered = sorted(reports, key=lambda report: report.document_id.value)
    try:
        results = [
            (report, database.record.execute(report.document_id, report.outcome))
            for report in ordered
        ]
        database.commit()
    except BaseException:
        database.rollback()
        raise
    for report, result in results:
        setattr(counts, result.value, getattr(counts, result.value) + 1)
        context: dict[str, object] = {"document_id": str(report.document_id.value)}
        if report.outcome is IndexingOutcome.FAILED:
            logger.info("indexing failed", extra=context | {"reason": report.reason})
        if result is RecordingResult.CONFLICTING_REPORT:
            logger.warning("conflicting indexing report", extra=context)
        if result is RecordingResult.UNKNOWN_DOCUMENT:
            logger.warning("report about an unknown document", extra=context)


def _process(
    stream: IndexingResultStream,
    database: Callable[[], RunResources],
    entries: Sequence[StreamEntry],
    counts: _Counts,
) -> None:
    """Apply a batch, commit, and then acknowledge what is done with."""
    counts.read += len(entries)
    counts.batches += 1
    reports: list[IndexingReport] = []
    done: list[str] = []
    for entry in entries:
        context: dict[str, object] = {"entry_id": entry.entry_id}
        match entry:
            case IndexingReport():
                reports.append(entry)
            case UnknownEventEntry():
                counts.unknown_event_type += 1
                context["event_type"] = entry.event_type
                logger.warning("unknown event type", extra=context)
                done.append(entry.entry_id)
            case MissingEntry():
                counts.missing += 1
                logger.warning("entry no longer in the stream", extra=context)
                done.append(entry.entry_id)
            case UndecodableEntry():
                counts.undecodable += 1
                logger.error("entry cannot be decoded", extra=context)
    if reports:
        _apply(database(), reports, counts)
        done += [report.entry_id for report in reports]
    if done:
        stream.acknowledge(done)


def _drain(
    stream: IndexingResultStream,
    database: Callable[[], RunResources],
    batch_size: int,
    counts: _Counts,
) -> None:
    """Take what earlier runs left pending, and then what is new."""
    after = "0"
    while pending := stream.read_pending(after, batch_size):
        counts.pending_entries_redelivered += len(pending)
        _process(stream, database, pending, counts)
        after = pending[-1].entry_id
    while new := stream.read_new(batch_size):
        _process(stream, database, new, counts)


def run_cycle(
    open_stream: OpenStream,
    open_database: OpenDatabase,
    *,
    batch_size: int,
    monotonic: Callable[[], float] = time.monotonic,
) -> int:
    """Drain the reports once, log one line about it, and return the exit status."""
    started = monotonic()
    counts = _Counts()
    error: Exception | None = None
    try:
        with open_stream() as stream, ExitStack() as opened:
            resources: list[RunResources] = []

            def database() -> RunResources:
                if not resources:
                    resources.append(opened.enter_context(open_database()))
                return resources[0]

            _drain(stream, database, batch_size, counts)
    except Exception as failure:
        error = failure

    if error is not None:
        outcome, status = "failed", EXIT_RELAY_FAILED
    elif counts.undecodable:
        outcome, status = "undecodable_entries", EXIT_RELAY_FAILED
    else:
        outcome, status = "ok", EXIT_OK
    context: dict[str, object] = {"outcome": outcome}
    context |= {f.name: getattr(counts, f.name) for f in fields(counts)}
    context["duration_seconds"] = round(monotonic() - started, 3)
    if error is not None:
        context |= failure_context(error)
    logger.log(
        logging.INFO if status == EXIT_OK else logging.ERROR,
        "indexing consumer run",
        extra=context,
    )
    return status


def _positive(text: str) -> int:
    value = int(text)
    if value <= 0:
        message = "must be greater than zero"
        raise argparse.ArgumentTypeError(message)
    return value


def _batch_size(argv: Sequence[str] | None) -> int:
    """Read the command line; `argparse` exits with 2 on one it cannot read."""
    parser = argparse.ArgumentParser(
        prog="python -m rag_ingestion.indexing_consumer",
        description="Record what retrieval reports about indexing.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        required=True,
        help="drain the reports, then exit",
    )
    parser.add_argument(
        "--batch-size",
        type=_positive,
        default=100,
        help="reports applied in one transaction (default 100)",
    )
    batch_size: int = parser.parse_args(argv).batch_size
    return batch_size


def _resources_for(settings: Settings) -> tuple[OpenStream, OpenDatabase]:
    assert settings.redis_url is not None  # noqa: S101 - `load_settings` checked
    redis_url = settings.redis_url.get_secret_value()

    @contextmanager
    def open_stream() -> Iterator[IndexingResultStream]:
        client = connect(redis_url)
        try:
            stream = RedisIndexingResultStream(client)
            stream.ensure_group()
            yield stream
        finally:
            client.close()

    @contextmanager
    def open_database() -> Iterator[RunResources]:
        # Not in autocommit mode: the row locks last until the batch commits.
        connection = psycopg.connect(settings.database_url, autocommit=False)
        try:
            recorder = PostgresDocumentStatusRecorder(connection)
            yield RunResources(
                record=RecordIndexingResult(documents=recorder),
                commit=connection.commit,
                rollback=connection.rollback,
            )
        finally:
            connection.close()

    return open_stream, open_database


def main(
    argv: Sequence[str] | None = None,
    *,
    configure_logging: Callable[[str], None] = observability.configure,
) -> int:
    """Run the command and return its exit status."""
    try:
        batch_size = _batch_size(argv)
    except SystemExit as exit_request:
        return exit_request.code if isinstance(exit_request.code, int) else EXIT_OK

    settings = load_settings()
    configure_logging("INFO" if isinstance(settings, list) else settings.log_level)
    if isinstance(settings, list):
        logger.error(
            "indexing consumer configuration is not usable",
            extra={"outcome": "bad_configuration", "settings": settings},
        )
        return EXIT_BAD_CONFIGURATION
    open_stream, open_database = _resources_for(settings)
    return run_cycle(open_stream, open_database, batch_size=batch_size)


if __name__ == "__main__":
    raise SystemExit(main())
