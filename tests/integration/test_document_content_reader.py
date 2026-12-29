"""`PostgresDocumentContentReader` against a real database."""

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import psycopg
import pytest
from psycopg.rows import TupleRow

from rag_ingestion.domain.collection import Collection
from rag_ingestion.domain.collection_id import CollectionId
from rag_ingestion.domain.content_hash import ContentHash
from rag_ingestion.domain.doc_type import DocType
from rag_ingestion.domain.document import Document
from rag_ingestion.domain.document_id import DocumentId
from rag_ingestion.domain.limits import IngestionLimits
from rag_ingestion.domain.metadata import Metadata
from rag_ingestion.infrastructure.postgres.collection_repository import (
    PostgresCollectionRepository,
)
from rag_ingestion.infrastructure.postgres.document_content_reader import (
    PostgresDocumentContentReader,
)
from rag_ingestion.infrastructure.postgres.document_repository import (
    PostgresDocumentRepository,
)

pytestmark = pytest.mark.integration

type Connection = psycopg.Connection[TupleRow]

if TYPE_CHECKING:
    # `mypy` is the assertion: the adapter matches the port.
    from rag_ingestion.domain.ports import DocumentContentReader

    def _port_is_satisfied(
        reader: PostgresDocumentContentReader,
    ) -> DocumentContentReader:
        return reader


def _store(connection: Connection, content: bytes) -> Document:
    collection = Collection(collection_id=CollectionId.generate(), name="fastapi-docs")
    PostgresCollectionRepository(connection).add(collection)
    document = Document(
        document_id=DocumentId.generate(),
        collection_id=collection.collection_id,
        content_hash=ContentHash.of(content),
        size_in_bytes=len(content),
        metadata=Metadata(source_library="fastapi", doc_type=DocType.TUTORIAL),
        ingested_at=datetime(2026, 12, 29, 9, 0, tzinfo=UTC),
    )
    PostgresDocumentRepository(connection).add(document, content)
    return document


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(b"\x00\xff# Dependencies\r\n", id="not-text"),
        pytest.param(
            bytes(range(256)) * (IngestionLimits().max_document_size_in_bytes // 256),
            id="largest-document",
        ),
    ],
)
def test_the_stored_bytes_come_back_and_still_hash_to_the_stored_hash(
    migrated: Connection, content: bytes
) -> None:
    document = _store(migrated, content)

    read = PostgresDocumentContentReader(migrated).read(document.document_id)

    assert type(read) is bytes
    assert read == content
    assert ContentHash.of(read) == document.content_hash


def test_an_unknown_document_has_no_content(migrated: Connection) -> None:
    _store(migrated, b"somebody else's page")

    assert PostgresDocumentContentReader(migrated).read(DocumentId.generate()) is None
