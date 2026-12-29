"""The indexing consumer command, against in-memory fakes.

What it does with a real Redis and PostgreSQL is in
`tests/integration/test_indexing_consumer_with_real_services.py`.
"""

import logging
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest

from rag_ingestion import indexing_consumer
from rag_ingestion.application.record_indexing_result import RecordIndexingResult
from rag_ingestion.domain.collection_id import CollectionId
from rag_ingestion.domain.content_hash import ContentHash
from rag_ingestion.domain.doc_type import DocType
from rag_ingestion.domain.document import Document
from rag_ingestion.domain.document_id import DocumentId
from rag_ingestion.domain.document_status import DocumentStatus
from rag_ingestion.domain.indexing_report import (
    IndexingOutcome,
    IndexingReport,
    MissingEntry,
    StreamEntry,
    UndecodableEntry,
    UnknownEventEntry,
)
from rag_ingestion.domain.metadata import Metadata
from rag_ingestion.indexing_consumer import RunResources, run_cycle
from rag_ingestion.relay import (
    EXIT_BAD_CONFIGURATION,
    EXIT_OK,
    EXIT_RELAY_FAILED,
)

_SECRET_URL = "redis://consumer" + ":" + "hunter2" + "@redis.internal.example:6380/0"


class World:
    """A stream, a recorder, and a record of what the command did to them."""

    def __init__(
        self,
        *documents: Document,
        pending: Sequence[StreamEntry] = (),
        new: Sequence[StreamEntry] = (),
    ) -> None:
        self.documents = {d.document_id: d for d in documents}
        self.pending_entries = list(pending)
        self.new_entries = list(new)
        self.calls: list[str] = []
        self.acknowledged: list[str] = []
        self.locked: list[DocumentId] = []
        self.statuses: list[DocumentStatus] = []
        self.databases_opened = 0
        self.commit_fails = False
        self.acknowledge_fails = False

    # -- the IndexingResultStream port
    def read_pending(self, after: str, limit: int) -> Sequence[StreamEntry]:
        return [e for e in self.pending_entries if e.entry_id > after][:limit]

    def read_new(self, limit: int) -> Sequence[StreamEntry]:
        taken, self.new_entries = self.new_entries[:limit], self.new_entries[limit:]
        self.pending_entries += taken
        return taken

    def acknowledge(self, entry_ids: Sequence[str]) -> None:
        if self.acknowledge_fails:
            raise OSError
        self.calls.append("ack")
        self.acknowledged += entry_ids
        self.pending_entries = [
            e for e in self.pending_entries if e.entry_id not in entry_ids
        ]

    # -- the DocumentStatusRecorder port
    def get_for_update(self, document_id: DocumentId) -> Document | None:
        self.locked.append(document_id)
        return self.documents.get(document_id)

    def save_status(self, document: Document) -> None:
        self.statuses.append(document.status)

    @contextmanager
    def open_stream(self) -> Iterator[World]:
        yield self

    @contextmanager
    def open_database(self) -> Iterator[RunResources]:
        self.databases_opened += 1

        def commit() -> None:
            if self.commit_fails:
                raise OSError
            self.calls.append("commit")

        yield RunResources(
            record=RecordIndexingResult(documents=self),
            commit=commit,
            rollback=lambda: self.calls.append("rollback"),
        )


def _id(number: int) -> DocumentId:
    return DocumentId(UUID(int=number, version=4))


def _document(number: int) -> Document:
    return Document(
        document_id=_id(number),
        collection_id=CollectionId.generate(),
        content_hash=ContentHash.of(b"content"),
        size_in_bytes=7,
        metadata=Metadata(source_library="fastapi", doc_type=DocType.TUTORIAL),
        ingested_at=datetime(2026, 12, 29, tzinfo=UTC),
    )


def _report(
    entry: int,
    document: int,
    outcome: IndexingOutcome = IndexingOutcome.INDEXED,
) -> IndexingReport:
    reason = "not_text" if outcome is IndexingOutcome.FAILED else None
    return IndexingReport(f"{entry}-0", _id(document), outcome, reason)


def _cycle(world: World, batch_size: int = 100) -> int:
    return run_cycle(world.open_stream, world.open_database, batch_size=batch_size)


def _lines(
    caplog: pytest.LogCaptureFixture, message: str = "indexing consumer run"
) -> list[dict[str, Any]]:
    return [vars(r) for r in caplog.records if r.message == message]


@pytest.fixture(autouse=True)
def _capture(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="rag_ingestion.indexing_consumer")


