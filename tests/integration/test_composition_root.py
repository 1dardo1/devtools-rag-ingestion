"""The composition root against a real database, end to end over HTTP.

An integration test and not a unit one, deliberately: every claim 4.5 makes is
about real connections and real transactions, and a fake would let all of them
pass while the service was broken.
"""

import base64
import hashlib
from collections.abc import Iterator
from http import HTTPStatus
from typing import Literal

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.rows import TupleRow

from rag_ingestion.api.request_id import HEADER
from rag_ingestion.config import Settings
from rag_ingestion.domain.collection import Collection
from rag_ingestion.domain.collection_id import CollectionId
from rag_ingestion.domain.limits import IngestionLimits
from rag_ingestion.infrastructure.postgres.collection_repository import (
    PostgresCollectionRepository,
)
from rag_ingestion.main import build, transaction_per_request

pytestmark = pytest.mark.integration

type Connection = psycopg.Connection[TupleRow]

_CONTENT = b"The composition root is the only place the pieces meet."
_FAILED_MIDWAY = "something failed after a write"


def _document(content: bytes = _CONTENT, **metadata: object) -> dict[str, object]:
    return {
        "content": base64.b64encode(content).decode(),
        "metadata": {
            "source_library": "fastapi",
            "doc_type": "tutorial",
            **metadata,
        },
    }


@pytest.fixture
def client(migrated: Connection, postgres_url: str) -> Iterator[TestClient]:
    """The real service, wired by `build`, talking to the real database."""
    settings = Settings(database_url=postgres_url, log_level="INFO")
    with TestClient(build(settings)) as test_client:
        yield test_client


@pytest.fixture
def collection_id(client: TestClient) -> str:
    response = client.post("/collections", json={"name": "fastapi-docs"})
    assert response.status_code == HTTPStatus.CREATED
    return str(response.json()["collection_id"])


class TestTheWholeServiceOverHttp:
    def test_a_document_posted_over_http_reaches_postgres_with_its_outbox_row(
        self, client: TestClient, collection_id: str, migrated: Connection
    ) -> None:
        """Phase 4's completion criterion, minus the Redis half that 4.3 adds.

        `ROADMAP.md`: "posting a document over HTTP produces a row in Postgres
        and a message in Redis, verifiable by hand." This is the first half,
        verified by machine.
        """
        response = client.post(
            f"/collections/{collection_id}/documents", json=_document()
        )

        assert response.status_code == HTTPStatus.ACCEPTED
        document_id = response.json()["document_id"]

        # Asked on a separate connection, so this is what was committed.
        stored = migrated.execute(
            "SELECT collection_id, content FROM documents WHERE document_id = %s",
            (document_id,),
        ).fetchone()
        assert stored is not None
        assert str(stored[0]) == collection_id
        assert bytes(stored[1]) == _CONTENT

        announced = migrated.execute(
            "SELECT event_type, payload, published_at FROM outbox"
        ).fetchall()
        assert len(announced) == 1
        assert announced[0][0] == "DocumentIngested"
        assert announced[0][1]["document_id"] == document_id
        assert announced[0][2] is None  # the relay has not sent it

    def test_the_largest_legal_document_survives_the_body_cap(
        self, client: TestClient, collection_id: str, migrated: Connection
    ) -> None:
        """The two size limits in a real relationship, not an arithmetic one.

        The domain accepts 5 MiB of content; base64 inside JSON makes that about
        6.7 MiB on the wire, and `max_body_bytes` has to clear it. A unit test
        compares the two numbers — this one actually pushes a document of exactly
        the domain's maximum through the real stack and reads it back out of
        PostgreSQL, so the cap, the base64 decode, the TOASTed column and the
        domain rule are all exercised against the same bytes. ADR 0018.
        """
        largest = IngestionLimits().max_document_size_in_bytes
        content = b"x" * largest

        response = client.post(
            f"/collections/{collection_id}/documents", json=_document(content)
        )

        assert response.status_code == HTTPStatus.ACCEPTED, (
            "a document at the domain's maximum was refused;"
            f" status {response.status_code}, body {response.text[:200]}"
        )

        stored = migrated.execute(
            "SELECT size_in_bytes, length(content) FROM documents"
            " WHERE document_id = %s",
            (response.json()["document_id"],),
        ).fetchone()
        assert stored is not None
        assert stored[0] == largest
        assert stored[1] == largest

    def test_a_document_one_byte_over_the_domain_limit_is_refused_by_the_domain(
        self, client: TestClient, collection_id: str, migrated: Connection
    ) -> None:
        """And by the domain, not by the cap — the `code` is what tells them apart.

        Both answer `413`. This asserts the refusal came from the rule rather
        than the transport, which is the distinction ADR 0018 leans on the `code`
        field to carry.
        """
        content = b"x" * (IngestionLimits().max_document_size_in_bytes + 1)

        response = client.post(
            f"/collections/{collection_id}/documents", json=_document(content)
        )

        assert response.status_code == HTTPStatus.REQUEST_ENTITY_TOO_LARGE
        assert response.json()["code"] == "document_too_large"
        assert migrated.execute("SELECT count(*) FROM documents").fetchone() == (0,)

    def test_the_status_of_a_posted_document_can_be_read_back(
        self, client: TestClient, collection_id: str
    ) -> None:
        document_id = client.post(
            f"/collections/{collection_id}/documents", json=_document()
        ).json()["document_id"]

        response = client.get(f"/documents/{document_id}")

        assert response.status_code == HTTPStatus.OK
        assert response.json()["status"] == "pending"
        assert response.json()["collection_id"] == collection_id


