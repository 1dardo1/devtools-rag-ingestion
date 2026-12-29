"""Apply one report about a document to its status."""

from dataclasses import dataclass
from enum import StrEnum

from rag_ingestion.domain.document_id import DocumentId
from rag_ingestion.domain.document_status import DocumentStatus
from rag_ingestion.domain.errors import IllegalStatusTransitionError
from rag_ingestion.domain.ports import DocumentStatusRecorder


class IndexingOutcome(StrEnum):
    """What a report says happened. Ours, not the wire's."""

    INDEXED = "indexed"
    FAILED = "failed"


class RecordingResult(StrEnum):
    """What applying a report did. All four are ordinary under at-least-once."""

    APPLIED = "applied"
    ALREADY_RECORDED = "already_recorded"
    CONFLICTING_REPORT = "conflicting_report"
    UNKNOWN_DOCUMENT = "unknown_document"


@dataclass(frozen=True, slots=True)
class RecordIndexingResult:
    """Move a document to `indexed` or `failed`, once.

    **Idempotent by status** (contracts ADR 0011): a repeated report finds the
    status it asks for and writes nothing, and the first of two different reports
    wins. The entity decides which moves are legal, not a query.

    The caller commits or rolls back, and only acknowledges the report after the
    commit. ADR 0032.
    """

    documents: DocumentStatusRecorder

    def execute(
        self, document_id: DocumentId, outcome: IndexingOutcome
    ) -> RecordingResult:
        """Apply one report and say what it did."""
        document = self.documents.get_for_update(document_id)
        if document is None:
            return RecordingResult.UNKNOWN_DOCUMENT
        if document.status == DocumentStatus(outcome.value):
            return RecordingResult.ALREADY_RECORDED
        try:
            # `processing` is passed through and never stored.
            if document.status is DocumentStatus.PENDING:
                document.start_processing()
            if outcome is IndexingOutcome.INDEXED:
                document.mark_indexed()
            else:
                document.mark_failed()
        except IllegalStatusTransitionError:
            return RecordingResult.CONFLICTING_REPORT
        self.documents.save_status(document)
        return RecordingResult.APPLIED
