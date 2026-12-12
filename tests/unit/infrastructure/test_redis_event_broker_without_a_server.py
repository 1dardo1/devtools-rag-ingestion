"""`RedisEventBroker`'s failure and configuration, with no Redis server.

Nothing here mocks the client (`docs/COLLABORATION.md` section 7). A server that
is not there is a real failure the real client raises, and it is the case the
relay's retries depend on: the adapter must turn it into `EventBrokerError`.
What a server *does* with an entry is proved in
`tests/integration/test_redis_event_broker.py`.
"""

import socket
from datetime import UTC, datetime

import pytest

from rag_ingestion.domain.errors import EventBrokerError
from rag_ingestion.domain.outbox_row import OutboxRow
from rag_ingestion.infrastructure.redis.event_broker import (
    CONNECT_TIMEOUT_IN_SECONDS,
    MAX_STREAM_LENGTH,
    READ_TIMEOUT_IN_SECONDS,
    RedisEventBroker,
    connect,
)

_ROW = OutboxRow(
    outbox_id=7,
    event_type="DocumentIngested",
    payload={"document_id": "d"},
    occurred_at=datetime(2026, 12, 12, 9, 0, tzinfo=UTC),
)


def _a_port_nobody_listens_on() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def test_a_server_that_is_not_there_is_an_event_broker_error() -> None:
    broker = RedisEventBroker(
        connect(f"redis://127.0.0.1:{_a_port_nobody_listens_on()}/0")
    )

    with pytest.raises(EventBrokerError):
        broker.publish(_ROW)


def test_the_error_does_not_carry_the_url() -> None:
    url = f"redis://127.0.0.1:{_a_port_nobody_listens_on()}/0"

    with pytest.raises(EventBrokerError) as caught:
        RedisEventBroker(connect(url)).publish(_ROW)

    assert url not in str(caught.value)
    assert "7" in str(caught.value)


def test_the_client_has_explicit_timeouts_and_no_retries_of_its_own() -> None:
    client = connect("redis://localhost:6379/0")
    kwargs = client.connection_pool.connection_kwargs

    assert kwargs["socket_connect_timeout"] == CONNECT_TIMEOUT_IN_SECONDS
    assert kwargs["socket_timeout"] == READ_TIMEOUT_IN_SECONDS
    assert CONNECT_TIMEOUT_IN_SECONDS < READ_TIMEOUT_IN_SECONDS
    # ADR 0028 owns retries: a second layer would multiply the time the batch's
    # row locks are held.
    assert not kwargs.get("retry_on_timeout", False)
    retry = client.get_retry()
    assert retry is not None
    assert retry.get_retries() == 0


def test_the_bound_is_the_one_adr_0029_decided() -> None:
    assert MAX_STREAM_LENGTH == 100_000
