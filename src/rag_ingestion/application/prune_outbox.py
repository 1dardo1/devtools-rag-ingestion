"""The outbox's cleanup: delete a batch of the rows sent long enough ago."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from rag_ingestion.domain.errors import InvalidBatchSizeError, InvalidRetentionError
from rag_ingestion.domain.ports import Clock, OutboxRetention

# A guess: ten times the relay's batch, since a delete is cheaper than a send.
BATCH_SIZE = 1000


@dataclass(frozen=True, slots=True)
class PruneOutbox:
    """Delete rows whose `published_at` is older than `keep`, a batch at a time.

    One batch per call and no commit, like `RelayOutbox`: the caller commits each
    batch, so a large first cleanup is not one long transaction. ADR 0031.
    """

    retention: OutboxRetention
    clock: Clock
    keep: timedelta
    batch_size: int = BATCH_SIZE

    def __post_init__(self) -> None:
        if self.keep <= timedelta(0):
            raise InvalidRetentionError
        if self.batch_size < 1:
            raise InvalidBatchSizeError(self.batch_size)

    def cutoff(self) -> datetime:
        """Return the instant before which a sent row is old, to read once a run."""
        return self.clock.now() - self.keep

    def execute(self, cutoff: datetime) -> int:
        """Delete one batch and return its size; zero means nothing is left."""
        return self.retention.delete_published_before(cutoff, self.batch_size)

    def preview(self, cutoff: datetime) -> int:
        """Return how many rows a whole run would delete, deleting none."""
        return self.retention.count_published_before(cutoff)
