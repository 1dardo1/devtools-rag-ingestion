"""The cleanup rule, against an in-memory outbox. ADR 0031."""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest

from rag_ingestion.application.prune_outbox import PruneOutbox
from rag_ingestion.domain.errors import InvalidBatchSizeError, InvalidRetentionError

_NOW = datetime(2026, 12, 30, 10, 0, tzinfo=UTC)
_KEEP = timedelta(days=30)


class FixedClock:
    def now(self) -> datetime:
        return _NOW


@dataclass
class InMemoryOutbox:
    """`outbox_id` to the instant it was sent, or `None` if it was not."""

    rows: dict[int, datetime | None] = field(default_factory=dict)

    def _old(self, cutoff: datetime) -> list[int]:
        return [n for n, sent in self.rows.items() if sent and sent < cutoff]

    def delete_published_before(self, cutoff: datetime, limit: int) -> int:
        batch = self._old(cutoff)[:limit]
        for outbox_id in batch:
            del self.rows[outbox_id]
        return len(batch)

    def count_published_before(self, cutoff: datetime) -> int:
        return len(self._old(cutoff))


def _prune(outbox: InMemoryOutbox, batch_size: int = 10) -> PruneOutbox:
    return PruneOutbox(outbox, FixedClock(), _KEEP, batch_size)


def test_only_rows_sent_before_the_cutoff_are_deleted() -> None:
    just_old = _NOW - _KEEP - timedelta(seconds=1)
    outbox = InMemoryOutbox({1: just_old, 2: _NOW - _KEEP, 3: _NOW, 4: None})
    prune = _prune(outbox)

    assert prune.cutoff() == _NOW - _KEEP
    assert prune.execute(prune.cutoff()) == 1
    assert list(outbox.rows) == [2, 3, 4]


def test_one_call_deletes_one_batch() -> None:
    outbox = InMemoryOutbox(dict.fromkeys(range(5), _NOW - 2 * _KEEP))
    prune = _prune(outbox, batch_size=2)

    assert [prune.execute(prune.cutoff()) for _ in range(4)] == [2, 2, 1, 0]


def test_a_preview_counts_every_batch_and_deletes_nothing() -> None:
    outbox = InMemoryOutbox(dict.fromkeys(range(5), _NOW - 2 * _KEEP))
    prune = _prune(outbox, batch_size=2)

    assert prune.preview(prune.cutoff()) == 5
    assert len(outbox.rows) == 5


@pytest.mark.parametrize("keep", [timedelta(0), timedelta(days=-1)])
def test_rows_must_be_kept_for_some_time(keep: timedelta) -> None:
    with pytest.raises(InvalidRetentionError):
        PruneOutbox(InMemoryOutbox(), FixedClock(), keep)


def test_a_batch_must_hold_a_row() -> None:
    with pytest.raises(InvalidBatchSizeError):
        _prune(InMemoryOutbox(), batch_size=0)
