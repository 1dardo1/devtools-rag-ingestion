"""A document's bytes in PostgreSQL.

**The only module that names `content` in a `SELECT`**, and a unit test holds
that. ADR 0012 kept the bytes on `documents` because a query that does not name
the column does not read them.
"""

from dataclasses import dataclass

import psycopg
from psycopg.rows import TupleRow

from rag_ingestion.domain.document_id import DocumentId

_SELECT = "SELECT content FROM documents WHERE document_id = %s"


@dataclass(frozen=True, slots=True)
class PostgresDocumentContentReader:
    """Read a document's bytes through the connection it was given.

    Takes a connection and never commits, like every adapter here (ADR 0013).
    """

    connection: psycopg.Connection[TupleRow]

    def read(self, document_id: DocumentId) -> bytes | None:
        """Return the stored bytes, or `None` when there is no such document.

        The driver's `bytes` object is returned as it is, with no copy.
        """
        row = self.connection.execute(_SELECT, (document_id.value,)).fetchone()
        if row is None:
            return None
        content: bytes = row[0]
        return content
