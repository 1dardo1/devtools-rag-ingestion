"""Handing back the bytes of a document the service was asked to take."""

from dataclasses import dataclass

from rag_ingestion.domain.document_id import DocumentId
from rag_ingestion.domain.ports import DocumentContentReader


@dataclass(frozen=True, slots=True)
class GetDocumentContent:
    """Return a document's bytes exactly as they were stored.

    It has no rule of its own and reads no clock. It exists so that the web
    layer talks to a use case and never to a port. Contracts ADR 0010.
    """

    contents: DocumentContentReader

    def execute(self, document_id: DocumentId) -> bytes | None:
        """Return the bytes, or `None` when there is no such document.

        The bytes are not hashed again here: the reader of the route checks
        them against the `content_hash` it got from the event.
        """
        return self.contents.read(document_id)
