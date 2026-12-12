"""The Redis adapter: the stream the relay sends announcements to.

ADR 0030 chose `redis-py`, the synchronous client, and this package is the only
place that imports it. The relay depends on the `EventBroker` port and never on
the client.
"""
