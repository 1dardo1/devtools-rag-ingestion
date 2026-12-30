"""The cleanup command against a real database. ADR 0031."""

from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from psycopg.rows import TupleRow

from rag_ingestion.infrastructure.postgres.outbox import PostgresOutbox
from rag_ingestion.infrastructure.postgres.outbox_retention import (
    PostgresOutboxRetention,
)
from rag_ingestion.outbox_retention import main

pytestmark = pytest.mark.integration

type Connection = psycopg.Connection[TupleRow]


def _add(connection: Connection, *, sent_days_ago: int | None) -> int:
    """Add an event that occurred a year ago and was sent then, or never."""
    now = datetime.now(UTC)
    sent = None if sent_days_ago is None else now - timedelta(days=sent_days_ago)
    row = connection.execute(
        "INSERT INTO outbox (event_type, payload, occurred_at, published_at)"
        " VALUES ('DocumentIngested', '{}', %s, %s) RETURNING outbox_id",
        (now - timedelta(days=365), sent),
    ).fetchone()
    assert row is not None
    outbox_id: int = row[0]
    return outbox_id


def _ids(connection: Connection) -> list[int]:
    rows = connection.execute("SELECT outbox_id FROM outbox ORDER BY outbox_id")
    return [row[0] for row in rows]


def test_the_command_deletes_only_what_was_sent_long_ago(
    migrated: Connection, postgres_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _add(migrated, sent_days_ago=31)
    recent = _add(migrated, sent_days_ago=29)
    unsent = _add(migrated, sent_days_ago=None)
    monkeypatch.setenv("DATABASE_URL", postgres_url)
    cutoff = datetime.now(UTC) - timedelta(days=30)
    assert PostgresOutboxRetention(migrated).count_published_before(cutoff) == 1

    assert main(["--dry-run"], configure_logging=lambda _: None) == 0
    assert _ids(migrated) == [old, recent, unsent]

    assert main([], configure_logging=lambda _: None) == 0
    assert _ids(migrated) == [recent, unsent]


def test_a_batch_takes_no_more_than_its_limit_and_the_caller_commits(
    migrated: Connection, postgres_url: str
) -> None:
    ids = [_add(migrated, sent_days_ago=40) for _ in range(3)]
    cutoff = datetime.now(UTC) - timedelta(days=30)

    with psycopg.connect(postgres_url) as connection:
        retention = PostgresOutboxRetention(connection)
        assert retention.count_published_before(cutoff) == 3
        assert retention.delete_published_before(cutoff, 2) == 2
        assert _ids(connection) == ids[2:]
        connection.rollback()

    assert _ids(migrated) == ids


def test_it_does_not_wait_for_rows_the_relay_holds(
    migrated: Connection, postgres_url: str
) -> None:
    unsent = _add(migrated, sent_days_ago=None)
    _add(migrated, sent_days_ago=40)

    with (
        psycopg.connect(postgres_url) as relay,
        psycopg.connect(postgres_url) as cleanup,
    ):
        claimed = PostgresOutbox(relay).claim_unpublished(10)
        cleanup.execute("SET LOCAL lock_timeout = '2s'")
        cutoff = datetime.now(UTC) - timedelta(days=30)

        assert PostgresOutboxRetention(cleanup).delete_published_before(cutoff, 10) == 1

        assert [row.outbox_id for row in claimed] == [unsent]


def test_two_cleanups_at_once_take_different_rows(
    migrated: Connection, postgres_url: str
) -> None:
    for _ in range(3):
        _add(migrated, sent_days_ago=40)
    cutoff = datetime.now(UTC) - timedelta(days=30)

    with psycopg.connect(postgres_url) as one, psycopg.connect(postgres_url) as two:
        two.execute("SET LOCAL lock_timeout = '2s'")
        assert PostgresOutboxRetention(one).delete_published_before(cutoff, 2) == 2
        assert PostgresOutboxRetention(two).delete_published_before(cutoff, 2) == 1


def test_a_row_being_marked_unsent_is_not_deleted(
    migrated: Connection, postgres_url: str
) -> None:
    row = _add(migrated, sent_days_ago=40)
    cutoff = datetime.now(UTC) - timedelta(days=30)

    with (
        psycopg.connect(postgres_url) as person,
        psycopg.connect(postgres_url) as cleanup,
    ):
        cleanup.execute("SET LOCAL lock_timeout = '2s'")
        person.execute("UPDATE outbox SET published_at = NULL")
        assert PostgresOutboxRetention(cleanup).delete_published_before(cutoff, 10) == 0

    assert _ids(migrated) == [row]
