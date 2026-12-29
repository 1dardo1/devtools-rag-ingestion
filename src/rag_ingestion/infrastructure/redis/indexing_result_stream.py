"""`RedisIndexingResultStream`: retrieval's reports, read with a consumer group.

The wire's shape is the contracts package's (`devtools-rag-contracts` ADR 0012):
an entry has two fields, `event_type` and a JSON `payload`. ADR 0032.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, cast

import redis
from rag_contracts.events import (
    INDEXED_EVENT_TYPE,
    INDEXING_FAILED_EVENT_TYPE,
    RESULT_STREAM_NAME,
    DocumentIndexed,
    DocumentIndexingFailed,
)
from redis.exceptions import RedisError, ResponseError

from rag_ingestion.domain.document_id import DocumentId
from rag_ingestion.domain.errors import EventBrokerError
from rag_ingestion.domain.indexing_report import (
    IndexingOutcome,
    IndexingReport,
    MissingEntry,
    StreamEntry,
    UndecodableEntry,
    UnknownEventEntry,
)

GROUP_NAME: Final = "ingestion"
# Fixed, not one per run: a pending entry belongs to a consumer's name, and a
# name nobody reads again would keep it for ever.
CONSUMER_NAME: Final = "ingestion-consumer"

_NEW_ENTRIES = ">"

# One stream's reply to `XREADGROUP`: `[[stream, [(entry_id, fields), ...]]]`.
type _Reply = list[tuple[bytes, list[tuple[bytes, dict[bytes, bytes]]]]]


def _decode(entry_id: str, fields: dict[bytes, bytes]) -> StreamEntry:
    if not fields:
        return MissingEntry(entry_id)
    try:
        event_type = fields[b"event_type"].decode()
        if event_type == INDEXED_EVENT_TYPE:
            indexed = DocumentIndexed.model_validate_json(fields[b"payload"])
            return IndexingReport(
                entry_id, DocumentId(indexed.document_id), IndexingOutcome.INDEXED
            )
        if event_type == INDEXING_FAILED_EVENT_TYPE:
            failed = DocumentIndexingFailed.model_validate_json(fields[b"payload"])
            return IndexingReport(
                entry_id,
                DocumentId(failed.document_id),
                IndexingOutcome.FAILED,
                failed.reason,
            )
    # A missing field, text that is not UTF-8 or a payload the contract refuses
    # (pydantic's `ValidationError` is a `ValueError`).
    except KeyError, ValueError:
        return UndecodableEntry(entry_id)
    return UnknownEventEntry(entry_id, event_type)


@dataclass(frozen=True, slots=True)
class RedisIndexingResultStream:
    """Reads with `XREADGROUP`, never blocking, and acknowledges with `XACK`.

    The client comes from `event_broker.connect`: same timeouts, no retries.
    """

    client: redis.Redis

    def ensure_group(self) -> None:
        """Create the group, and the stream if nothing has been published.

        From id `0`, so that entries published before the group existed are read.
        """
        try:
            self.client.xgroup_create(
                RESULT_STREAM_NAME, GROUP_NAME, id="0", mkstream=True
            )
        except ResponseError as error:
            if not str(error).startswith("BUSYGROUP"):
                message = "Redis refused to create the consumer group"
                raise EventBrokerError(message) from error
        except RedisError as error:
            message = "Redis did not create the consumer group"
            raise EventBrokerError(message) from error

    def read_pending(self, after: str, limit: int) -> Sequence[StreamEntry]:
        """Return this consumer's unacknowledged entries after `after`."""
        return self._read(after, limit)

    def read_new(self, limit: int) -> Sequence[StreamEntry]:
        """Return entries no consumer of the group has been given."""
        return self._read(_NEW_ENTRIES, limit)

    def acknowledge(self, entry_ids: Sequence[str]) -> None:
        """Acknowledge the entries in one command."""
        try:
            self.client.xack(RESULT_STREAM_NAME, GROUP_NAME, *entry_ids)
        except RedisError as error:
            message = f"Redis did not acknowledge {len(entry_ids)} entries"
            raise EventBrokerError(message) from error

    def _read(self, start: str, limit: int) -> list[StreamEntry]:
        try:
            reply = self.client.xreadgroup(
                GROUP_NAME, CONSUMER_NAME, {RESULT_STREAM_NAME: start}, count=limit
            )
        except RedisError as error:
            message = "Redis did not return the indexing reports"
            raise EventBrokerError(message) from error
        return [
            _decode(entry_id.decode(), fields or {})
            for _, entries in cast("_Reply", reply or [])
            for entry_id, fields in entries
        ]
