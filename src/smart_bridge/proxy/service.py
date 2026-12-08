"""Modell-Proxy: stellt externen Clients (3D-Modell) HA-Zustände bereit und nimmt Schaltbefehle an.

Lesen: Zustände aus dem `StateStore` (gespeist vom MQTT-Statestream), Live-Updates als
`state_changed`. Schreiben: jeder Befehl bekommt seine Stufe aus `policy.py`; Stufe 1 läuft
über denselben Dispatcher wie Regelaktionen (MQTT-Befehls-Topic/WS/MCP), Stufe 2 wird
abgelehnt (`approval_required`) und als blockiert protokolliert. Kill-Switch (`/api/pause`)
und `DRY_RUN` gelten auch hier; Dienste mit Cooldown (`tier1.cooldowns`, z. B.
`kia_uvo.force_update`) laufen höchstens einmal je Abstand. `subscribe_entities` liefert
Zustände im kompakten HA-Format und nur für die abonnierten Entities. Jeder Schreibversuch
landet im Audit-Log (`actor="proxy"`).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import aiomqtt
from pydantic import ValidationError

from ..audit import AuditLog
from ..clock import Now, utc_now
from ..events import BridgeEvent
from ..rules.models import Action
from ..state import EntityState, StateChange, StateStore

log = logging.getLogger(__name__)

MAX_COMMANDS_PER_MINUTE = 120
MAX_USER_DATA_BYTES = 2_000_000
QUEUE_SIZE = 5000
LOG_SIZE = 200
INTERNAL_EVENTS = frozenset({"haus3d_targets"})  # vom Modell an die Bridge, nicht an HA

CallService = Callable[
    [str, str, dict[str, Any] | None, dict[str, Any] | None], Awaitable[tuple[str, Any]]
]
MqttPublish = Callable[..., Awaitable[None]]
TopicHook = Callable[[str], Awaitable[None]]
EventForward = Callable[[BridgeEvent], Awaitable[None]]


class ProxyError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def ha_state(st: EntityState) -> dict[str, Any]:
    """Zustand im Format der HA-API (`/api/states`, `get_states`, `state_changed`)."""
    ts = st.last_changed.isoformat()
    return {
        "entity_id": st.entity_id,
        "state": st.state,
        "attributes": st.attributes,
        "last_changed": ts,
        "last_updated": ts,
        "context": {"id": "", "parent_id": None, "user_id": None},
    }


def compressed_state(st: EntityState) -> dict[str, Any]:
    """Zustand im kompakten Format von HAs `subscribe_entities` (`s`, `a`, `c`, `lc`)."""
    return {"s": st.state, "a": st.attributes, "c": "", "lc": st.last_changed.timestamp()}


def compressed_diff(old: EntityState, new: EntityState) -> dict[str, Any] | None:
    """Änderung im Format von `subscribe_entities` (`+` geändert, `-` entfernte Attribute)."""
    plus: dict[str, Any] = {}
    if new.state != old.state:
        plus["s"] = new.state
    if new.last_changed != old.last_changed:
        plus["lc"] = new.last_changed.timestamp()
    changed = {
        k: v for k, v in new.attributes.items() if k not in old.attributes or old.attributes[k] != v
    }
    if changed:
        plus["a"] = changed
    removed = [k for k in old.attributes if k not in new.attributes]
    diff: dict[str, Any] = {}
    if plus:
        diff["+"] = plus
    if removed:
        diff["-"] = {"a": removed}
    return diff or None


@dataclass
class ProxyClient:
    id: str
    remote: str
    user_agent: str
    connected_at: datetime
    queue: asyncio.Queue[dict[str, Any] | None] = field(
        default_factory=lambda: asyncio.Queue(QUEUE_SIZE)
    )
    events: dict[int, str | None] = field(default_factory=dict)  # Abo-ID → event_type
    mqtt: dict[int, str] = field(default_factory=dict)  # Abo-ID → Topic-Filter
    # Abo-ID → Entity-Filter (`None` = alle), HA-Befehl `subscribe_entities`
    entities: dict[int, frozenset[str] | None] = field(default_factory=dict)
    messages_in: int = 0
    messages_out: int = 0
    dropped: int = 0

    def send(self, msg: dict[str, Any] | None) -> None:
        try:
            self.queue.put_nowait(msg)
            self.messages_out += msg is not None
        except asyncio.QueueFull:
            self.dropped += 1

    def info(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "remote": self.remote,
            "user_agent": self.user_agent,
            "connected_at": self.connected_at.isoformat(),
            "subscriptions": sorted({e or "*" for e in self.events.values()})
            + sorted(f"mqtt:{t}" for t in self.mqtt.values())
            + sorted(
                f"entities:{len(f) if f is not None else '*'}" for f in self.entities.values()
            ),
            "messages_in": self.messages_in,
            "messages_out": self.messages_out,
            "dropped": self.dropped,
        }


class ProxyService:
    def __init__(
        self,
        store: StateStore,
        tier: Callable[[Action], int],
        call_service: CallService,
        audit: AuditLog,
        data_dir: Path,
        *,
        mqtt_publish: MqttPublish | None = None,
        mqtt_subscribe: TopicHook | None = None,
        mqtt_unsubscribe: TopicHook | None = None,
        forward_event: EventForward | None = None,
        paused: Callable[[], bool] = lambda: False,
        cooldown: Callable[[str], float | None] = lambda _service: None,
        dry_run: bool = False,
        now: Now = utc_now,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._store, self._tier, self._call = store, tier, call_service
        self._audit = audit
        self._mqtt_publish = mqtt_publish
        self._mqtt_sub, self._mqtt_unsub = mqtt_subscribe, mqtt_unsubscribe
        self._forward = forward_event
        self._paused, self._dry_run = paused, dry_run
        self._cooldown = cooldown
        self._last_run: dict[str, float] = {}  # Dienst → monotonic des letzten Aufrufs
        self._now, self._mono = now, monotonic
        self._state_file = data_dir / "proxy.json"
        self._user_data_file = data_dir / "proxy_user_data.json"
        self.clients: dict[str, ProxyClient] = {}
        self.log: deque[dict[str, Any]] = deque(maxlen=LOG_SIZE)
        self._recent: deque[float] = deque()
        self.counters = {"commands": 0, "blocked": 0, "throttled": 0, "failed": 0}
        self.enabled = self._load_enabled()

    # --- Schalter -----------------------------------------------------------

    def _load_enabled(self) -> bool:
        try:
            return bool(json.loads(self._state_file.read_text(encoding="utf-8"))["enabled"])
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def set_enabled(self, enabled: bool, actor: str) -> dict[str, Any]:
        self.enabled = enabled
        self._state_file.write_text(json.dumps({"enabled": enabled}), encoding="utf-8")
        self._audit.record(actor, "proxy_enabled" if enabled else "proxy_disabled", "proxy")
        if not enabled:
            for client in list(self.clients.values()):
                client.send(None)  # Writer schließt die Verbindung
        return {"enabled": enabled}

    # --- Clients ------------------------------------------------------------

    def register(self, remote: str, user_agent: str) -> ProxyClient:
        client = ProxyClient(uuid.uuid4().hex[:8], remote, user_agent[:200], self._now())
        self.clients[client.id] = client
        log.info("proxy client %s connected from %s", client.id, remote)
        return client

    async def unregister(self, client: ProxyClient) -> None:
        self.clients.pop(client.id, None)
        for topic in list(client.mqtt.values()):
            await self._unsubscribe_topic(topic)
        client.mqtt.clear()
        log.info("proxy client %s disconnected", client.id)

    async def subscribe_mqtt(self, client: ProxyClient, sub_id: int, topic: str) -> None:
        if self._mqtt_sub is None:
            raise ProxyError("not_supported", "MQTT ist in der Bridge nicht konfiguriert")
        if not topic or len(topic) > 300:
            raise ProxyError("invalid_format", "ungültiges Topic")
        await self._mqtt_sub(topic)
        client.mqtt[sub_id] = topic

    async def unsubscribe(self, client: ProxyClient, sub_id: int) -> bool:
        if sub_id in client.events:
            del client.events[sub_id]
            return True
        if sub_id in client.entities:
            del client.entities[sub_id]
            return True
        topic = client.mqtt.pop(sub_id, None)
        if topic is None:
            return False
        await self._unsubscribe_topic(topic)
        return True

    async def _unsubscribe_topic(self, topic: str) -> None:
        if self._mqtt_unsub is not None:
            with contextlib.suppress(Exception):
                await self._mqtt_unsub(topic)

    def subscribe_entities(
        self, client: ProxyClient, sub_id: int, entity_ids: list[str] | None
    ) -> dict[str, Any]:
        """Abo registrieren; liefert das Start-Ereignis (`a`) mit dem aktuellen Bestand."""
        wanted = frozenset(entity_ids) if entity_ids is not None else None
        client.entities[sub_id] = wanted
        states = self._store.all()
        ids = states.keys() if wanted is None else (e for e in wanted if e in states)
        return {"a": {e: compressed_state(states[e]) for e in sorted(ids)}}

    # --- Lesen und Weiterreichen -------------------------------------------

    def states(self) -> list[dict[str, Any]]:
        return [ha_state(st) for st in self._store.all().values()]

    def state(self, entity_id: str) -> dict[str, Any] | None:
        st = self._store.get(entity_id)
        return ha_state(st) if st else None

    def _broadcast(self, event_type: str, data: dict[str, Any]) -> None:
        if not self.enabled:
            return
        event = {
            "event_type": event_type,
            "data": data,
            "origin": "REMOTE",
            "time_fired": self._now().isoformat(),
            "context": {"id": "", "parent_id": None, "user_id": None},
        }
        for client in list(self.clients.values()):
            for sub_id, wanted in client.events.items():
                if wanted is None or wanted == event_type:
                    client.send({"id": sub_id, "type": "event", "event": event})

    async def on_state_change(self, change: StateChange) -> None:
        if not self.clients:
            return
        self._send_entity_change(change)
        self._broadcast(
            "state_changed",
            {
                "entity_id": change.entity_id,
                "old_state": ha_state(change.old) if change.old else None,
                "new_state": ha_state(change.new),
            },
        )

    def _send_entity_change(self, change: StateChange) -> None:
        if not self.enabled:
            return
        if change.old is None:
            event: dict[str, Any] | None = {"a": {change.entity_id: compressed_state(change.new)}}
        else:
            diff = compressed_diff(change.old, change.new)
            event = {"c": {change.entity_id: diff}} if diff else None
        if event is None:
            return
        for client in list(self.clients.values()):
            for sub_id, wanted in client.entities.items():
                if wanted is None or change.entity_id in wanted:
                    client.send({"id": sub_id, "type": "event", "event": event})

    def broadcast_event(self, event_type: str, data: dict[str, Any]) -> None:
        """Ereignis an alle abonnierten Clients, z. B. `haus3d_command` aus HA oder MQTT."""
        self._broadcast(event_type, data)

    def on_mqtt(self, topic: str, payload: str, retain: bool) -> None:
        if not self.enabled or not self.clients:
            return
        for client in list(self.clients.values()):
            for sub_id, filt in client.mqtt.items():
                if aiomqtt.Topic(topic).matches(filt):
                    client.send(
                        {
                            "id": sub_id,
                            "type": "event",
                            "event": {
                                "topic": topic,
                                "payload": payload,
                                "qos": 0,
                                "retain": retain,
                            },
                        }
                    )

    # --- Schreiben ----------------------------------------------------------

    def _rate_check(self) -> None:
        now = self._mono()
        while self._recent and now - self._recent[0] > 60:
            self._recent.popleft()
        if len(self._recent) >= MAX_COMMANDS_PER_MINUTE:
            raise ProxyError("rate_limited", f"mehr als {MAX_COMMANDS_PER_MINUTE} Befehle/min")
        self._recent.append(now)

    def _cooldown_check(self, client: str, subject: str, details: dict[str, Any]) -> None:
        """Mindestabstand je Dienst (`tier1.cooldowns`); abgelehnte Aufrufe werden auditiert."""
        seconds = self._cooldown(subject)
        last = self._last_run.get(subject)
        if not seconds or last is None:
            return
        wait = seconds - (self._mono() - last)
        if wait <= 0:
            return
        self.counters["throttled"] += 1
        self._entry(client, "call_service", subject, {**details, "result": "cooldown"})
        self._audit.record(
            "proxy",
            "proxy_call_service",
            subject,
            {**details, "client": client, "retry_after_s": round(wait)},
            result="rejected_cooldown",
        )
        raise ProxyError(
            "rate_limited", f"{subject}: Cooldown aktiv, erneut möglich in {round(wait)} s"
        )

    def _mark_run(self, subject: str) -> None:
        if self._cooldown(subject):
            self._last_run[subject] = self._mono()

    def _entry(
        self, client: str, kind: str, subject: str, details: dict[str, Any]
    ) -> dict[str, Any]:
        entry = {
            "ts": self._now().isoformat(),
            "client": client,
            "kind": kind,
            "subject": subject,
            **details,
        }
        self.log.appendleft(entry)
        return entry

    async def call_service(
        self,
        client: str,
        domain: str,
        service: str,
        data: dict[str, Any] | None,
        target: dict[str, Any] | None,
    ) -> dict[str, Any]:
        if not self.enabled:
            raise ProxyError("proxy_disabled", "Proxy ist deaktiviert")
        subject = f"{domain}.{service}"
        data = dict(data or {})
        is_mqtt = domain == "mqtt" and service == "publish"
        try:
            if is_mqtt:
                payload = data.get("payload", "")
                action = Action.model_validate(
                    {
                        "type": "mqtt_publish",
                        "topic": str(data.get("topic") or ""),
                        "payload": payload,
                        "retain": bool(data.get("retain", False)),
                    }
                )
            else:
                action = Action.model_validate(
                    {"type": "ha_service", "service": subject, "data": data, "target": target or {}}
                )
        except ValidationError as exc:
            raise ProxyError("invalid_format", str(exc)) from exc
        tier = self._tier(action)
        details: dict[str, Any] = {"tier": tier, "target": target or {}, "data": data}
        if tier >= 2:
            self.counters["blocked"] += 1
            self._entry(client, "call_service", subject, {**details, "result": "blocked"})
            self._audit.record(
                "proxy",
                "proxy_call_service",
                subject,
                {**details, "client": client},
                result="rejected_tier2",
            )
            raise ProxyError(
                "approval_required",
                f"{subject} ist Stufe 2 und braucht eine Freigabe; über den Proxy gesperrt",
            )
        if self._paused():
            raise ProxyError("paused", "Aktionen sind pausiert (Kill-Switch)")
        self._cooldown_check(client, subject, details)
        self._rate_check()
        self.counters["commands"] += 1
        if self._dry_run:
            self._entry(client, "call_service", subject, {**details, "result": "dry_run"})
            self._audit.record(
                "proxy",
                "proxy_call_service",
                subject,
                {**details, "client": client},
                result="dry_run",
            )
            self._mark_run(subject)
            return {"dry_run": True}
        try:
            if is_mqtt:
                if self._mqtt_publish is None:
                    raise ProxyError("not_supported", "MQTT ist nicht konfiguriert")
                payload = data.get("payload", "")
                text = payload if isinstance(payload, str) else json.dumps(payload)
                await self._mqtt_publish(
                    str(data["topic"]),
                    text,
                    retain=bool(data.get("retain", False)),
                    qos=int(data.get("qos", 0) or 0),
                )
                backend = "mqtt"
            else:
                backend, _ = await self._call(domain, service, data or None, target or None)
        except ProxyError:
            raise
        except Exception as exc:
            self.counters["failed"] += 1
            self._entry(
                client, "call_service", subject, {**details, "result": "error", "error": str(exc)}
            )
            self._audit.record(
                "proxy",
                "proxy_call_service",
                subject,
                {**details, "client": client, "error": str(exc)},
                result="error",
            )
            raise ProxyError("home_assistant_error", str(exc)) from exc
        self._mark_run(subject)
        self._entry(
            client, "call_service", subject, {**details, "result": "ok", "backend": backend}
        )
        self._audit.record(
            "proxy",
            "proxy_call_service",
            subject,
            {**details, "client": client, "backend": backend},
        )
        return {"context": {"id": uuid.uuid4().hex, "parent_id": None, "user_id": None}}

    async def fire_event(self, client: str, event_type: str, data: dict[str, Any]) -> None:
        """Nur bridge-interne Modell-Ereignisse (`haus3d_targets`); HA-Events sind gesperrt."""
        if event_type not in INTERNAL_EVENTS:
            self.counters["blocked"] += 1
            self._entry(client, "fire_event", event_type, {"tier": 2, "result": "blocked"})
            raise ProxyError("not_allowed", f"Event {event_type!r} ist über den Proxy gesperrt")
        self._entry(client, "fire_event", event_type, {"tier": 0, "result": "ok"})
        if self._forward is not None:
            await self._forward(BridgeEvent("ha", event_type, data))

    # --- Modell-Einstellungen (Ersatz für HA `frontend/user_data`) --------

    def _read_user_data(self) -> dict[str, Any]:
        try:
            raw = json.loads(self._user_data_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def get_user_data(self, key: str | None) -> Any:
        data = self._read_user_data()
        return data if key is None else data.get(key)

    def set_user_data(self, client: str, key: str, value: Any) -> None:
        if not key or len(key) > 100:
            raise ProxyError("invalid_format", "ungültiger Schlüssel")
        data = self._read_user_data()
        data[key] = value
        text = json.dumps(data, ensure_ascii=False)
        if len(text.encode()) > MAX_USER_DATA_BYTES:
            raise ProxyError("invalid_format", "Einstellungen zu groß")
        tmp = self._user_data_file.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(self._user_data_file)
        self._entry(client, "user_data", key, {"tier": 0, "result": "ok"})
        self._audit.record("proxy", "proxy_user_data", key, {"client": client})

    # --- Status für die UI (read-only) ---------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "dry_run": self._dry_run,
            "paused": self._paused(),
            "clients": [c.info() for c in self.clients.values()],
            "counters": dict(self.counters),
            "log": list(self.log),
            "rate_limit_per_min": MAX_COMMANDS_PER_MINUTE,
        }
