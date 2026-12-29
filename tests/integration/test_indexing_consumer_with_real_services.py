"""The indexing consumer against a real PostgreSQL and a real Redis.

The entries are written the way retrieval will write them, with the contracts
package's models. ADR 0032.
"""

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import psycopg
import pytest
import redis
from psycopg.rows import TupleRow
from rag_contracts.events import (
    INDEXED_EVENT_TYPE,
    INDEXING_FAILED_EVENT_TYPE,
    RESULT_STREAM_NAME,
    DocumentIndexed,
    DocumentIndexingFailed,
)

from rag_ingestion import indexing_consumer
from rag_ingestion.application.record_indexing_result import RecordIndexingResult
from rag_ingestion.domain.collection import Collection
from rag_ingestion.domain.collection_id import CollectionId
from rag_ingestion.domain.content_hash import ContentHash
from rag_ingestion.domain.doc_type import DocType
from rag_ingestion.domain.document import Document
from rag_ingestion.domain.document_id import DocumentId
from rag_ingestion.domain.errors import EventBrokerError
from rag_ingestion.domain.indexing_report import (
    IndexingOutcome,
    IndexingReport,
    MissingEntry,
    UndecodableEntry,
    UnknownEventEntry,
)
from rag_ingestion.domain.metadata import Metadata
from rag_ingestion.infrastructure.postgres.collection_repository import (
    PostgresCollectionRepository,
)
from rag_ingestion.infrastructure.postgres.document_repository import (
    PostgresDocumentRepository,
)
from rag_ingestion.infrastructure.redis.event_broker import connect
from rag_ingestion.infrastructure.redis.indexing_result_stream import (
    GROUP_NAME,
    RedisIndexingResultStream,
)

pytestmark = pytest.mark.integration

type Connection = psycopg.Connection[TupleRow]

_ID = UUID("6f1c2a53-6c5e-4c38-9d3f-0d6a3f1f2b11")


@pytest.fixture
def client(redis_url: str) -> Iterator[redis.Redis]:
    client = connect(redis_url)
    client.delete(RESULT_STREAM_NAME)
    yield client
    client.delete(RESULT_STREAM_NAME)
    client.close()


def _stream(client: redis.Redis) -> RedisIndexingResultStream:
    stream = RedisIndexingResultStream(client)
    stream.ensure_group()
    return stream


def _add(client: redis.Redis, event_type: str, payload: str) -> str:
    entry_id = client.xadd(
        RESULT_STREAM_NAME, {"event_type": event_type, "payload": payload}
    )
    assert isinstance(entry_id, bytes)
    return entry_id.decode()


def _indexed(client: redis.Redis, document_id: UUID) -> str:
    event = DocumentIndexed(document_id=document_id)
    return _add(client, INDEXED_EVENT_TYPE, event.model_dump_json())


def _failed(client: redis.Redis, document_id: UUID) -> str:
    event = DocumentIndexingFailed(document_id=document_id, reason="not_text")
    return _add(client, INDEXING_FAILED_EVENT_TYPE, event.model_dump_json())


def _pending_count(client: redis.Redis) -> int:
    summary = client.xpending(RESULT_STREAM_NAME, GROUP_NAME)
    assert isinstance(summary, dict)
    return int(summary["pending"])


