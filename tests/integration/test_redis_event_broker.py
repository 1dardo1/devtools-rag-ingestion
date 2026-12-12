"""`RedisEventBroker` against a real Redis.

Never a mocked client: what the server does with an entry, and what it answers
when it refuses one, is exactly what is under test. ADR 0011 and ADR 0029.
"""

import json
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
import redis
from rag_contracts.events import STREAM_NAME

from rag_ingestion.domain.errors import EventBrokerError
from rag_ingestion.domain.outbox_row import OutboxRow
from rag_ingestion.infrastructure.redis import event_broker
from rag_ingestion.infrastructure.redis.event_broker import RedisEventBroker, connect

pytestmark = pytest.mark.integration

_OCCURRED_AT = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
_STREAM = "test:relay"


def _row(outbox_id: int = 1) -> OutboxRow:
    return OutboxRow(
        outbox_id=outbox_id,
        event_type="DocumentIngested",
        payload={"document_id": f"doc-{outbox_id}", "metadata": {"n": [1, 2]}},
        occurred_at=_OCCURRED_AT,
    )


def _text(value: bytes | str) -> str:
    return value.decode() if isinstance(value, bytes) else value


def _entries(
    client: redis.Redis, *, newest_first: bool = False
) -> list[dict[str, str]]:
    """The stream's entries as plain text maps, whatever the client's decoding."""
    read = client.xrevrange if newest_first else client.xrange
    entries = read(_STREAM)
    assert entries is not None
    return [
        {_text(key): _text(value) for key, value in (fields or {}).items()}
        for _, fields in entries
    ]


@pytest.fixture
def client(redis_url: str) -> Iterator[redis.Redis]:
    client = connect(redis_url)
    client.delete(_STREAM, STREAM_NAME)
    yield client
    client.delete(_STREAM, STREAM_NAME)
    client.close()


def test_a_row_becomes_one_entry_with_the_payload_unchanged(
    client: redis.Redis,
) -> None:
    row = _row()

    RedisEventBroker(client, stream_name=_STREAM).publish(row)

    assert _entries(client) == [
        {"event_type": "DocumentIngested", "payload": json.dumps(row.payload)}
    ]
    assert json.loads(_entries(client)[0]["payload"]) == row.payload


def test_the_stream_is_the_contracts_unless_another_is_named(
    client: redis.Redis,
) -> None:
    RedisEventBroker(client).publish(_row())

    assert client.xlen(STREAM_NAME) == 1


def test_the_stream_is_bounded_and_the_oldest_entries_go_first(
    client: redis.Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Approximate trimming removes whole internal blocks, so a small stream is
    # never trimmed at the real bound. One entry per block makes the bound
    # visible at a count a test can afford; the real figure is held below.
    client.config_set("stream-node-max-entries", 1)
    monkeypatch.setattr(event_broker, "MAX_STREAM_LENGTH", 5)
    broker = RedisEventBroker(client, stream_name=_STREAM)

    for outbox_id in range(1, 31):
        broker.publish(_row(outbox_id))

    assert client.xlen(_STREAM) <= 6
    newest = json.loads(_entries(client, newest_first=True)[0]["payload"])
    assert newest["document_id"] == "doc-30"


def test_a_refusal_from_the_server_is_an_event_broker_error(
    client: redis.Redis,
) -> None:
    client.set(_STREAM, "not a stream")

    with pytest.raises(EventBrokerError):
        RedisEventBroker(client, stream_name=_STREAM).publish(_row(9))

    client.delete(_STREAM)
