"""The write key: a caller must hold it to change anything. ADR 0033.

Driven through the real `build`, with a database that is not there. A refused
request is therefore one that never opened a connection, and an admitted one is
recognised by the connection error it runs into.
"""

import logging
from collections.abc import Iterator
from http import HTTPStatus
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from rag_ingestion.config import Settings
from rag_ingestion.main import build

NOWHERE = "postgresql://nobody@127.0.0.1:1/nothing"
VARIABLE = "WRITE_API_KEY"
HEADER = "X-API-Key"
CODE = "invalid_api_key"
EXPECTED = "-".join(["only", "for", "these", "tests"])

WRITES = [
    ("/collections", {"name": "guarded"}),
    (
        f"/collections/{uuid4()}/documents",
        {
            "content": "Z3VhcmRlZA==",
            "metadata": {"source_library": "fastapi", "doc_type": "tutorial"},
        },
    ),
]


@pytest.fixture(autouse=True)
def _leave_the_root_logger_as_it_was() -> Iterator[None]:
    """`build` configures logging; put it back, as `test_body_cap_wiring` does."""
    root = logging.getLogger()
    handlers = root.handlers[:]
    level = root.level
    yield
    for handler in root.handlers[:]:
        root.removeHandler(handler)
    for handler in handlers:
        root.addHandler(handler)
    root.setLevel(level)


def _service(monkeypatch: pytest.MonkeyPatch, value: str | None) -> TestClient:
    if value is None:
        monkeypatch.delenv(VARIABLE, raising=False)
    else:
        monkeypatch.setenv(VARIABLE, value)
    return TestClient(build(Settings(database_url=NOWHERE)))


@pytest.fixture
def guarded(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    return _service(monkeypatch, EXPECTED)


@pytest.mark.parametrize(("path", "body"), WRITES)
class TestAWriteNeedsTheKey:
    @pytest.mark.parametrize(
        "headers",
        [
            {},
            {HEADER: ""},
            {HEADER: "wrong"},
            {HEADER: EXPECTED[:-1]},
            {HEADER: EXPECTED + "x"},
            {HEADER.encode(): b"\xf1"},
        ],
    )
    def test_without_it_the_write_is_refused_before_the_database(
        self,
        guarded: TestClient,
        path: str,
        body: dict[str, object],
        headers: dict[str, str],
    ) -> None:
        response = guarded.post(path, json=body, headers=headers)

        assert response.status_code == HTTPStatus.UNAUTHORIZED
        assert response.json()["code"] == CODE
        assert EXPECTED not in response.text

    def test_an_invalid_body_without_it_is_refused_for_the_key(
        self,
        guarded: TestClient,
        path: str,
        body: dict[str, object],
    ) -> None:
        """A stranger learns nothing about the schema by posting nonsense."""
        response = guarded.post(path, json={})

        assert response.status_code == HTTPStatus.UNAUTHORIZED

    def test_with_it_the_write_goes_through(
        self, guarded: TestClient, path: str, body: dict[str, object]
    ) -> None:
        with pytest.raises(Exception, match="connect"):
            guarded.post(path, json=body, headers={HEADER: EXPECTED})

    @pytest.mark.parametrize("value", [None, "", "   "])
    def test_with_no_key_configured_writes_stay_open(
        self,
        monkeypatch: pytest.MonkeyPatch,
        path: str,
        body: dict[str, object],
        value: str | None,
    ) -> None:
        service = _service(monkeypatch, value)

        with pytest.raises(Exception, match="connect"):
            service.post(path, json=body)


@pytest.mark.parametrize(
    "path",
    [f"/documents/{uuid4()}", f"/documents/{uuid4()}/content", "/outbox/backlog"],
)
def test_reading_needs_no_key(guarded: TestClient, path: str) -> None:
    with pytest.raises(Exception, match="connect"):
        guarded.get(path)


def test_every_operation_that_is_not_a_read_is_guarded(guarded: TestClient) -> None:
    """So a write endpoint added later cannot be public by omission.

    Read from the built application's OpenAPI document, not from one router, so a
    route added by another router or on the application itself is seen too.
    """
    writes = [
        (method, path)
        for path, operations in guarded.app.openapi()["paths"].items()  # type: ignore[attr-defined]
        for method in operations.keys() - {"get", "head", "options"}
    ]

    assert writes
    for method, path in writes:
        url = path.replace("{collection_id}", str(uuid4()))
        response = guarded.request(method, url, json={})
        assert response.status_code == HTTPStatus.UNAUTHORIZED, (method, path)


@pytest.mark.parametrize(("value", "warned"), [(None, True), (EXPECTED, False)])
def test_an_open_service_says_so_when_it_starts(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    value: str | None,
    warned: bool,
) -> None:
    _service(monkeypatch, value)

    out = capsys.readouterr().out
    assert (VARIABLE in out and '"WARNING"' in out) is warned
    assert EXPECTED not in out


def test_the_key_is_never_printed_with_the_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(VARIABLE, EXPECTED)

    assert EXPECTED not in repr(Settings(database_url=NOWHERE))


def test_a_configuration_error_does_not_print_the_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Uvicorn prints this error's text when the service cannot start."""
    monkeypatch.setenv(VARIABLE, EXPECTED)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with pytest.raises(ValidationError) as refusal:
        Settings()  # type: ignore[call-arg]

    assert "database_url" in str(refusal.value)
    assert EXPECTED[:8] not in str(refusal.value)


def test_whitespace_around_the_key_is_not_part_of_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A value pasted with a newline must not refuse every write."""
    service = _service(monkeypatch, f"  {EXPECTED}\n")

    with pytest.raises(Exception, match="connect"):
        service.post("/collections", json=WRITES[0][1], headers={HEADER: EXPECTED})


@pytest.mark.parametrize("unsendable", ["cl\u00e9", "two\nlines"])
def test_a_key_no_header_can_carry_stops_the_service_from_starting(
    monkeypatch: pytest.MonkeyPatch, unsendable: str
) -> None:
    monkeypatch.setenv(VARIABLE, unsendable)

    with pytest.raises(ValidationError) as refusal:
        Settings(database_url=NOWHERE)

    assert "printable ASCII" in str(refusal.value)
    assert unsendable not in str(refusal.value)


def test_no_key_is_built_in() -> None:
    assert Settings.model_fields[VARIABLE.lower()].default is None