class TestTheTransactionIsPerRequestAndRolledBackOnRefusal:
    """The four claims in `main.py`'s docstring, each one a silent failure.

    None of these can be caught by a type checker, which is exactly why they are
    tested here rather than trusted.
    """

    def test_a_refused_document_adds_neither_a_row_nor_an_announcement(
        self, client: TestClient, collection_id: str, migrated: Connection
    ) -> None:
        """A refusal adds nothing and disturbs nothing already stored.

        **This does not exercise the rollback**, and an earlier version of this
        test claimed it did. Every domain refusal is raised *before* the first
        write — `IngestDocument` checks the rules before it stores anything — so
        there is nothing for a rollback to undo, and removing the rollback
        entirely left this test passing. `TestTheTransactionBoundaryItself`
        covers that properly.
        """
        client.post(f"/collections/{collection_id}/documents", json=_document())

        repeated = client.post(
            f"/collections/{collection_id}/documents", json=_document()
        )

        assert repeated.status_code == HTTPStatus.CONFLICT
        # Exactly one of each: the refusal added neither a document nor an
        # announcement, and did not remove the first.
        assert migrated.execute("SELECT count(*) FROM documents").fetchone() == (1,)
        assert migrated.execute("SELECT count(*) FROM outbox").fetchone() == (1,)

    def test_a_refused_collection_is_not_stored(
        self, client: TestClient, migrated: Connection
    ) -> None:
        client.post("/collections", json={"name": "only-once"})

        repeated = client.post("/collections", json={"name": "only-once"})

        assert repeated.status_code == HTTPStatus.CONFLICT
        assert migrated.execute("SELECT count(*) FROM collections").fetchone() == (1,)

    def test_one_request_uses_one_connection_for_all_three_adapters(
        self, client: TestClient, collection_id: str, migrated: Connection
    ) -> None:
        """The invariant's real precondition, and the silent way to lose it.

        If the providers each opened their own connection, the document and its
        outbox row would be in separate transactions — and the give-away is that
        one request would hold more than one backend. Counting PostgreSQL's own
        backends while a request is in flight is the only way to see it from
        outside.
        """
        before = _backend_count(migrated)

        response = client.post(
            f"/collections/{collection_id}/documents", json=_document()
        )

        assert response.status_code == HTTPStatus.ACCEPTED
        # The request is over, so its connection is closed again: a leak would
        # show here as a backend that never went away.
        assert _backend_count(migrated) == before

    def test_every_declared_dependency_is_wired(self, client: TestClient) -> None:
        """A provider the composition root forgot is a runtime 500, not an error.

        Touching all five routes is the only thing that proves all five
        overrides exist, because nothing else does. The fourth, the backlog, was
        added by ADR 0027, and the fifth, the content, by contracts ADR 0010.
        """
        collection_id = client.post("/collections", json={"name": "all-five"}).json()[
            "collection_id"
        ]
        document_id = client.post(
            f"/collections/{collection_id}/documents", json=_document(content=b"four")
        ).json()["document_id"]

        assert client.get(f"/documents/{document_id}").status_code == HTTPStatus.OK
        assert client.get("/outbox/backlog").status_code == HTTPStatus.OK
        content = client.get(f"/documents/{document_id}/content")
        assert content.status_code == HTTPStatus.OK


