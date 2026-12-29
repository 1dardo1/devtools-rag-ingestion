"""A Redis that is not there: every failure is the domain's `EventBrokerError`."""

from collections.abc import Callable

import pytest

from rag_ingestion.domain.errors import EventBrokerError
from rag_ingestion.infrastructure.redis.event_broker import connect
from rag_ingestion.infrastructure.redis.indexing_result_stream import (
    RedisIndexingResultStream,
)

# Nothing listens on port 1.
_NOWHERE = "redis://localhost:1/0"


@pytest.mark.parametrize(
    "call",
    [
        lambda stream: stream.ensure_group(),
        lambda stream: stream.read_new(1),
        lambda stream: stream.read_pending("0", 1),
        lambda stream: stream.acknowledge(["1-0"]),
    ],
)
def test_it_raises_the_domains_error(
    call: Callable[[RedisIndexingResultStream], object],
) -> None:
    stream = RedisIndexingResultStream(connect(_NOWHERE))

    with pytest.raises(EventBrokerError):
        call(stream)
