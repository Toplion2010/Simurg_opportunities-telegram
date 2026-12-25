"""A capped batch run must share its slots between channels, and stop without
losing anything when the LLM quota runs out."""
import asyncio
import random
from types import SimpleNamespace

from src.collector.fetcher import compute_safe_cursors, fair_order
from src.core.exceptions import LLMQuotaExhaustedError
from src.processor import worker


def _payload(channel_id, msg_id):
    return {
        "channel_id": channel_id,
        "telegram_msg_id": msg_id,
        "text": "x",
        "received_at": "2026-12-24T00:00:00+00:00",
        "media_path": None,
    }


def test_every_channel_gets_a_turn_before_any_gets_a_second():
    payloads = [_payload(c, m) for c in range(1, 6) for m in range(30, 0, -1)]
    ordered = fair_order(payloads, random.Random(1))
    assert len(ordered) == len(payloads)
    assert {p["channel_id"] for p in ordered[:5]} == {1, 2, 3, 4, 5}
    assert {p["channel_id"] for p in ordered[5:10]} == {1, 2, 3, 4, 5}


def test_messages_within_a_channel_stay_oldest_first():
    payloads = [_payload(1, m) for m in (9, 3, 7)] + [_payload(2, 4)]
    ordered = fair_order(payloads, random.Random(0))
    assert [p["telegram_msg_id"] for p in ordered if p["channel_id"] == 1] == [3, 7, 9]


def test_a_capped_run_only_advances_past_what_it_processed():
    payloads = [_payload(c, m) for c in (1, 2, 3) for m in (10, 11, 12)]
    capped = fair_order(payloads, random.Random(0))[:4]
    cursors = compute_safe_cursors(capped, failed=set())
    assert sorted(cursors.values()) == [10, 10, 11]


def test_low_channel_ids_are_not_favoured_between_runs():
    payloads = [_payload(c, 1) for c in range(1, 21)]
    first = {fair_order(payloads, random.Random(s))[0]["channel_id"] for s in range(60)}
    assert len(first) > 10


def _factory(monkeypatch, calls, quota_after=None):
    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def commit(self):
            pass

        async def rollback(self):
            pass

    class Pipeline:
        async def run(self, raw, **kwargs):
            calls.append(raw)
            if quota_after is not None and len(calls) > quota_after:
                raise LLMQuotaExhaustedError("out")
            return ["opp"]

    class RawRepo:
        def __init__(self, session):
            pass

        async def create(self, **kwargs):
            return kwargs["telegram_msg_id"]

    async def no_channel(session, telegram_id):
        return None

    monkeypatch.setattr(worker, "RawMessageRepository", RawRepo)
    monkeypatch.setattr(worker, "_resolve_channel", no_channel)
    return SimpleNamespace(_session_factory=Session, make_pipeline=lambda s: Pipeline())


def test_quota_exhaustion_leaves_the_rest_queued(monkeypatch):
    calls = []
    factory = _factory(monkeypatch, calls, quota_after=2)
    payloads = [_payload(1, m) for m in range(1, 7)]

    processed, created, errors, failed = asyncio.run(worker.process_payloads(factory, payloads))

    assert (processed, created, errors) == (2, 2, 0)
    assert len(calls) == 3
    assert failed == {(1, 3), (1, 4), (1, 5), (1, 6)}
    assert compute_safe_cursors(payloads, failed) == {1: 2}


def test_time_budget_leaves_the_rest_queued(monkeypatch):
    calls = []
    factory = _factory(monkeypatch, calls)
    clock = iter([0, 0, 40, 80, 120])
    monkeypatch.setattr(worker.time, "monotonic", lambda: next(clock, 120))
    payloads = [_payload(1, m) for m in range(1, 5)]

    async def go():
        # asyncio's own loop reads time.monotonic, so call the coroutine directly.
        return await worker.process_payloads(factory, payloads, max_seconds=60)

    coro = go()
    try:
        coro.send(None)
    except StopIteration as done:
        processed, _, errors, failed = done.value

    assert (processed, errors) == (2, 0)
    assert failed == {(1, 3), (1, 4)}
