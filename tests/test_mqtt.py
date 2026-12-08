import asyncio
import contextlib
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Self

import pytest

from smart_bridge.adapters.mqtt import STATUS_TOPIC, MqttAdapter, MqttNotConnectedError
from smart_bridge.backoff import Backoff
from smart_bridge.events import BridgeEvent
from smart_bridge.metrics import BridgeMetrics


@dataclass
class Msg:
    topic: str
    payload: bytes
    retain: bool = False


class FakeClient:
    def __init__(self, script: list[Msg], fail: bool, log: list[tuple[str, Any]]) -> None:
        self._script, self._fail, self.log = script, fail, log

    async def __aenter__(self) -> Self:
        if self._fail:
            raise ConnectionError("boom")
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def subscribe(self, topic: str) -> None:
        self.log.append(("sub", topic))

    async def unsubscribe(self, topic: str) -> None:
        self.log.append(("unsub", topic))

    async def publish(
        self, topic: str, payload: Any = None, qos: int = 0, retain: bool = False
    ) -> None:
        self.log.append(("pub", (topic, payload, retain)))

    @property
    def messages(self) -> AsyncIterator[Msg]:
        async def gen() -> AsyncIterator[Msg]:
            for m in self._script:
                yield m
            await asyncio.Event().wait()

        return gen()


async def test_reconnects_subscribes_and_forwards() -> None:
    log: list[tuple[str, Any]] = []
    attempts = 0

    def factory() -> FakeClient:
        nonlocal attempts
        attempts += 1
        return FakeClient([Msg("a/b", b"hi")], fail=attempts == 1, log=log)

    got: list[BridgeEvent] = []
    delays: list[float] = []

    async def sink(e: BridgeEvent) -> None:
        got.append(e)

    async def sleep(d: float) -> None:
        delays.append(d)

    adapter = MqttAdapter(factory, sink, ["a/#"], backoff=Backoff(1, 8), sleep=sleep)
    task = asyncio.create_task(adapter.run())
    async with asyncio.timeout(5):
        while not got:
            await asyncio.sleep(0.01)
    task.cancel()
    assert delays == [1.0]
    assert got[0].data == {"topic": "a/b", "payload": "hi", "retain": False}
    assert ("sub", "a/#") in log and ("pub", (STATUS_TOPIC, "online", True)) in log


async def test_publish_requires_connection() -> None:
    adapter = MqttAdapter(lambda: FakeClient([], False, []), _noop)
    with pytest.raises(MqttNotConnectedError):
        await adapter.publish("x", "y")


async def test_set_topics_unsubscribes_removed_and_subscribes_new_filters() -> None:
    log: list[tuple[str, Any]] = []
    adapter = MqttAdapter(lambda: FakeClient([], False, log), _noop, ["old/#"])
    client = FakeClient([], False, log)
    adapter._client = client
    await adapter.set_topics(["new/#", "keep/#"])
    assert log == [("unsub", "old/#"), ("sub", "new/#"), ("sub", "keep/#")]


async def _noop(_: BridgeEvent) -> None:
    return None


async def test_on_connect_runs_after_subscribe() -> None:
    log: list[tuple[str, Any]] = []

    async def hook() -> None:
        log.append(("hook", None))
        raise asyncio.CancelledError  # Stream blockiert sonst endlos

    adapter = MqttAdapter(lambda: FakeClient([], False, log), _noop, ["a/#"], on_connect=hook)
    with contextlib.suppress(asyncio.CancelledError):
        await adapter.run()
    kinds = [k for k, _ in log]
    assert kinds.index("hook") > kinds.index("sub")


async def test_short_mqtt_flaps_preserve_exponential_backoff() -> None:
    class FlappingClient(FakeClient):
        @property
        def messages(self) -> AsyncIterator[Msg]:
            async def gen() -> AsyncIterator[Msg]:
                if False:
                    yield Msg("unused", b"")

            return gen()

    attempts = 0
    delays: list[float] = []
    now = 0.0
    metrics = BridgeMetrics()

    def factory() -> FlappingClient:
        nonlocal attempts
        attempts += 1
        return FlappingClient([], False, [])

    async def sleep(delay: float) -> None:
        nonlocal now
        delays.append(delay)
        now += delay
        if len(delays) == 3:
            raise asyncio.CancelledError

    adapter = MqttAdapter(
        factory,
        _noop,
        backoff=Backoff(1, 8),
        sleep=sleep,
        metrics=metrics,
        stable_after=30,
        monotonic=lambda: now,
    )
    with contextlib.suppress(asyncio.CancelledError):
        await adapter.run()

    assert attempts == 3
    assert delays == [1, 2, 4]
    payload, _ = metrics.scrape()
    assert b"smart_bridge_mqtt_reconnects_total 3.0" in payload
    assert b"smart_bridge_mqtt_connection_attempts_total 3.0" in payload


async def test_fixed_rule_and_dynamic_topics() -> None:
    log: list[tuple[str, Any]] = []
    connected = asyncio.Event()
    dropped: list[bool] = []

    async def on_connect() -> None:
        connected.set()

    async def sink(e: BridgeEvent) -> None:
        return None

    adapter = MqttAdapter(
        lambda: FakeClient([], fail=False, log=log),
        sink,
        ["rule/#"],
        on_connect=on_connect,
        on_disconnect=lambda: dropped.append(True),
        fixed_topics=["homeassistant/+/+/+"],
    )
    task = asyncio.create_task(adapter.run())
    async with asyncio.timeout(5):
        await connected.wait()
    assert ("sub", "homeassistant/+/+/+") in log and ("sub", "rule/#") in log
    await adapter.add_dynamic("stat/jal/#")
    await adapter.add_dynamic("stat/jal/#")  # zweiter Client: kein zweites Abo
    assert log.count(("sub", "stat/jal/#")) == 1
    await adapter.set_topics([])  # Hot-Reload entfernt nur Regel-Filter
    assert ("unsub", "rule/#") in log
    assert ("unsub", "homeassistant/+/+/+") not in log
    assert ("unsub", "stat/jal/#") not in log
    await adapter.remove_dynamic("stat/jal/#")
    assert ("unsub", "stat/jal/#") not in log
    await adapter.remove_dynamic("stat/jal/#")
    assert ("unsub", "stat/jal/#") in log
    await adapter.publish("t", "p", qos=1)
    assert ("pub", ("t", "p", False)) in log
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert dropped == [True]