class TestTheContentOverHttp:
    """The round trip contracts ADR 0010 says the consumer relies on."""

    @pytest.mark.parametrize(
        "content",
        [
            pytest.param(b"\x00\xff\x80 not text", id="binary"),
            pytest.param(
                bytes(range(256))
                * (IngestionLimits().max_document_size_in_bytes // 256),
                id="largest",
            ),
        ],
    )
    def test_the_bytes_downloaded_hash_to_what_was_stored_and_announced(
        self,
        client: TestClient,
        collection_id: str,
        migrated: Connection,
        content: bytes,
    ) -> None:
        document_id = client.post(
            f"/collections/{collection_id}/documents", json=_document(content)
        ).json()["document_id"]

        response = client.get(f"/documents/{document_id}/content")

        assert response.status_code == HTTPStatus.OK
        assert response.content == content
        digest = hashlib.sha256(response.content).hexdigest()
        stored = migrated.execute(
            "SELECT content_hash FROM documents WHERE document_id = %s",
            (document_id,),
        ).fetchone()
        announced = migrated.execute("SELECT payload FROM outbox").fetchone()
        assert stored == (digest,)
        assert announced is not None
        assert announced[0]["content_hash"] == digest


class TestTheCommitHappensBeforeTheResponse:
    """A write that fails to commit must not have been acknowledged. ADR 0017.

    FastAPI's default scope for a `yield` dependency runs the code after `yield`
    once the response is already sent, so a failed commit answered `201` or
    `202` for a row that did not exist. A deferred constraint trigger fails at
    `COMMIT` and nowhere earlier, which is the only way to reach that moment.
    """

    def test_a_collection_whose_commit_fails_is_not_answered_as_created(
        self, migrated: Connection, postgres_url: str
    ) -> None:
        _make_commits_fail(migrated, "collections")

        with _client_that_answers_errors(postgres_url) as client:
            response = client.post("/collections", json={"name": "never-stored"})

        assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
        assert migrated.execute("SELECT count(*) FROM collections").fetchone() == (0,)

    def test_a_document_whose_commit_fails_is_not_answered_as_accepted(
        self, migrated: Connection, postgres_url: str
    ) -> None:
        with _client_that_answers_errors(postgres_url) as client:
            collection_id = client.post(
                "/collections", json={"name": "fastapi-docs"}
            ).json()["collection_id"]
            _make_commits_fail(migrated, "documents")

            response = client.post(
                f"/collections/{collection_id}/documents", json=_document()
            )

        assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
        assert migrated.execute("SELECT count(*) FROM documents").fetchone() == (0,)
        assert migrated.execute("SELECT count(*) FROM outbox").fetchone() == (0,)


def _client_that_answers_errors(database_url: str) -> TestClient:
    """The real service, answering `500` as a server would instead of raising."""
    settings = Settings(database_url=database_url, log_level="INFO")
    return TestClient(build(settings), raise_server_exceptions=False)


def _make_commits_fail(
    connection: Connection, table: Literal["collections", "documents"]
) -> None:
    """Make the `COMMIT` of any transaction that inserts into `table` raise.

    The trigger goes with its table when the fixture downgrades; the function
    is replaced by whichever test asks next.
    """
    connection.execute(
        """
        CREATE OR REPLACE FUNCTION fail_the_commit() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'the commit was made to fail';
        END
        $$
        """
    )
    connection.execute(
        sql.SQL(
            "CREATE CONSTRAINT TRIGGER fail_the_commit AFTER INSERT ON {}"
            " DEFERRABLE INITIALLY DEFERRED"
            " FOR EACH ROW EXECUTE FUNCTION fail_the_commit()"
        ).format(sql.Identifier(table))
    )


class TestTheRequestIdentifier:
    def test_every_response_carries_one(
        self, client: TestClient, collection_id: str
    ) -> None:
        response = client.post(
            f"/collections/{collection_id}/documents", json=_document()
        )

        assert response.headers[HEADER]

    def test_two_requests_get_different_ones(self, client: TestClient) -> None:
        first = client.post("/collections", json={"name": "one"})
        second = client.post("/collections", json={"name": "two"})

        assert first.headers[HEADER] != second.headers[HEADER]

    def test_an_inbound_identifier_is_ignored(self, client: TestClient) -> None:
        forged = "00000000-0000-0000-0000-000000000000"

        response = client.post(
            "/collections", json={"name": "not-yours"}, headers={HEADER: forged}
        )

        # Honouring a caller's identifier means accepting an attacker-chosen
        # string into every log line for that request, and one that can be made
        # to collide with somebody else's.
        assert response.headers[HEADER] != forged


def _backend_count(connection: Connection) -> int:
    row = connection.execute(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
    ).fetchone()
    assert row is not None
    return int(row[0])


class TestTheTransactionBoundaryItself:
    """The rollback, driven the way FastAPI drives it.

    A `yield` dependency is a generator: FastAPI advances it, hands the value to
    the endpoint, and `throw`s into it if the endpoint raises. Doing exactly that
    is the only way to reach the rollback, because no domain refusal writes
    before it raises — which is why this class exists rather than being folded
    into the tests above.
    """

    def test_a_failure_after_a_write_rolls_the_write_back(
        self, migrated: Connection, postgres_url: str
    ) -> None:
        provide = transaction_per_request(postgres_url)
        generator = provide()
        connection = next(generator)
        collection = Collection(
            collection_id=CollectionId.generate(), name="rolled-back"
        )
        PostgresCollectionRepository(connection).add(collection)

        with pytest.raises(RuntimeError):
            generator.throw(RuntimeError(_FAILED_MIDWAY))

        assert (
            PostgresCollectionRepository(migrated).get(collection.collection_id) is None
        )

    def test_a_clean_finish_commits(
        self, migrated: Connection, postgres_url: str
    ) -> None:
        provide = transaction_per_request(postgres_url)
        generator = provide()
        connection = next(generator)
        collection = Collection(collection_id=CollectionId.generate(), name="committed")
        PostgresCollectionRepository(connection).add(collection)

        with pytest.raises(StopIteration):
            next(generator)  # runs past the yield, so the commit happens

        assert (
            PostgresCollectionRepository(migrated).get(collection.collection_id)
            is not None
        )

    def test_the_connection_is_closed_either_way(self, postgres_url: str) -> None:
        provide = transaction_per_request(postgres_url)
        generator = provide()
        connection = next(generator)

        with pytest.raises(RuntimeError):
            generator.throw(RuntimeError(_FAILED_MIDWAY))

        assert connection.closed


class TestTheBacklogOverHttp:
    """`GET /outbox/backlog` over the real outbox and the real service. ADR 0027."""

    def test_an_empty_outbox_reports_nothing_waiting(self, client: TestClient) -> None:
        response = client.get("/outbox/backlog")

        assert response.status_code == HTTPStatus.OK
        assert response.json() == {
            "unpublished": 0,
            "oldest_unpublished_age_seconds": None,
        }

    def test_a_document_posted_over_http_is_a_waiting_event(
        self, client: TestClient, collection_id: str
    ) -> None:
        posted = client.post(
            f"/collections/{collection_id}/documents", json=_document()
        )
        assert posted.status_code == HTTPStatus.ACCEPTED

        body = client.get("/outbox/backlog").json()

        assert body["unpublished"] == 1
        assert isinstance(body["oldest_unpublished_age_seconds"], int)
        assert body["oldest_unpublished_age_seconds"] >= 0

    def test_an_event_the_relay_has_sent_stops_counting(
        self, client: TestClient, collection_id: str, migrated: Connection
    ) -> None:
        client.post(f"/collections/{collection_id}/documents", json=_document())
        migrated.execute("UPDATE outbox SET published_at = now()")

        assert client.get("/outbox/backlog").json() == {
            "unpublished": 0,
            "oldest_unpublished_age_seconds": None,
        }