class TestOneRun:
    def test_an_idle_run_never_opens_the_database(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        world = World()

        assert _cycle(world) == EXIT_OK

        assert world.databases_opened == 0
        assert world.calls == []
        (line,) = _lines(caplog)
        assert line["outcome"] == "ok"
        assert line["read"] == 0

    def test_a_batch_is_committed_and_only_then_acknowledged(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        world = World(
            _document(1),
            _document(2),
            new=[_report(1, 1), _report(2, 2, IndexingOutcome.FAILED)],
        )

        assert _cycle(world) == EXIT_OK

        assert world.calls == ["commit", "ack"]
        assert world.acknowledged == ["1-0", "2-0"]
        assert world.statuses == [DocumentStatus.INDEXED, DocumentStatus.FAILED]
        (line,) = _lines(caplog)
        assert line["applied"] == 2
        assert line["batches"] == 1
        (failure,) = _lines(caplog, "indexing failed")
        assert failure["reason"] == "not_text"

    def test_a_batch_is_applied_in_document_order_and_the_first_still_wins(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        world = World(
            _document(1),
            _document(2),
            new=[
                _report(1, 2),
                _report(2, 1, IndexingOutcome.FAILED),
                _report(3, 1),
            ],
        )

        _cycle(world)

        assert world.locked == [_id(1), _id(1), _id(2)]
        assert world.documents[_id(1)].status is DocumentStatus.FAILED
        (conflict,) = _lines(caplog, "conflicting indexing report")
        assert conflict["document_id"] == str(_id(1).value)

    def test_repeats_and_unknown_documents_are_acknowledged_and_counted(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        world = World(_document(1), new=[_report(1, 1), _report(2, 1), _report(3, 9)])

        assert _cycle(world) == EXIT_OK

        assert world.acknowledged == ["1-0", "2-0", "3-0"]
        (line,) = _lines(caplog)
        assert line["already_recorded"] == 1
        assert line["unknown_document"] == 1

    def test_an_unknown_event_type_is_acknowledged_and_logged(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        world = World(new=[UnknownEventEntry("1-0", "DocumentArchived")])

        assert _cycle(world) == EXIT_OK

        assert world.acknowledged == ["1-0"]
        assert world.databases_opened == 0
        (entry,) = _lines(caplog, "unknown event type")
        assert entry["event_type"] == "DocumentArchived"

    def test_a_poison_entry_is_left_skipped_and_fails_the_run(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        world = World(_document(1), new=[UndecodableEntry("1-0"), _report(2, 1)])

        assert _cycle(world) == EXIT_RELAY_FAILED

        assert world.acknowledged == ["2-0"]
        (line,) = _lines(caplog)
        assert line["outcome"] == "undecodable_entries"
        assert line["undecodable"] == 1
        assert line["applied"] == 1

    def test_poison_entries_do_not_hide_what_is_pending_behind_them(self) -> None:
        world = World(
            _document(1),
            pending=[UndecodableEntry("1-0"), UndecodableEntry("2-0"), _report(3, 1)],
        )

        assert _cycle(world, batch_size=1) == EXIT_RELAY_FAILED

        assert world.acknowledged == ["3-0"]

    def test_pending_entries_are_applied_before_new_ones(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        world = World(
            _document(1),
            pending=[_report(1, 1, IndexingOutcome.FAILED)],
            new=[_report(2, 1)],
        )

        _cycle(world)

        assert world.documents[_id(1)].status is DocumentStatus.FAILED
        assert world.databases_opened == 1
        (line,) = _lines(caplog)
        assert line["pending_entries_redelivered"] == 1
        assert line["read"] == 2

    def test_an_entry_the_stream_no_longer_holds_is_acknowledged(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        world = World(pending=[MissingEntry("1-0")])

        assert _cycle(world) == EXIT_OK

        assert world.acknowledged == ["1-0"]
        (line,) = _lines(caplog)
        assert line["missing"] == 1

    def test_a_commit_that_fails_leaves_the_batch_unacknowledged(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        world = World(_document(1), new=[_report(1, 1)])
        world.commit_fails = True

        assert _cycle(world) == EXIT_RELAY_FAILED

        assert world.calls == ["rollback"]
        (line,) = _lines(caplog)
        assert line["outcome"] == "failed"
        assert line["applied"] == 0
        assert line["error_class"] == "OSError"

    def test_a_failed_acknowledgement_is_redelivered_and_changes_nothing(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        world = World(_document(1), new=[_report(1, 1)])
        world.acknowledge_fails = True
        assert _cycle(world) == EXIT_RELAY_FAILED

        world.acknowledge_fails = False
        assert _cycle(world) == EXIT_OK

        assert world.statuses == [DocumentStatus.INDEXED]
        assert world.acknowledged == ["1-0"]
        assert _lines(caplog)[-1]["already_recorded"] == 1


class TestTheCommandLine:
    @pytest.fixture(autouse=True)
    def _no_dotenv(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: pytest.TempPathFactory
    ) -> None:
        monkeypatch.chdir(str(tmp_path))
        monkeypatch.delenv("REDIS_URL", raising=False)
        monkeypatch.setenv("DATABASE_URL", "postgresql://localhost:1/none")

    def _main(self, *argv: str) -> int:
        return indexing_consumer.main(list(argv), configure_logging=lambda _: None)

    @pytest.mark.parametrize("argv", [(), ("--once", "--batch-size", "0"), ("--x",)])
    def test_a_command_line_it_cannot_read_exits_2(self, argv: tuple[str, ...]) -> None:
        assert self._main(*argv) == EXIT_BAD_CONFIGURATION

    def test_without_a_redis_url_it_exits_2(self) -> None:
        assert self._main("--once") == EXIT_BAD_CONFIGURATION

    def test_no_line_holds_the_redis_url(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setenv("REDIS_URL", _SECRET_URL)

        assert self._main("--once") == EXIT_RELAY_FAILED

        everything = str([vars(r) for r in caplog.records])
        assert "hunter2" not in everything
        assert "redis.internal.example" not in everything
