"""Everything the service needs told to it from outside.

`ARCHITECTURE.md` names this file and its mechanism: "settings via Pydantic
Settings". The value of that over reading `os.environ` by hand is not brevity —
it is that **a missing or malformed setting stops the process from starting**
rather than surfacing as a failure on the first request that needed it.
"""

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """The service's configuration, read from the environment or a `.env` file.

    `extra="forbid"` so that a misspelled variable is an error rather than a
    setting that silently keeps its default — the failure mode configuration is
    worst at.

    `hide_input_in_errors` because a validation error otherwise quotes the raw
    values, secrets included, into the traceback of a service that cannot start.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="forbid",
        hide_input_in_errors=True,
    )

    database_url: str = Field(
        description=(
            "A libpq connection URL, as psycopg and psql accept it —"
            " scheme, optional credentials, host, port and database."
            " For example postgresql://postgres@localhost:5432/ingestion;"
            " a deployment's will also carry a password."
        )
    )
    """The example here is deliberately password-free.

    It used to spell the shape out with a literal `user:password@` in it, which
    `test_no_secret_is_committed` flagged on its first run — correctly, because
    that is exactly the shape of the one credential this service could leak, and a
    guard that makes an exception for "obvious placeholders" is a guard that can
    be talked into ignoring the real thing. The example now matches what
    `compose.yaml` actually runs, and says in prose what it no longer shows.
    """
    log_level: str = "INFO"

    redis_url: SecretStr | None = None
    """Where the relay sends events. **A secret**, so never logged or committed.

    Optional because the API does not use it: only `python -m rag_ingestion.relay`
    needs it, and refuses to start without it (exit status 2). A `SecretStr` so
    that printing the settings, or a traceback holding them, shows asterisks. A
    hosted Redis' URL carries its password; it belongs in the deployment's secret
    store. ADR 0022, ADR 0027.
    """

    # The parentheses, and the `fmt: skip` that keeps them, are for
    # `test_no_secret_is_committed`: it reads a bare annotation on a name ending
    # like this one as an assigned value.
    # `test_no_key_is_built_in` holds what that leaves unchecked: the default.
    write_api_key: (SecretStr | None) = None  # fmt: skip
    """What a caller sends in `X-API-Key` to create anything. **A secret.**

    Unset or blank means writes are open, which is what a laptop, CI and the
    compose stack want and what a deployment must not have: the service warns
    about it when it starts. Reads never need it. ADR 0033.
    """

    relay_batch_size: int = Field(default=100, ge=1)
    """How many outbox rows one relay transaction claims. ADR 0028."""

    max_body_bytes: int = 7 * 1024 * 1024
    """The largest request body the service will read, in bytes on the wire.

    Deliberately **not** the domain's `max_document_size_in_bytes`, and larger
    than it. That one is 5 MiB of decoded content; base64 inside JSON turns the
    same document into roughly 6.7 MiB on the wire, so a cap set to the domain's
    figure would refuse documents the domain accepts. 7 MiB leaves the base64
    expansion plus room for the metadata around it.

    A plain number rather than one derived from the domain's limit, because a
    reader of a configuration file should see the figure. What keeps the two from
    drifting apart is a test —
    `test_the_body_cap_cannot_refuse_a_document_the_domain_accepts` — which fails
    if either moves without the other, the same way two other rules in this
    service are held by guards rather than by review.
    """

    @field_validator("write_api_key")
    @classmethod
    def _usable_or_unset(cls, value: SecretStr | None) -> SecretStr | None:
        """Strip the key, take a blank one as none, refuse an unsendable one."""
        stripped = "" if value is None else value.get_secret_value().strip()
        if not stripped:
            return None
        # A header cannot be relied on to carry anything else, so such a key
        # would refuse every write. The message must not quote it.
        if not (stripped.isascii() and stripped.isprintable()):
            message = "WRITE_API_KEY must be printable ASCII"
            raise ValueError(message)
        return SecretStr(stripped)
