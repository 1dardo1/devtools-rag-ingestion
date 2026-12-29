"""What can be read from the stream of indexing reports. ADR 0032.

The wire's own names stay in the adapter; these are what the command acts on.
`entry_id` is the stream's handle for acknowledging an entry.
"""

from dataclasses import dataclass
from enum import StrEnum

from rag_ingestion.domain.document_id import DocumentId


class IndexingOutcome(StrEnum):
    """What a report says happened. Ours, not the wire's."""

    INDEXED = "indexed"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class IndexingReport:
    """A report that could be read. `reason` is logged and never stored."""

    entry_id: str
    document_id: DocumentId
    outcome: IndexingOutcome
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class UnknownEventEntry:
    """An event type this service does not know: acknowledged and logged."""

    entry_id: str
    event_type: str


@dataclass(frozen=True, slots=True)
class UndecodableEntry:
    """A poison entry: a known type that cannot be read, or no type at all.

    Left unacknowledged, so that it is not lost.
    """

    entry_id: str


@dataclass(frozen=True, slots=True)
class MissingEntry:
    """A pending entry the stream no longer holds: nothing is left to apply."""

    entry_id: str


type StreamEntry = IndexingReport | UnknownEventEntry | UndecodableEntry | MissingEntry
