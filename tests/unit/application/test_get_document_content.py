"""Reading a document's bytes back, against a fake reader."""

from rag_ingestion.application.get_document_content import GetDocumentContent
from rag_ingestion.domain.document_id import DocumentId
from rag_ingestion.domain.ports import DocumentContentReader

# Not text on purpose: a NUL and a byte that is never valid UTF-8.
_CONTENT = b"\x00\xff# Dependencies\r\n"


class InMemoryDocumentContentReader:
    def __init__(self, contents: dict[DocumentId, bytes]) -> None:
        self.contents = contents

    def read(self, document_id: DocumentId) -> bytes | None:
        return self.contents.get(document_id)


def a_use_case(contents: dict[DocumentId, bytes]) -> GetDocumentContent:
    reader: DocumentContentReader = InMemoryDocumentContentReader(contents)
    return GetDocumentContent(contents=reader)


def test_the_bytes_of_a_stored_document_come_back_unchanged() -> None:
    mine, theirs = DocumentId.generate(), DocumentId.generate()
    use_case = a_use_case({mine: _CONTENT, theirs: b"something else"})

    assert use_case.execute(mine) == _CONTENT


def test_a_document_the_service_never_took_has_no_content() -> None:
    assert a_use_case({}).execute(DocumentId.generate()) is None
