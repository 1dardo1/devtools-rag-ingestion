"""`RedisEventBroker`: one outbox row becomes one entry on the stream.

The relay (`RelayOutbox`) retries, marks and rolls back; this adapter does one
thing, which is to send a row and to say, in the domain's own error, when it
could not. ADR 0028, ADR 0029 and ADR 0030.
"""

import json
from dataclasses import dataclass

import redis
from rag_contracts.events import STREAM_NAME
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry
from redis.typing import EncodableT

from rag_ingestion.domain.errors import EventBrokerError
from rag_ingestion.domain.outbox_row import OutboxRow

# The connect timeout is shorter than the read timeout: a host that does not
# answer is known sooner than a command that is slow. They are the adapter's
# own decision (nothing in the ADRs fixes them), and with the use case's waits of
# 1, 2 and 4 seconds they bound how long one row can hold a batch's locks.
CONNECT_TIMEOUT_IN_SECONDS = 2.0
READ_TIMEOUT_IN_SECONDS = 5.0

# ADR 0029: the stream's approximate length. `~` lets Redis trim in whole
# internal blocks, which is cheaper, so the stream can briefly hold a little more.
MAX_STREAM_LENGTH = 100_000


def connect(url: str) -> redis.Redis:
    """Build the client for one relay run, from the configured URL.

    **One client per run, reused for every row.** The URL carries the credential
    and the TLS choice (`rediss://`), so it is neither logged nor put in an error.

    **No retries of its own.** ADR 0028 owns them: the use case waits 1, 2 and 4
    seconds, and a second layer here would multiply the time the batch's row
    locks are held and would hide the failure the backlog alarm relies on. The
    client builds a default `Retry` when it is given none, so zero is said
    explicitly rather than assumed.
    """
    return redis.Redis.from_url(
        url,
        socket_connect_timeout=CONNECT_TIMEOUT_IN_SECONDS,
        socket_timeout=READ_TIMEOUT_IN_SECONDS,
        retry=Retry(NoBackoff(), 0),
    )


@dataclass(frozen=True, slots=True)
class RedisEventBroker:
    """Sends each row to the stream with `XADD`, one command per row.

    **The entry has two fields, `event_type` and `payload`**, the second being
    the JSON text the contracts package wrote into the outbox row, unchanged
    (`devtools-rag-contracts` ADR 0007, "The shape of a stream entry"). The
    stream's name is the contract's, `STREAM_NAME`, unless the caller names
    another.

    **Any error from the client is an `EventBrokerError`**, because it is the one
    error the relay retries. The message names the row and not the server, and
    never the URL.
    """

    client: redis.Redis
    stream_name: str = STREAM_NAME

    def publish(self, row: OutboxRow) -> None:
        """Send one row, or raise `EventBrokerError` if Redis did not take it."""
        # The client's stubs ask for this invariant type; a plain `dict[str, str]`
        # is refused.
        fields: dict[EncodableT, EncodableT] = {
            "event_type": row.event_type,
            "payload": json.dumps(row.payload),
        }
        try:
            self.client.xadd(
                self.stream_name,
                fields,
                maxlen=MAX_STREAM_LENGTH,
                approximate=True,
            )
        except RedisError as error:
            message = f"Redis did not take outbox row {row.outbox_id}"
            raise EventBrokerError(message) from error
