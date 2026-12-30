"""The cleanup command: `python -m rag_ingestion.outbox_retention [--dry-run]`.

Deletes outbox rows that were sent more than `--older-than-days` ago (30 unless told
otherwise), so that the table stops growing. ADR 0031. Its own process, not a step
of the relay, whose exit status is an alarm about something else.

**This module owns the transaction** (ADR 0013): it commits after each batch and rolls
back one that failed, so what earlier batches deleted stays deleted.

It needs `DATABASE_URL` and no `REDIS_URL`. The exit status is 0 for a run that did
what it was asked, 1 for one that failed and 2 for one that could not start. A run
killed by a signal writes no line; what it had committed stays deleted.
"""

import argparse
import logging
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Final

import psycopg
from pydantic import ValidationError

from rag_ingestion import observability
from rag_ingestion.application.prune_outbox import PruneOutbox
from rag_ingestion.config import Settings
from rag_ingestion.infrastructure.postgres.outbox_retention import (
    PostgresOutboxRetention,
)
from rag_ingestion.infrastructure.system_clock import SystemClock
from rag_ingestion.relay import EXIT_BAD_CONFIGURATION, EXIT_OK, failure_context

EXIT_RETENTION_FAILED: Final = 1

_MOST_DAYS = 3650

# Named explicitly, as in `relay.py`: this module is `__main__` under `-m`.
logger = logging.getLogger("rag_ingestion.outbox_retention")


@dataclass(frozen=True, slots=True)
class RunResources:
    """What one run works with, and the two things only its owner may do."""

    prune: PruneOutbox
    commit: Callable[[], None]
    rollback: Callable[[], None]


type OpenRun = Callable[[], AbstractContextManager[RunResources]]


def _delete_batches(resources: RunResources, context: dict[str, object]) -> None:
    """Delete and commit until a batch is empty, counting only what is committed."""
    cutoff = resources.prune.cutoff()
    context["cutoff"] = cutoff.isoformat()
    deleted = batches = 0
    while True:
        try:
            size = resources.prune.execute(cutoff)
            resources.commit()
        except BaseException:
            resources.rollback()
            raise
        if size == 0:
            return
        deleted += size
        batches += 1
        context |= {"deleted": deleted, "batches": batches}


def run(open_run: OpenRun, *, dry_run: bool) -> int:
    """Clean up once, log one line whatever happened, return the exit status."""
    context: dict[str, object] = {"dry_run": dry_run, "deleted": 0, "batches": 0}
    try:
        with open_run() as resources:
            if dry_run:
                cutoff = resources.prune.cutoff()
                context["cutoff"] = cutoff.isoformat()
                context["would_delete"] = resources.prune.preview(cutoff)
            else:
                _delete_batches(resources, context)
    except Exception as error:
        context |= {"outcome": "retention_failed", **failure_context(error)}
        logger.error("outbox retention run", extra=context)  # noqa: TRY400
        return EXIT_RETENTION_FAILED
    logger.info("outbox retention run", extra={"outcome": "ok", **context})
    return EXIT_OK


def _days(text: str) -> int:
    value = int(text)
    if not 1 <= value <= _MOST_DAYS:
        message = f"must be from 1 to {_MOST_DAYS}"
        raise argparse.ArgumentTypeError(message)
    return value


def _open_run_for(database_url: str, keep: timedelta) -> OpenRun:
    @contextmanager
    def open_run() -> Iterator[RunResources]:
        connection = psycopg.connect(database_url, autocommit=False)
        try:
            yield RunResources(
                prune=PruneOutbox(
                    retention=PostgresOutboxRetention(connection),
                    clock=SystemClock(),
                    keep=keep,
                ),
                commit=connection.commit,
                rollback=connection.rollback,
            )
        finally:
            connection.close()

    return open_run


def main(
    argv: Sequence[str] | None = None,
    *,
    configure_logging: Callable[[str], None] = observability.configure,
) -> int:
    """Run the command and return its exit status."""
    parser = argparse.ArgumentParser(
        prog="python -m rag_ingestion.outbox_retention",
        description="Delete outbox rows that were sent long ago.",
    )
    parser.add_argument(
        "--older-than-days",
        type=_days,
        default=30,
        help="delete rows sent more than this many days ago (default 30)",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="count the rows and delete none"
    )
    try:
        arguments = parser.parse_args(argv)
    except SystemExit as exit_request:
        return exit_request.code if isinstance(exit_request.code, int) else EXIT_OK

    try:
        # Filled from the environment, which `mypy` cannot see. As in `main.py`.
        settings = Settings()  # type: ignore[call-arg]
    except ValidationError as error:
        configure_logging("INFO")
        names = {".".join(str(part) for part in e["loc"]) for e in error.errors()}
        logger.error(  # noqa: TRY400 - the names of the settings, never a value
            "outbox retention configuration is not usable",
            extra={"outcome": "bad_configuration", "settings": sorted(names)},
        )
        return EXIT_BAD_CONFIGURATION
    configure_logging(settings.log_level)
    keep = timedelta(days=arguments.older_than_days)
    return run(_open_run_for(settings.database_url, keep), dry_run=arguments.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
