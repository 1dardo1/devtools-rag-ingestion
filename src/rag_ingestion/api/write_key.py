"""The one key a caller needs to create anything. ADR 0033.

Declared on each route that writes, so it is checked before the route's use case
is built: a refused request opens no database connection. Reads carry no key.
"""

import hmac
from typing import Annotated

from fastapi import Depends
from fastapi.security import APIKeyHeader
from pydantic import SecretStr

_HEADER = APIKeyHeader(
    name="X-API-Key",
    auto_error=False,
    description="Needed to create anything, when the service has a key configured.",
)


class WriteKeyRefusedError(Exception):
    """A write arrived without the configured key, or with another one."""

    def __init__(self) -> None:
        super().__init__("This request needs a valid X-API-Key header.")


def expected_write_key() -> SecretStr | None:
    """Supply the configured key. Overridden at composition.

    Unlike the providers in `dependencies.py` this one does not raise when it is
    not overridden: no key is a legitimate configuration. What keeps the
    composition root from forgetting it is `tests/unit/api/test_write_key.py`,
    which drives the real `build`.
    """
    return None


def require_write_key(
    supplied: Annotated[str | None, Depends(_HEADER)],
    expected: Annotated[SecretStr | None, Depends(expected_write_key)],
) -> None:
    """Refuse the request unless it carries the configured key."""
    if expected is None:
        return
    # In constant time, so the response time does not reveal how much of a guess
    # was right. As bytes, because `compare_digest` rejects a non-ASCII `str`,
    # and a caller chooses what the header holds.
    if supplied is None or not hmac.compare_digest(
        supplied.encode(), expected.get_secret_value().encode()
    ):
        raise WriteKeyRefusedError
