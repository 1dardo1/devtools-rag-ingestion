"""`PostgresDocumentStatusRecorder` and `RecordIndexingResult` against PostgreSQL.

The lock is the point, and only two connections holding two transactions show it.
"""

import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from http import HTTPStatus
from typing import TYPE_CHECKING

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import TupleRow

from rag_ingestion.application.record_indexing_result import (
    RecordIndexingResult,
    RecordingResult,
)
from rag_ingestion.config import Settings
from rag_ingestion.domain.collection import Collection
from rag_ingestion.domain.collection_id import CollectionId
from rag_ingestion.domain.content_hash import ContentHash
from rag_ingestion.domain.doc_type import DocType
from rag_ingestion.domain.document import Document
from rag_ingestion.domain.document_id import DocumentId
from rag_ingestion.domain.indexing_report import IndexingOutcome
from rag_ingestion.domain.metadata import Metadata
from rag_ingestion.infrastructure.postgres.collection_repository import (
    PostgresCollectionRepository,
)
from rag_ingestion.infrastructure.postgres.document_repository import (
    PostgresDocumentRepository,
)
from rag_ingestion.infrastructure.postgres.document_status_recorder import (
    PostgresDocumentStatusRecorder,
)
from rag_ingestion.main import build

pytestmark = pytest.mark.integration

type Connection = psycopg.Connection[TupleRow]

_CONTENT = b"Indexed or not, the bytes stay as they were."

if TYPE_CHECKING:
    # `mypy --strict` is the assertion that the adapter satisfies its port.
    from rag_ingestion.domain.ports import DocumentStatusRecorder

    def _port_is_satisfied(
        recorder: PostgresDocumentStatusRecorder,
    ) -> DocumentStatusRecorder:
        return recorder


def _stored_document(connection: Connection) -> DocumentId:
    collection = Collection(collection_id=CollectionId.generate(), name="fastapi-docs")
    PostgresCollectionRepository(connection).add(collection)
    document = Document(
        document_id=DocumentId.generate(),
        collection_id=collection.collection_id,
        content_hash=ContentHash.of(_CONTENT),
        size_in_bytes=len(_CONTENT),
        metadata=Metadata(source_library="fastapi", doc_type=DocType.TUTORIAL),
        ingested_at=datetime(2026, 12, 29, tzinfo=UTC),
    )
    PostgresDocumentRepository(connection).add(document, _CONTENT)
    return document.document_id


def _record(
    connection: Connection, document_id: DocumentId, outcome: IndexingOutcome
) -> RecordingResult:
    recorder = PostgresDocumentStatusRecorder(connection)
    return RecordIndexingResult(documents=recorder).execute(document_id, outcome)


def _row(connection: Connection, document_id: DocumentId) -> dict[str, object]:
    cursor = connection.execute(
        "SELECT to_jsonb(d) FROM documents AS d WHERE document_id = %s",
        (document_id.value,),
    )
    found = cursor.fetchone()
    assert found is not None
    row: dict[str, object] = found[0]
    return row


def test_only_the_status_column_is_written(migrated: Connection) -> None:
    document_id = _stored_document(migrated)
    before = _row(migrated, document_id)

    _record(migrated, document_id, IndexingOutcome.INDEXED)

    assert _row(migrated, document_id) == before | {"status": "indexed"}


def test_an_unknown_document_is_reported_as_such(migrated: Connection) -> None:
    result = _record(migrated, DocumentId.generate(), IndexingOutcome.INDEXED)

    assert result is RecordingResult.UNKNOWN_DOCUMENT


def test_nothing_is_committed_for_the_caller(
    migrated: Connection, postgres_url: str
) -> None:
    document_id = _stored_document(migrated)

    with psycopg.connect(postgres_url) as caller:
        _record(caller, document_id, IndexingOutcome.INDEXED)
        caller.rollback()

    assert _row(migrated, document_id)["status"] == "pending"


def test_the_row_stays_locked_between_the_read_and_the_write(
    migrated: Connection, postgres_url: str
) -> None:
    document_id = _stored_document(migrated)

    with (
        psycopg.connect(postgres_url) as holder,
        psycopg.connect(postgres_url) as other,
    ):
        PostgresDocumentStatusRecorder(holder).get_for_update(document_id)

        # An adapter that committed here would let the other connection in.
        with pytest.raises(psycopg.errors.LockNotAvailable):
            other.execute(
                "SELECT 1 FROM documents WHERE document_id = %s FOR UPDATE NOWAIT",
                (document_id.value,),
            )
        other.rollback()
        holder.rollback()


def test_the_row_stays_locked_after_the_write(
    migrated: Connection, postgres_url: str
) -> None:
    document_id = _stored_document(migrated)

    with (
        psycopg.connect(postgres_url) as holder,
        psycopg.connect(postgres_url) as other,
    ):
        recorder = PostgresDocumentStatusRecorder(holder)
        document = recorder.get_for_update(document_id)
        assert document is not None
        document.start_processing()
        document.mark_indexed()
        recorder.save_status(document)

        # A commit anywhere inside `save_status` would release the lock here.
        with pytest.raises(psycopg.errors.LockNotAvailable):
            other.execute(
                "SELECT 1 FROM documents WHERE document_id = %s FOR UPDATE NOWAIT",
                (document_id.value,),
            )
        other.rollback()
        holder.rollback()


def test_a_concurrent_conflicting_report_waits_and_then_loses(
    migrated: Connection, postgres_url: str
) -> None:
    document_id = _stored_document(migrated)

    with (
        psycopg.connect(postgres_url) as first,
        psycopg.connect(postgres_url) as second,
        ThreadPoolExecutor(max_workers=1) as other_run,
    ):
        _record(first, document_id, IndexingOutcome.FAILED)
        waiting = other_run.submit(
            _record, second, document_id, IndexingOutcome.INDEXED
        )
        # Still blocked on the row lock while the first transaction is open.
        with pytest.raises(TimeoutError):
            waiting.result(timeout=1)

        first.commit()

        assert waiting.result(timeout=10) is RecordingResult.CONFLICTING_REPORT
        second.commit()

    assert _row(migrated, document_id)["status"] == "failed"


def test_a_failed_documents_content_can_be_submitted_again(
    migrated: Connection, postgres_url: str
) -> None:
    settings = Settings(database_url=postgres_url, log_level="INFO")
    body = {
        "content": base64.b64encode(_CONTENT).decode(),
        "metadata": {"source_library": "fastapi", "doc_type": "tutorial"},
    }
    with TestClient(build(settings)) as client:
        created = client.post("/collections", json={"name": "fastapi-docs"})
        url = f"/collections/{created.json()['collection_id']}/documents"
        first = client.post(url, json=body)
        document_id = DocumentId.parse(first.json()["document_id"])
        assert client.post(url, json=body).status_code == HTTPStatus.CONFLICT

        _record(migrated, document_id, IndexingOutcome.FAILED)

        assert client.post(url, json=body).status_code == HTTPStatus.ACCEPTED
