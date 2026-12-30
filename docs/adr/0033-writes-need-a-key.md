# 33. Creating anything needs a key; reading stays public

- **Status:** Accepted
- **Last revised:** 2026-12-30

## Context

The service is public and, until now, anyone could create a collection or submit
a document (ADR 0025). With retrieval about to index what arrives, an upload also
spends the free daily allowance of the embedding provider, fills Neon's 0.5 GB and
puts text into what questions are answered from. Keeping a collection's identifier
private is no protection, because a query answer names documents and
`GET /documents/{document_id}` returns the collection each belongs to. Carlos approved this on 2026-12-30.

## Options considered

- **A shared key on the write routes.** Chosen.
- **Retrieval indexes only an allow-list of collections.** Rejected. It protects
  the allowance but leaves the database, the stream and the indexed collection
  itself open to anyone.
- **Accounts, tokens or OAuth.** Rejected. There is one writer, and each of these
  is a system to run for it.
- **A key on reads too.** Rejected. The demo is public, and contracts ADR 0010
  has retrieval fetch content without authentication.
- **Refusing to start without a key.** Rejected. A laptop, CI and the compose
  stack would each need one, and merging would stop the deployed service until
  the variable was set.

## Decision

`POST /collections` and `POST /collections/{collection_id}/documents` require the
header `X-API-Key` to equal the `WRITE_API_KEY` setting, compared in constant
time. Otherwise they answer `401` with the code `invalid_api_key`, before the
route's use case is built and so without opening a database connection.

With `WRITE_API_KEY` unset or blank, writes are open and the service logs a
warning when it starts. Whitespace around the key is stripped, and a key that is
not printable ASCII stops the service from starting, because no client could send
it reliably. Configuration errors do not quote the values they refuse.

The check is a FastAPI dependency declared on each write route. A test fails if
any operation in the application's OpenAPI document that is not a read answers
anything but `401` without the key; a route left out of that document would
escape it.

## Consequences

**Positive.** A stranger can no longer spend the allowance, fill the database or
add text to a collection.

**Negative: it fails open.** A deployment missing the variable is as public as
before, and only the warning says so. After deploying, an unauthenticated write
has to be tried once. A `render.yaml` entry with `sync: false` does not prompt for
a value on a service that already exists, so it is added by hand.

**Negative: one key for every writer**, with no identity, expiry or record of who
wrote. Changing it means changing it in the service and in every client at once.

**Negative: nothing limits guesses.** Only a long random key stands against that.

**Negative: the body is read before the key is checked.** FastAPI reads it first,
so a refused request still costs up to the body cap (ADR 0018), and a body that is
not JSON answers `422` rather than `401`, and one that is not UTF-8 answers `400`.

**Negative: reads stay public**, so whoever holds a document's identifier can
still download it.

**This changes the HTTP API.** A client that writes to a configured service and
sends no key now gets `401`.
