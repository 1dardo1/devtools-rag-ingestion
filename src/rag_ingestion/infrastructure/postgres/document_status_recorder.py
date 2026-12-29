"""A document's status in PostgreSQL, written when indexing is reported."""

from dataclasses import dataclass

import psycopg
from psycopg.rows import TupleRow

from rag_ingestion.domain.document import Document
from rag_ingestion.domain.document_id import DocumentId
from rag_ingestion.infrastructure.postgres.document_repository import (
    PostgresDocumentRepository,
)

# The row is locked first and read by a second statement, so that the mapping
# from a row to a `Document` stays in one place. Under READ COMMITTED, the
# default, that second statement sees what the previous holder committed.
_LOCK = "SELECT 1 FROM documents WHERE document_id = %s FOR UPDATE"

_UPDATE = "UPDATE documents SET status = %s WHERE document_id = %s"


@dataclass(frozen=True, slots=True)
class PostgresDocumentStatusRecorder:
    """Lock, read and re-status a document on the connection it was given.

    Takes a connection and never commits, like every adapter here (ADR 0013):
    the row lock is released by the caller's commit or rollback. ADR 0032.
    """

    connection: psycopg.Connection[TupleRow]

    def get_for_update(self, document_id: DocumentId) -> Document | None:
        """Lock the row and return its document, or `None` when there is none."""
        if self.connection.execute(_LOCK, (document_id.value,)).fetchone() is None:
            return None
        return PostgresDocumentRepository(self.connection).get(document_id)

    def save_status(self, document: Document) -> None:
        """Write the status column, on the caller's transaction."""
        self.connection.execute(_UPDATE, (document.status, document.document_id.value))
