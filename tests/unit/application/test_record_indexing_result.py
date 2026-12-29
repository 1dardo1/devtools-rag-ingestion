"""Recording what retrieval reports about a document, against a fake recorder."""

from datetime import UTC, datetime

import pytest

from rag_ingestion.application.record_indexing_result import (
    RecordIndexingResult,
    RecordingResult,
)
from rag_ingestion.domain.collection_id import CollectionId
from rag_ingestion.domain.content_hash import ContentHash
from rag_ingestion.domain.doc_type import DocType
from rag_ingestion.domain.document import Document
from rag_ingestion.domain.document_id import DocumentId
from rag_ingestion.domain.document_status import DocumentStatus
from rag_ingestion.domain.indexing_report import IndexingOutcome
from rag_ingestion.domain.metadata import Metadata
from rag_ingestion.domain.ports import DocumentStatusRecorder


class InMemoryDocumentStatusRecorder:
    def __init__(self, *documents: Document) -> None:
        self.documents = {document.document_id: document for document in documents}
        self.saved: list[DocumentStatus] = []

    def get_for_update(self, document_id: DocumentId) -> Document | None:
        return self.documents.get(document_id)

    def save_status(self, document: Document) -> None:
        self.saved.append(document.status)


def a_document(status: DocumentStatus = DocumentStatus.PENDING) -> Document:
    return Document(
        document_id=DocumentId.generate(),
        collection_id=CollectionId.generate(),
        content_hash=ContentHash.of(b"content"),
        size_in_bytes=7,
        metadata=Metadata(source_library="fastapi", doc_type=DocType.TUTORIAL),
        ingested_at=datetime(2026, 12, 29, tzinfo=UTC),
        status=status,
    )


def record(
    recorder: DocumentStatusRecorder,
    document_id: DocumentId,
    outcome: IndexingOutcome,
) -> RecordingResult:
    return RecordIndexingResult(documents=recorder).execute(document_id, outcome)


TARGETS = [
    (IndexingOutcome.INDEXED, DocumentStatus.INDEXED),
    (IndexingOutcome.FAILED, DocumentStatus.FAILED),
]


@pytest.mark.parametrize(("outcome", "target"), TARGETS)
@pytest.mark.parametrize("start", [DocumentStatus.PENDING, DocumentStatus.PROCESSING])
def test_a_report_moves_an_unfinished_document_to_its_final_status(
    start: DocumentStatus, outcome: IndexingOutcome, target: DocumentStatus
) -> None:
    document = a_document(start)
    recorder = InMemoryDocumentStatusRecorder(document)

    result = record(recorder, document.document_id, outcome)

    assert result is RecordingResult.APPLIED
    assert recorder.saved == [target]


@pytest.mark.parametrize(("outcome", "target"), TARGETS)
def test_the_same_report_again_changes_nothing(
    outcome: IndexingOutcome, target: DocumentStatus
) -> None:
    document = a_document(target)
    recorder = InMemoryDocumentStatusRecorder(document)

    result = record(recorder, document.document_id, outcome)

    assert result is RecordingResult.ALREADY_RECORDED
    assert recorder.saved == []


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (IndexingOutcome.FAILED, IndexingOutcome.INDEXED),
        (IndexingOutcome.INDEXED, IndexingOutcome.FAILED),
    ],
)
def test_the_first_of_two_conflicting_reports_wins(
    first: IndexingOutcome, second: IndexingOutcome
) -> None:
    document = a_document()
    recorder = InMemoryDocumentStatusRecorder(document)
    record(recorder, document.document_id, first)
    kept = document.status

    result = record(recorder, document.document_id, second)

    assert result is RecordingResult.CONFLICTING_REPORT
    assert document.status is kept
    assert recorder.saved == [kept]


def test_a_report_about_a_document_the_service_never_took_is_named() -> None:
    recorder = InMemoryDocumentStatusRecorder()

    result = record(recorder, DocumentId.generate(), IndexingOutcome.INDEXED)

    assert result is RecordingResult.UNKNOWN_DOCUMENT
    assert recorder.saved == []
