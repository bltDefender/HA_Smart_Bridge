"""HA `mqtt_statestream` als Zustandsquelle.

Topic-Schema (HA): `<base>/<domain>/<object_id>/<key>` mit `key` = `state`, `last_changed`,
`last_updated` oder ein Attributname (Payload JSON-kodiert). Alle Nachrichten sind retained,
daher liefert ein frisches Abo den Vollsync. Ein Zustandswechsel kommt als Folge mehrerer
Nachrichten (state, Zeitstempel, Attribute); sie werden kurz gesammelt (`settle`) und dann
als ein Update in den `StateStore` geschrieben.

Mit `base_topic: homeassistant` teilt sich der Stream den Präfix mit MQTT-Discovery
(`homeassistant/<component>/[<node>/]<object>/config`). Discovery-Topics werden ignoriert:
5-stufige fallen durch das Abo-Muster, 4-stufige über den Schlüssel `config`.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..clock import Now, utc_now
from ..state import EntityState, StateStore

log = logging.getLogger(__name__)

TIMESTAMP_KEYS = ("last_changed", "last_updated")
IGNORED_KEYS = frozenset({"config"})  # MQTT-Discovery unter demselben Präfix
RATE_WINDOW = 300.0  # Sekunden für die Update-Frequenz
# Mit `publish_attributes: false` kommen keine Attribute mehr; diese (statischen) Metadaten holt
# die Bridge dann periodisch aus HA (`get_states`) und legt sie unter die Stream-Zustände.
STATIC_KEYS = (
    "friendly_name",
    "unit_of_measurement",
    "device_class",
    "state_class",
    "icon",
    "options",
)


def static_attributes(states: Any) -> dict[str, dict[str, Any]]:
    """`get_states`-Antwort → entity_id → nur statische Attribute (`STATIC_KEYS`)."""
    out: dict[str, dict[str, Any]] = {}
    if not isinstance(states, list):
        return out
    for item in states:
        if not isinstance(item, dict) or not isinstance(item.get("entity_id"), str):
            continue
        attrs = item.get("attributes")
        if isinstance(attrs, dict):
            meta = {k: attrs[k] for k in STATIC_KEYS if k in attrs}
            if meta:
                out[item["entity_id"]] = meta
    return out


def parse_topic(base: str, topic: str) -> tuple[str, str] | None:
    """`<base>/<domain>/<object_id>/<key>` → (`domain.object_id`, key), sonst None."""
    prefix = base.strip("/") + "/"
    if not topic.startswith(prefix):
        return None
    rest = topic[len(prefix) :].split("/")
    if len(rest) != 3 or not all(rest):
        return None
    domain, object_id, key = rest
    if key in IGNORED_KEYS:
        return None
    return f"{domain}.{object_id}", key


def decode_value(payload: str) -> Any:
    """Attribut-Payloads sind JSON; alles andere bleibt Text."""
    try:
        return json.loads(payload)
    except ValueError:
        return payload


def parse_timestamp(payload: str) -> datetime | None:
    raw = decode_value(payload)
    if not isinstance(raw, str):
        return None
    try:
        ts = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return ts if ts.tzinfo is not None else None


@dataclass
class _Entity:
    state: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)
    last_changed: datetime | None = None


@dataclass
class _Stats:
    first_seen: float
    last_seen: float
    last_seen_wall: datetime
    messages: int = 0
    state_messages: int = 0
    last_state: str | None = None
    state_times: deque[float] = field(default_factory=lambda: deque(maxlen=2000))
    message_times: deque[float] = field(default_factory=lambda: deque(maxlen=2000))


class StreamStats:
    """Zählt je Entity, wie oft und wie häufig Statestream-Nachrichten ankommen."""

    def __init__(self, monotonic: Callable[[], float] = time.monotonic, now: Now = utc_now):
        self._mono, self._now = monotonic, now
        self._entities: dict[str, _Stats] = {}
        self.total = 0
        self.ignored = 0
        self._times: deque[float] = deque(maxlen=20000)

    def record(self, entity_id: str, key: str, value: str | None) -> None:
        t = self._mono()
        self.total += 1
        self._times.append(t)
        st = self._entities.get(entity_id)
        if st is None:
            st = self._entities[entity_id] = _Stats(t, t, self._now())
        st.messages += 1
        st.last_seen, st.last_seen_wall = t, self._now()
        st.message_times.append(t)
        if key == "state":
            st.state_messages += 1
            st.last_state = value
            st.state_times.append(t)

    @staticmethod
    def _per_minute(times: deque[float], now: float, since: float) -> float:
        window = min(RATE_WINDOW, max(now - since, 1.0))
        count = sum(1 for x in times if now - x <= window)
        return round(count * 60.0 / window, 2)

    def snapshot(self) -> dict[str, Any]:
        now = self._mono()
        rows: list[dict[str, Any]] = []
        for eid, st in self._entities.items():
            rows.append(
                {
                    "entity_id": eid,
                    "domain": eid.split(".", 1)[0],
                    "messages": st.messages,
                    "state_messages": st.state_messages,
                    "state_per_min": self._per_minute(st.state_times, now, st.first_seen),
                    "messages_per_min": self._per_minute(st.message_times, now, st.first_seen),
                    "last_state": st.last_state,
                    "last_seen": st.last_seen_wall.isoformat(),
                    "age_s": round(now - st.last_seen, 1),
                }
            )
        rows.sort(key=lambda r: (-r["messages_per_min"], r["entity_id"]))
        first = min((s.first_seen for s in self._entities.values()), default=now)
        return {
            "entities": rows,
            "total_messages": self.total,
            "ignored_messages": self.ignored,
            "messages_per_min": self._per_minute(self._times, now, first),
        }


class StatestreamSource:
    """Baut aus Statestream-Nachrichten Entity-Zustände und schreibt sie in den `StateStore`.

    Vollsync: nach dem (Re-)Connect kommen alle retained Nachrichten; sobald `sync_quiet`
    Sekunden keine retained Nachricht mehr kam (Live-Verkehr zählt nicht, spätestens nach
    `sync_timeout`), übernimmt `merge_all` den Bestand und `synced` wird gesetzt. HA
    veröffentlicht nur geänderte Entities; was (noch) keine retained Nachricht hat, wird
    nicht gelöscht, sondern bleibt mit letztem Wert `stale`, bis es sich ändert. Danach geht
    jede Änderung nach `settle` Sekunden in den Store. Verbindungsverlust: alle Entities
    `stale` (über `on_disconnect`).

    `attributes=False` (HA `publish_attributes: false`): Attribut-Topics werden ignoriert, weil
    der Broker sonst die letzten, nicht mehr aktualisierten Werte retained ausliefert.
    Statische Metadaten kommen dann über `set_static()`.
    """

    def __init__(
        self,
        base_topic: str,
        store: StateStore,
        *,
        settle: float = 0.15,
        sync_quiet: float = 1.5,
        sync_timeout: float = 30.0,
        attributes: bool = True,
        monotonic: Callable[[], float] = time.monotonic,
        now: Now = utc_now,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.base = base_topic.strip("/")
        self.topic_filter = f"{self.base}/+/+/+"
        self._store = store
        self._settle, self._quiet, self._timeout = settle, sync_quiet, sync_timeout
        self._mono, self._sleep = monotonic, sleep
        self.attributes = attributes
        self._static: dict[str, dict[str, Any]] = {}
        self._entities: dict[str, _Entity] = {}
        self._dirty: set[str] = set()
        self._flush_task: asyncio.Task[None] | None = None
        self._sync_task: asyncio.Task[None] | None = None
        self._last_message = 0.0
        self.synced = asyncio.Event()
        self.stats = StreamStats(monotonic, now)

    def handles(self, topic: str) -> bool:
        return topic.startswith(self.base + "/")

    # --- Lebenszyklus (vom MqttAdapter aufgerufen) ------------------------

    async def on_connect(self) -> None:
        self._entities.clear()
        self._dirty.clear()
        self.synced.clear()
        self._last_message = self._mono()
        self._cancel(self._sync_task)
        self._sync_task = asyncio.create_task(self._initial_sync())

    def on_disconnect(self) -> None:
        self.synced.clear()
        self._cancel(self._sync_task)
        self._cancel(self._flush_task)
        self._sync_task = self._flush_task = None
        self._store.mark_all_stale()

    @staticmethod
    def _cancel(task: asyncio.Task[None] | None) -> None:
        if task is not None and not task.done():
            task.cancel()

    async def close(self) -> None:
        for task in (self._sync_task, self._flush_task):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task

    # --- Nachrichten ------------------------------------------------------

    async def on_message(self, topic: str, payload: str, retain: bool = True) -> None:
        parsed = parse_topic(self.base, topic)
        if parsed is None:
            self.stats.ignored += 1
            return
        entity_id, key = parsed
        if not self.attributes and key not in ("state", *TIMESTAMP_KEYS):
            self.stats.ignored += 1  # veraltete retained Attribute
            return
        if retain:
            self._last_message = self._mono()  # Ruhephase des Vollsyncs: nur retained zählt
        ent = self._entities.setdefault(entity_id, _Entity())
        if key == "state":
            ent.state = payload
        elif key == "last_changed":
            ent.last_changed = parse_timestamp(payload) or ent.last_changed
        elif key == "last_updated":
            pass  # nur Statistik; `last_changed` reicht dem StateStore
        else:
            ent.attributes = {**ent.attributes, key: decode_value(payload)}
        self.stats.record(entity_id, key, payload if key == "state" else None)
        if not self.synced.is_set():
            return  # Vollsync sammelt noch
        self._dirty.add(entity_id)
        if self._flush_task is None or self._flush_task.done():
            self._flush_task = asyncio.create_task(self._flush_later())

    async def _flush_later(self) -> None:
        await self._sleep(self._settle)
        await self.flush()

    async def flush(self) -> None:
        dirty, self._dirty = self._dirty, set()
        for entity_id in sorted(dirty):
            ent = self._entities.get(entity_id)
            if ent is None or ent.state is None:
                continue  # Attribute ohne Zustand: warten auf `state`
            await self._store.update(
                entity_id, ent.state, self._attrs(entity_id, ent), ent.last_changed
            )

    def _attrs(self, entity_id: str, ent: _Entity) -> dict[str, Any]:
        return {**self._static.get(entity_id, {}), **ent.attributes}

    async def set_static(self, static: dict[str, dict[str, Any]]) -> int:
        """Statische Metadaten übernehmen; nach dem Sync sofort auf den Bestand anwenden.

        Liefert die Zahl der Entities, deren Attribute sich dadurch geändert haben.
        """
        self._static = static
        if not self.synced.is_set():
            return 0
        batch = []
        for entity_id, ent in sorted(self._entities.items()):
            current = self._store.get(entity_id)
            if ent.state is None or current is None or current.state != ent.state:
                continue  # neuer Zustand unterwegs: der nächste flush bringt die Metadaten mit
            attrs = self._attrs(entity_id, ent)
            if current.attributes != attrs:
                batch.append(EntityState(entity_id, ent.state, attrs, current.last_changed))
        if batch:
            await self._store.merge_all(batch)
        return len(batch)

    async def _initial_sync(self) -> None:
        started = self._mono()
        while True:
            await self._sleep(0.25)
            now = self._mono()
            if now - self._last_message >= self._quiet or now - started >= self._timeout:
                break
        await self.sync_now()

    async def sync_now(self) -> None:
        """Übernimmt den gesammelten Bestand als Vollsync (auch für Tests direkt aufrufbar)."""
        states = [
            EntityState(eid, e.state, self._attrs(eid, e), e.last_changed or utc_now())
            for eid, e in self._entities.items()
            if e.state is not None
        ]
        if not states:
            # Leerer Broker (Statestream aus/ohne retain): Bestand nicht löschen, bleibt stale.
            log.warning("statestream: no retained states under %s/#", self.base)
            self.synced.set()
            return
        await self._store.merge_all(states)
        self._dirty.clear()
        self.synced.set()
        log.info("statestream synced: %d entities", len(states))