class TestTheRedisAdapter:
    def test_entries_published_before_the_group_existed_are_read(
        self, client: redis.Redis
    ) -> None:
        first = _indexed(client, _ID)
        second = _failed(client, _ID)

        read = _stream(client).read_new(10)

        assert read == [
            IndexingReport(first, DocumentId(_ID), IndexingOutcome.INDEXED),
            IndexingReport(second, DocumentId(_ID), IndexingOutcome.FAILED, "not_text"),
        ]

    def test_creating_the_group_twice_is_not_a_failure(
        self, client: redis.Redis
    ) -> None:
        _stream(client)

        assert _stream(client).read_new(10) == []

    def test_an_unacknowledged_entry_is_pending_until_acknowledged(
        self, client: redis.Redis
    ) -> None:
        entry_id = _indexed(client, _ID)
        stream = _stream(client)
        stream.read_new(10)

        assert [e.entry_id for e in stream.read_pending("0", 10)] == [entry_id]
        assert stream.read_pending(entry_id, 10) == []
        stream.acknowledge([entry_id])
        assert stream.read_pending("0", 10) == []

    def test_an_unknown_type_and_a_poison_entry_are_told_apart(
        self, client: redis.Redis
    ) -> None:
        unknown = _add(client, "DocumentArchived", "not even JSON")
        poison = [
            _add(client, INDEXED_EVENT_TYPE, "not JSON"),
            _add(client, INDEXED_EVENT_TYPE, '{"document_id": "nope"}'),
            _add(
                client,
                INDEXED_EVENT_TYPE,
                f'{{"document_id": "{_ID}", "schema_version": 2}}',
            ),
        ]
        no_type = client.xadd(RESULT_STREAM_NAME, {"payload": "{}"})
        assert isinstance(no_type, bytes)

        read = _stream(client).read_new(10)

        assert read == [
            UnknownEventEntry(unknown, "DocumentArchived"),
            *[UndecodableEntry(entry_id) for entry_id in poison],
            UndecodableEntry(no_type.decode()),
        ]

    def test_a_pending_entry_that_was_trimmed_is_reported_missing(
        self, client: redis.Redis
    ) -> None:
        entry_id = _indexed(client, _ID)
        stream = _stream(client)
        stream.read_new(10)
        client.xdel(RESULT_STREAM_NAME, entry_id)

        assert stream.read_pending("0", 10) == [MissingEntry(entry_id)]

    def test_a_refusal_from_the_server_is_an_event_broker_error(
        self, client: redis.Redis
    ) -> None:
        client.set(RESULT_STREAM_NAME, "not a stream")

        with pytest.raises(EventBrokerError):
            RedisIndexingResultStream(client).ensure_group()


def _stored_document(connection: Connection) -> DocumentId:
    collection_id = CollectionId.generate()
    collection = Collection(collection_id=collection_id, name=str(collection_id.value))
    PostgresCollectionRepository(connection).add(collection)
    document = Document(
        document_id=DocumentId.generate(),
        collection_id=collection.collection_id,
        content_hash=ContentHash.of(str(collection.collection_id).encode()),
        size_in_bytes=3,
        metadata=Metadata(source_library="fastapi", doc_type=DocType.TUTORIAL),
        ingested_at=datetime(2026, 12, 29, tzinfo=UTC),
    )
    PostgresDocumentRepository(connection).add(document, b"abc")
    return document.document_id


def _status(connection: Connection, document_id: DocumentId) -> str:
    row = connection.execute(
        "SELECT status FROM documents WHERE document_id = %s", (document_id.value,)
    ).fetchone()
    assert row is not None
    status: str = row[0]
    return status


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


def _main() -> int:
    return indexing_consumer.main(["--once"], configure_logging=lambda _: None)


@pytest.mark.usefixtures("environment")
class TestTheCommand:
    def test_reports_become_statuses_and_are_acknowledged(
        self,
        migrated: psycopg.Connection[TupleRow],
        client: redis.Redis,
    ) -> None:
        indexed = _stored_document(migrated)
        failed = _stored_document(migrated)
        _indexed(client, indexed.value)
        _failed(client, failed.value)

        assert _main() == 0

        assert _status(migrated, indexed) == "indexed"
        assert _status(migrated, failed) == "failed"
        assert _pending_count(client) == 0

    def test_a_failure_part_way_keeps_nothing_and_the_batch_is_redelivered(
        self,
        migrated: psycopg.Connection[TupleRow],
        client: redis.Redis,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        documents = [_stored_document(migrated) for _ in range(2)]
        for document_id in documents:
            _indexed(client, document_id.value)
        execute = RecordIndexingResult.execute
        calls: list[DocumentId] = []

        def fail_the_second(
            self: RecordIndexingResult,
            document_id: DocumentId,
            outcome: IndexingOutcome,
        ) -> object:
            calls.append(document_id)
            if len(calls) == 2:
                raise OSError
            return execute(self, document_id, outcome)

        with monkeypatch.context() as patched:
            patched.setattr(RecordIndexingResult, "execute", fail_the_second)
            assert _main() == 1

        assert [_status(migrated, d) for d in documents] == ["pending"] * 2
        assert _pending_count(client) == 2
        assert _main() == 0
        assert [_status(migrated, d) for d in documents] == ["indexed"] * 2
        assert _pending_count(client) == 0

    def test_an_idle_run_opens_no_database_connection(
        self, client: redis.Redis, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Nothing listens there, so connecting would fail the run.
        monkeypatch.setenv("DATABASE_URL", "postgresql://localhost:1/none")

        assert _main() == 0
