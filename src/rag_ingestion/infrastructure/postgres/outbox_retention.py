"""The outbox's old rows, counted and deleted once they have been sent."""

from dataclasses import dataclass
from datetime import datetime

import psycopg
from psycopg.rows import TupleRow

# `published_at IS NOT NULL` repeats what `<` already implies for a null. It is
# written out because it is the rule that no unsent event is lost. ADR 0031.
#
# The lock makes PostgreSQL check that rule again on a row changed meanwhile, such as
# one marked unsent to be sent again. `SKIP LOCKED` gives a second cleanup other rows,
# where waiting would give it none and end it early.
_DELETE = """
DELETE FROM outbox
WHERE outbox_id IN (
    SELECT outbox_id
    FROM outbox
    WHERE published_at IS NOT NULL AND published_at < %s
    ORDER BY outbox_id
    LIMIT %s
    FOR UPDATE SKIP LOCKED
)
"""

_COUNT = """
SELECT count(*)
FROM outbox
WHERE published_at IS NOT NULL AND published_at < %s
"""


@dataclass(frozen=True, slots=True)
class PostgresOutboxRetention:
    """Deletes on the connection it was given, and never commits. ADR 0013."""

    connection: psycopg.Connection[TupleRow]

    def delete_published_before(self, cutoff: datetime, limit: int) -> int:
        """Delete up to `limit` rows sent before `cutoff`, lowest `outbox_id` first."""
        return self.connection.execute(_DELETE, (cutoff, limit)).rowcount

    def count_published_before(self, cutoff: datetime) -> int:
        """Count the rows sent before `cutoff`."""
        row = self.connection.execute(_COUNT, (cutoff,)).fetchone()
        assert row is not None  # noqa: S101 - an aggregate always returns a row
        count: int = row[0]
        return count
