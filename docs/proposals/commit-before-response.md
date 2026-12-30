# Proposal: commit the transaction before the response is sent

- **Status:** **Built** (ADR 0017). Approved by Carlos on 2026-12-29, all three questions answered yes:
  `scope="function"` on all five providers, the plain-text `500`, and one pull
  request.
- **Scope:** `main.py`, one integration test, a correction to ADR 0017.

## The defect

`POST /collections` and `POST /collections/{id}/documents` can answer `201` or
`202` for a write that is then lost, and every successful write is acknowledged
before it is durable.

The cause is in `main.py`. The five providers declare `Depends(unit_of_work)`,
a `yield` dependency whose code after `yield` commits. FastAPI's default scope
for such a dependency is `"request"`: it exits **after** the response has been
sent (FastAPI 0.141.1, `routing.request_response`).

## Evidence

Reproduced on 2026-12-29 at `b869d03` (before the content route was merged; the
fifth provider it added declares the same dependency): the real `build()`, uvicorn on a local
port, PostgreSQL 16. A temporary deferred constraint trigger slept one second at
commit and, when asked to, raised there.

| Case | Today | With the change below |
|---|---|---|
| Slow commit, `POST /collections` | `201` in 0.03 s, row not visible yet | `201` in 1.03 s, row visible |
| Failing commit, `POST /collections` | `201`, no row | `500`, no row |
| Failing commit, `POST .../documents` | `202`, no document, no outbox row | `500`, neither |

The atomicity of the document and its outbox row holds: both are lost together.
What is wrong is the answer. The client holds an identifier that will never
exist, and has no reason to retry.

The first row is a second effect: a client that reads or posts to what it has
just created can be refused, because the commit has not happened yet.

The failure was injected. How often a real commit fails here has not been
measured; a connection lost between the last statement and `COMMIT` is the
likely way.

## Recommendation

Give the one transaction dependency function scope, in each of the five
providers in `main.py`:

```python
connection: Annotated[Connection, Depends(unit_of_work, scope="function")]
```

FastAPI then exits it when the endpoint has returned and its response has been
built, and before the response is sent.

- Five lines. No change to the domain, the ports, the adapters, the schema, the
  dependencies (`scope` is in the version already locked) or the OpenAPI.
- A failed commit becomes the unhandled-error `500`: a plain-text body without
  `X-Request-Id`, as for any other unexpected exception today.
- A successful response takes as long as its commit.
- With the change, at `b869d03`, the unit and PostgreSQL integration tests passed
  (474); the 10 tests in the two Redis files were not run. It has not been re-run
  since the content route was merged.

**The scope must be on `Depends(unit_of_work, ...)`.** Putting it on the
endpoints' `Depends(ingest_document, ...)` in `api/routes.py` was tried and
changes nothing: the generator nested inside keeps its own default.

### The test

An integration test that makes the commit fail with a deferred trigger and
asserts `500` on **both** write routes, so that dropping the scope from either
provider fails it. `TestClient(app, raise_server_exceptions=False)` is enough to
see the defect: it answered `201` before the change and `500` after, so no real
server is needed. It is written first and seen to fail.

## Rejected alternative

**Commit explicitly before returning**, in each write endpoint or in the use
cases behind a new unit-of-work port. It does not depend on FastAPI's exit
ordering, which is its merit. It is rejected because:

- in the endpoints, the web layer learns about transactions and each new write
  route has to remember the commit;
- in the use cases, it needs a new port and moves the boundary ADR 0013 and ADR
  0017 put in the composition root;
- either is much more code than a parameter FastAPI offers for exactly this, and
  the test above guards the ordering if an upgrade changes it.

## Check against ADR 0017

The decision stands: the boundary is still `transaction_per_request`, one
connection and one commit per request, the only `commit()` of the API.

- **One connection for the three adapters:** still true. An ingestion has one
  provider asking for `unit_of_work` once.
- **Rollback on an endpoint's exception:** unchanged. The provider's code is not
  touched, and the existing tests of the boundary passed.
- **A failure while the response is serialised** still rolls back, because
  serialisation happens before the function-scoped exit.

What ADR 0017 does not say, and needs a correction in place: **when** the commit
happens relative to the response, and that it depends on `scope="function"`.
The docstring of `transaction_per_request` gets the same sentence.

## Questions for Carlos

1. Do you approve `scope="function"` on the five providers, reads included? (I
   recommend all five: one rule, and a read's commit costs next to nothing.)
2. Is the plain-text `500` acceptable for a failed commit? (A JSON body with a
   code would change the HTTP API and belongs in its own proposal.)
3. One pull request with the test, the change and the ADR 0017 correction?
