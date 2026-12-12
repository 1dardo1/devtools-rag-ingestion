"""The relay command against a real PostgreSQL and a real Redis.

What a fake cannot show is under test here: that the command's own connection
holds the row locks while a batch is sent (it is not in autocommit mode), and that
a batch that fails leaves every one of its rows unpublished. ADR 0013, ADR 0028.
"""

import json
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
import redis
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb
from rag_contracts.events import STREAM_NAME

from rag_ingestion import relay
from rag_ingestion.application.get_event_backlog import GetEventBacklog
from rag_ingestion.application.relay_outbox import RelayOutbox
from rag_ingestion.domain.errors import EventBrokerError
from rag_ingestion.domain.outbox_row import OutboxRow
from rag_ingestion.infrastructure.postgres.event_backlog import PostgresEventBacklog
from rag_ingestion.infrastructure.postgres.outbox import PostgresOutbox
from rag_ingestion.infrastructure.redis.event_broker import RedisEventBroker, connect
from rag_ingestion.infrastructure.system_clock import SystemClock

pytestmark = pytest.mark.integration

type Connection = psycopg.Connection[TupleRow]

_INSERT = (
    "INSERT INTO outbox (event_type, payload, occurred_at)"
    " VALUES ('DocumentIngested', %s, %s) RETURNING outbox_id"
)


def _add_rows(connection: Connection, count: int) -> list[int]:
    occurred_at = datetime.now(UTC) - timedelta(minutes=5)
    ids: list[int] = []
    for n in range(count):
        row = connection.execute(_INSERT, (Jsonb({"n": n}), occurred_at)).fetchone()
        assert row is not None
        ids.append(row[0])
    return ids


def _published_ats(connection: Connection) -> list[datetime | None]:
    rows = connection.execute(
        "SELECT published_at FROM outbox ORDER BY outbox_id"
    ).fetchall()
    return [row[0] for row in rows]


@pytest.fixture
def client(redis_url: str) -> Iterator[redis.Redis]:
    client = connect(redis_url)
    client.delete(STREAM_NAME)
    yield client
    client.delete(STREAM_NAME)
    client.close()


@pytest.fixture
def environment(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    postgres_url: str,
    redis_url: str,
) -> None:
    monkeypatch.chdir(tmp_path)  # no `.env`
    monkeypatch.setenv("DATABASE_URL", postgres_url)
    monkeypatch.setenv("REDIS_URL", redis_url)
    monkeypatch.setenv("RELAY_BATCH_SIZE", "2")


def _once() -> int:
    return relay.main(
        ["--once"], sleep=lambda _: None, configure_logging=lambda _level: None
    )


