"""MQTT-Adapter: Subscribe, Publish, LWT-Availability, Reconnect mit Backoff."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from typing import Any, Protocol, Self

import aiomqtt

from ..backoff import Backoff
from ..events import BridgeEvent, EventSink
from ..metrics import BridgeMetrics
from ..settings import Settings

log = logging.getLogger(__name__)

STATUS_TOPIC = "smart_bridge/status"


class MqttMessage(Protocol):
    @property
    def topic(self) -> Any: ...
    @property
    def payload(self) -> Any: ...
    @property
    def retain(self) -> bool: ...


class MqttClient(Protocol):
    @property
    def messages(self) -> AsyncIterator[MqttMessage]: ...
    async def __aenter__(self) -> Self: ...
    async def __aexit__(self, *exc: object) -> None: ...
    async def subscribe(self, topic: str) -> Any: ...
    async def unsubscribe(self, topic: str) -> Any: ...
    async def publish(
        self, topic: str, payload: Any = None, qos: int = 0, retain: bool = False
    ) -> None: ...


ClientFactory = Callable[[], MqttClient]


class MqttNotConnectedError(Exception):
    pass


def aiomqtt_factory(settings: Settings) -> ClientFactory:
    if settings.mqtt_host is None:
        raise ValueError("MQTT_HOST not set")
    host = settings.mqtt_host

    def make() -> MqttClient:
        return aiomqtt.Client(  # type: ignore[return-value]
            host,
            settings.mqtt_port,
            username=settings.mqtt_user,
            password=settings.mqtt_password,
            will=aiomqtt.Will(STATUS_TOPIC, "offline", retain=True),
        )

    return make


def _decode(payload: Any) -> str:
    if isinstance(payload, bytes | bytearray):
        return bytes(payload).decode("utf-8", errors="replace")
    return "" if payload is None else str(payload)


class MqttAdapter:
    def __init__(
        self,
        factory: ClientFactory,
        sink: EventSink,
        topics: Sequence[str] = (),
        *,
        backoff: Backoff | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        on_connect: Callable[[], Awaitable[None]] | None = None,
        on_disconnect: Callable[[], None] | None = None,
        metrics: BridgeMetrics | None = None,
        stable_after: float = 30.0,
        monotonic: Callable[[], float] = time.monotonic,
        fixed_topics: Sequence[str] = (),
    ) -> None:
        self._on_connect = on_connect
        self._on_disconnect = on_disconnect
        self._factory, self._sink = factory, sink
        self._topics = list(topics)  # Regel-Filter (Hot-Reload über `set_topics`)
        self._fixed = list(fixed_topics)  # z. B. Statestream, nie per Hot-Reload entfernt
        self._dynamic: dict[str, int] = {}  # Laufzeit-Abos (Proxy), mit Referenzzähler
        self._backoff = backoff or Backoff()
        self._sleep = sleep
        self._metrics = metrics
        self._stable_after = stable_after
        self._monotonic = monotonic
        self._client: MqttClient | None = None
        self.connected = False

    async def run(self) -> None:
        while True:
            connected_at: float | None = None
            try:
                if self._metrics:
                    self._metrics.inc("mqtt_connection_attempts")
                async with self._factory() as client:
                    await client.publish(STATUS_TOPIC, "online", retain=True)
                    for topic in self.topics:
                        await client.subscribe(topic)
                    self._client, self.connected = client, True
                    connected_at = self._monotonic()
                    if self._on_connect is not None:
                        await self._on_connect()
                    async for msg in client.messages:
                        await self._sink(
                            BridgeEvent(
                                "mqtt",
                                "mqtt_message",
                                {
                                    "topic": str(msg.topic),
                                    "payload": _decode(msg.payload),
                                    "retain": msg.retain,
                                },
                            )
                        )
                        if self._metrics:
                            self._metrics.inc("mqtt_messages")
                log.warning("MQTT stream ended")
            except Exception as exc:  # neu verbinden statt sterben
                log.warning("MQTT connection lost: %r", exc)
            finally:
                was_connected = self.connected
                self._client, self.connected = None, False
                if was_connected and self._on_disconnect is not None:
                    self._on_disconnect()
            if connected_at is not None and self._monotonic() - connected_at >= self._stable_after:
                self._backoff.reset()
            if self._metrics:
                self._metrics.inc("mqtt_reconnects")
            await self._sleep(self._backoff.next_delay())

    @property
    def topics(self) -> list[str]:
        """Alle aktiven Filter (fest, Regeln, Laufzeit), ohne Duplikate, stabile Reihenfolge."""
        return list(dict.fromkeys([*self._fixed, *self._topics, *self._dynamic]))

    async def _resync(self, before: list[str]) -> None:
        after = self.topics
        if self._client is None:
            return
        for topic in [t for t in before if t not in after]:
            await self._client.unsubscribe(topic)
        for topic in [t for t in after if t not in before]:
            await self._client.subscribe(topic)

    async def set_topics(self, topics: Sequence[str]) -> None:
        """Aktualisiert MQTT-Filter bei Hot-Reload ohne bis zum Reconnect zu warten."""
        before = self.topics
        self._topics = list(topics)
        await self._resync(before)

    async def add_dynamic(self, topic: str) -> None:
        """Laufzeit-Abo (z. B. `mqtt/subscribe` eines Proxy-Clients), referenzgezählt."""
        before = self.topics
        self._dynamic[topic] = self._dynamic.get(topic, 0) + 1
        await self._resync(before)

    async def remove_dynamic(self, topic: str) -> None:
        if topic not in self._dynamic:
            return
        before = self.topics
        self._dynamic[topic] -= 1
        if self._dynamic[topic] <= 0:
            del self._dynamic[topic]
        await self._resync(before)

    async def publish(
        self, topic: str, payload: str | bytes, retain: bool = False, qos: int = 0
    ) -> None:
        if self._client is None:
            raise MqttNotConnectedError(topic)
        await self._client.publish(topic, payload, qos=qos, retain=retain)