@pytest.mark.usefixtures("environment")
class TestTheCommand:
    def test_once_sends_every_row_and_marks_them(
        self, migrated: Connection, client: redis.Redis
    ) -> None:
        _add_rows(migrated, 5)

        assert _once() == relay.EXIT_OK

        entries = client.xrange(STREAM_NAME)
        assert entries is not None
        assert len(entries) == 5
        for index, (_, fields) in enumerate(entries):
            assert fields is not None
            assert fields[b"event_type"] == b"DocumentIngested"
            assert json.loads(fields[b"payload"]) == {"n": index}
        assert all(stamp is not None for stamp in _published_ats(migrated))

    def test_an_empty_outbox_sends_nothing_and_succeeds(
        self, migrated: Connection, client: redis.Redis
    ) -> None:
        assert _once() == relay.EXIT_OK
        assert client.xlen(STREAM_NAME) == 0

    def test_the_rows_stay_locked_while_a_batch_is_sent(
        self,
        migrated: Connection,
        client: redis.Redis,
        postgres_url: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A second connection sees the claimed rows as locked, mid-run.

        Fails if the command's connection is ever put in autocommit mode: the
        locks would be gone the moment the claim returned.
        """
        _add_rows(migrated, 2)  # one batch, with RELAY_BATCH_SIZE=2
        seen: list[list[int]] = []
        original = RedisEventBroker.publish

        def spy(self: RedisEventBroker, row: OutboxRow) -> None:
            if not seen:
                with psycopg.connect(postgres_url, autocommit=True) as other:
                    free = other.execute(
                        "SELECT outbox_id FROM outbox WHERE published_at IS NULL"
                        " FOR UPDATE SKIP LOCKED"
                    ).fetchall()
                seen.append([r[0] for r in free])
            original(self, row)

        monkeypatch.setattr(RedisEventBroker, "publish", spy)

        assert _once() == relay.EXIT_OK
        assert seen == [[]]

    def test_an_unreachable_redis_leaves_every_row_unpublished(
        self,
        migrated: Connection,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        _add_rows(migrated, 3)
        monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:1/0")

        assert _once() == relay.EXIT_RELAY_FAILED

        assert _published_ats(migrated) == [None, None, None]
        text = caplog.text
        assert "127.0.0.1" not in text


def test_a_failing_broker_leaves_every_row_unpublished(
    migrated: Connection, redis_url: str, postgres_url: str, client: redis.Redis
) -> None:
    """The third row fails after the first two were really sent.

    Nothing may be marked: the batch is one transaction, the failure rolls it
    back, and the two rows Redis already took are sent again next run, which is
    the at-least-once delivery ADR 0003 accepts.
    """
    _add_rows(migrated, 3)

    last = migrated.execute("SELECT max(outbox_id) FROM outbox").fetchone()
    assert last is not None
    third_id: int = last[0]

    class Broker:
        def __init__(self) -> None:
            self.real = RedisEventBroker(client)

        def publish(self, row: OutboxRow) -> None:
            if row.outbox_id == third_id:
                raise EventBrokerError
            self.real.publish(row)

    @contextmanager
    def open_run() -> Iterator[relay.RunResources]:
        connection = psycopg.connect(postgres_url, autocommit=False)
        clock = SystemClock()
        try:
            yield relay.RunResources(
                relay=RelayOutbox(
                    outbox=PostgresOutbox(connection),
                    broker=Broker(),
                    clock=clock,
                    sleep=lambda _: None,
                    batch_size=10,
                ),
                backlog=GetEventBacklog(
                    backlog=PostgresEventBacklog(connection), clock=clock
                ),
                commit=connection.commit,
                rollback=connection.rollback,
            )
        finally:
            connection.close()

    status = relay.run_cycle(open_run, stop=threading.Event(), alarm_after_seconds=None)

    assert status == relay.EXIT_RELAY_FAILED
    assert client.xlen(STREAM_NAME) == 2
    assert _published_ats(migrated) == [None, None, None]


def test_a_failure_marking_after_real_sends_leaves_every_row_unpublished(
    migrated: Connection, postgres_url: str, client: redis.Redis
) -> None:
    """Both rows reach Redis, then marking fails: rolled back, never committed."""
    _add_rows(migrated, 2)
    events: list[str] = []

    class FailingMark:
        def __init__(self, real: PostgresOutbox) -> None:
            self.real = real

        def claim_unpublished(self, limit: int) -> Sequence[OutboxRow]:
            return self.real.claim_unpublished(limit)

        def mark_published(
            self, outbox_ids: Sequence[int], published_at: datetime
        ) -> None:
            raise OSError

    @contextmanager
    def open_run() -> Iterator[relay.RunResources]:
        connection = psycopg.connect(postgres_url, autocommit=False)
        clock = SystemClock()

        def commit() -> None:
            events.append("commit")
            connection.commit()

        def rollback() -> None:
            events.append("rollback")
            connection.rollback()

        try:
            yield relay.RunResources(
                relay=RelayOutbox(
                    outbox=FailingMark(PostgresOutbox(connection)),
                    broker=RedisEventBroker(client),
                    clock=clock,
                    sleep=lambda _: None,
                    batch_size=10,
                ),
                backlog=GetEventBacklog(
                    backlog=PostgresEventBacklog(connection), clock=clock
                ),
                commit=commit,
                rollback=rollback,
            )
        finally:
            connection.close()

    status = relay.run_cycle(open_run, stop=threading.Event(), alarm_after_seconds=None)

    assert status == relay.EXIT_RELAY_FAILED
    assert events == ["rollback"]
    assert client.xlen(STREAM_NAME) == 2
    assert _published_ats(migrated) == [None, None]
