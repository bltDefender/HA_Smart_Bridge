import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from smart_bridge.audit import AuditLog
from smart_bridge.events import BridgeEvent
from smart_bridge.executor import Dispatcher, MqttCommandBackend
from smart_bridge.policy import Policy
from smart_bridge.proxy import ProxyError, ProxyService, build_proxy_router
from smart_bridge.state import StateStore

TOKEN = "geheim"
T0 = datetime(2026, 11, 30, 10, tzinfo=UTC)


class Env:
    def __init__(
        self,
        tmp_path: Path,
        *,
        enabled: bool = True,
        dry_run: bool = False,
        policy: Policy | None = None,
    ) -> None:
        self.store = StateStore()
        self.audit = AuditLog()
        self.calls: list[tuple[str, str, Any, Any]] = []
        self.published: list[tuple[str, str, bool, int]] = []
        self.subs: list[str] = []
        self.unsubs: list[str] = []
        self.forwarded: list[BridgeEvent] = []
        self.paused = False
        self.clock = 1000.0

        async def call(domain: str, service: str, data: Any, target: Any) -> tuple[str, Any]:
            self.calls.append((domain, service, data, target))
            return "mqtt", None

        async def publish(topic: str, payload: str, retain: bool = False, qos: int = 0) -> None:
            self.published.append((topic, payload, retain, qos))

        async def sub(topic: str) -> None:
            self.subs.append(topic)

        async def unsub(topic: str) -> None:
            self.unsubs.append(topic)

        async def forward(event: BridgeEvent) -> None:
            self.forwarded.append(event)

        policy = policy or Policy(mqtt_allowed_topics=("cmnd/*",))
        self.service = ProxyService(
            self.store,
            policy.action_tier,
            call,
            self.audit,
            tmp_path,
            mqtt_publish=publish,
            mqtt_subscribe=sub,
            mqtt_unsubscribe=unsub,
            forward_event=forward,
            paused=lambda: self.paused,
            cooldown=policy.cooldown_for,
            dry_run=dry_run,
            monotonic=lambda: self.clock,
        )
        if enabled:
            self.service.set_enabled(True, "test")
        self.store.subscribe(self.service.on_state_change)

    def app(self) -> TestClient:
        app = FastAPI()
        app.include_router(
            build_proxy_router(
                self.service, TOKEN, {"time_zone": "Europe/Berlin", "latitude": 52.7}
            )
        )
        return TestClient(app)


async def test_tier1_runs_tier2_blocked_and_audited(tmp_path: Path) -> None:
    env = Env(tmp_path)
    res = await env.service.call_service(
        "c1", "light", "turn_on", {"brightness_pct": 40}, {"entity_id": "light.kueche"}
    )
    assert "context" in res
    assert env.calls == [
        ("light", "turn_on", {"brightness_pct": 40}, {"entity_id": "light.kueche"})
    ]
    with pytest.raises(ProxyError) as err:
        await env.service.call_service("c1", "lock", "unlock", {}, {"entity_id": "lock.haus"})
    assert err.value.code == "approval_required"
    assert len(env.calls) == 1
    actions = [(a["action"], a["result"]) for a in env.audit.recent()]
    assert ("proxy_call_service", "ok") in actions
    assert ("proxy_call_service", "rejected_tier2") in actions
    status = env.service.status()
    assert status["counters"] == {"commands": 1, "blocked": 1, "throttled": 0, "failed": 0}
    assert status["log"][0]["result"] == "blocked"


async def test_unknown_service_is_tier2(tmp_path: Path) -> None:
    env = Env(tmp_path)
    with pytest.raises(ProxyError) as err:
        await env.service.call_service(
            "c1", "climate", "set_temperature", {"temperature": 30}, None
        )
    assert err.value.code == "approval_required" and env.calls == []


async def test_paused_dry_run_and_disabled(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.paused = True
    with pytest.raises(ProxyError) as err:
        await env.service.call_service("c", "light", "turn_on", {"entity_id": "light.a"}, None)
    assert err.value.code == "paused"

    (tmp_path / "x").mkdir()
    dry = Env(tmp_path / "x", dry_run=True)
    assert await dry.service.call_service(
        "c", "switch", "turn_on", {"entity_id": "switch.a"}, None
    ) == {"dry_run": True}
    assert dry.calls == []

    env.service.set_enabled(False, "test")
    with pytest.raises(ProxyError) as err:
        await env.service.call_service("c", "light", "turn_on", {"entity_id": "light.a"}, None)
    assert err.value.code == "proxy_disabled"


async def test_enabled_flag_persists(tmp_path: Path) -> None:
    env = Env(tmp_path, enabled=False)
    assert not env.service.enabled
    env.service.set_enabled(True, "ui")
    again = Env(tmp_path, enabled=False)
    assert again.service.enabled


async def test_mqtt_publish_goes_direct_with_topic_policy(tmp_path: Path) -> None:
    env = Env(tmp_path)
    await env.service.call_service(
        "c", "mqtt", "publish", {"topic": "cmnd/jal1/TuyaSend2", "payload": "2,50", "qos": 1}, None
    )
    assert env.published == [("cmnd/jal1/TuyaSend2", "2,50", False, 1)]
    assert env.calls == []
    with pytest.raises(ProxyError) as err:
        await env.service.call_service("c", "mqtt", "publish", {"topic": "zigbee/x"}, None)
    assert err.value.code == "approval_required"


async def test_fire_event_only_internal(tmp_path: Path) -> None:
    env = Env(tmp_path)
    await env.service.fire_event("c", "haus3d_targets", {"targets": []})
    assert env.forwarded == [BridgeEvent("ha", "haus3d_targets", {"targets": []})]
    with pytest.raises(ProxyError):
        await env.service.fire_event("c", "call_service", {})


async def test_rate_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("smart_bridge.proxy.service.MAX_COMMANDS_PER_MINUTE", 2)
    env = Env(tmp_path)
    for _ in range(2):
        await env.service.call_service("c", "light", "toggle", {"entity_id": "light.a"}, None)
    with pytest.raises(ProxyError) as err:
        await env.service.call_service("c", "light", "toggle", {"entity_id": "light.a"}, None)
    assert err.value.code == "rate_limited"


def test_rest_requires_token_and_enabled(tmp_path: Path) -> None:
    env = Env(tmp_path, enabled=False)
    client = env.app()
    assert client.get("/proxy/api/states").status_code == 401
    auth = {"Authorization": f"Bearer {TOKEN}"}
    assert client.get("/proxy/api/states", headers=auth).status_code == 503
    assert client.post("/proxy/control/enabled", json={"enabled": True}).status_code == 401
    assert client.post("/proxy/control/enabled", json={"enabled": True}, headers=auth).json() == {
        "enabled": True
    }
    assert client.get("/proxy/api/states", headers=auth).json() == []
    r = client.post(
        "/proxy/api/services/light/turn_on", json={"entity_id": "light.a"}, headers=auth
    )
    assert r.status_code == 200
    assert env.calls == [("light", "turn_on", None, {"entity_id": "light.a"})]
    r = client.post("/proxy/api/services/lock/unlock", json={"entity_id": "lock.a"}, headers=auth)
    assert r.status_code == 403
    assert client.get("/proxy/control/status", headers=auth).json()["enabled"] is True


def test_websocket_protocol(tmp_path: Path) -> None:
    env = Env(tmp_path)
    client = env.app()
    with client.websocket_connect("/proxy/api/websocket") as ws:
        assert ws.receive_json()["type"] == "auth_required"
        ws.send_json({"type": "auth", "access_token": "falsch"})
        assert ws.receive_json()["type"] == "auth_invalid"

    with client.websocket_connect("/proxy/api/websocket") as ws:
        ws.receive_json()
        ws.send_json({"type": "auth", "access_token": TOKEN})
        assert ws.receive_json()["type"] == "auth_ok"
        ws.send_json({"id": 1, "type": "get_states"})
        assert ws.receive_json() == {"id": 1, "type": "result", "success": True, "result": []}
        ws.send_json({"id": 2, "type": "subscribe_events", "event_type": "state_changed"})
        assert ws.receive_json()["success"] is True
        ws.send_json(
            {
                "id": 3,
                "type": "call_service",
                "domain": "light",
                "service": "turn_off",
                "service_data": {"entity_id": "light.a"},
            }
        )
        assert ws.receive_json()["success"] is True
        ws.send_json(
            {
                "id": 4,
                "type": "call_service",
                "domain": "lock",
                "service": "unlock",
                "service_data": {"entity_id": "lock.a"},
            }
        )
        reply = ws.receive_json()
        assert reply["success"] is False and reply["error"]["code"] == "approval_required"
        ws.send_json({"id": 5, "type": "mqtt/subscribe", "topic": "stat/jal1/#"})
        assert ws.receive_json()["success"] is True
        assert env.subs == ["stat/jal1/#"]
        env.service.on_mqtt("stat/jal1/RESULT", '{"x":1}', False)
        msg = ws.receive_json()
        assert msg["id"] == 5 and msg["event"]["topic"] == "stat/jal1/RESULT"
        ws.send_json(
            {"id": 6, "type": "frontend/set_user_data", "key": "haus3d", "value": {"map": {"a": 1}}}
        )
        assert ws.receive_json()["success"] is True
        ws.send_json({"id": 7, "type": "frontend/get_user_data", "key": "haus3d"})
        assert ws.receive_json()["result"] == {"value": {"map": {"a": 1}}}
        env.service.broadcast_event("state_changed", {"entity_id": "light.a"})
        event = ws.receive_json()
        assert event["id"] == 2 and event["event"]["data"]["entity_id"] == "light.a"
        ws.send_json({"id": 8, "type": "nope"})
        assert ws.receive_json()["error"]["code"] == "unknown_command"
        ws.send_json({"id": 10, "type": "get_config"})
        config = ws.receive_json()["result"]
        assert config["latitude"] == 52.7 and config["time_zone"] == "Europe/Berlin"
        ws.send_json({"id": 9, "type": "ping"})
        assert ws.receive_json() == {"id": 9, "type": "pong"}
    assert env.unsubs == ["stat/jal1/#"]  # Abo endet mit der Verbindung
    assert env.service.clients == {}
    assert json.loads((tmp_path / "proxy_user_data.json").read_text())["haus3d"]["map"] == {"a": 1}


async def test_state_change_broadcast_format(tmp_path: Path) -> None:
    env = Env(tmp_path)
    c = env.service.register("1.2.3.4:5", "test")
    c.events[1] = None
    await env.store.update("light.a", "on", {"friendly_name": "A"}, T0)
    msg = c.queue.get_nowait()
    assert msg is not None
    data = msg["event"]["data"]
    assert msg["event"]["event_type"] == "state_changed"
    assert data["old_state"] is None
    assert data["new_state"]["state"] == "on"
    assert data["new_state"]["attributes"] == {"friendly_name": "A"}
    assert data["new_state"]["last_changed"] == T0.isoformat()


async def test_mqtt_command_backend_and_dispatcher() -> None:
    sent: list[tuple[str, str, bool, int]] = []

    async def publish(topic: str, payload: str, retain: bool = False, qos: int = 0) -> None:
        sent.append((topic, payload, retain, qos))

    backend = MqttCommandBackend(publish, "smart_bridge/ha/call_service")
    d = Dispatcher("mqtt", None, None, backend)
    name, result = await d.call_service(
        "light", "turn_on", {"brightness": 10}, {"entity_id": "light.a"}
    )
    assert name == "mqtt" and result["published"] == "smart_bridge/ha/call_service"
    topic, payload, retain, qos = sent[0]
    body = json.loads(payload)
    assert (topic, retain, qos) == ("smart_bridge/ha/call_service", False, 1)
    assert body["domain"] == "light" and body["service"] == "turn_on"
    assert body["target"] == {"entity_id": "light.a"} and body["data"] == {"brightness": 10}
    assert body["id"] == result["id"]


def test_policy_mqtt_topics_accept_mqtt_wildcards() -> None:
    from smart_bridge.policy import mqtt_filter_matches
    from smart_bridge.rules.models import Action

    assert mqtt_filter_matches("cmnd/Rollladen/4/TuyaSend2", "cmnd/Rollladen/+/TuyaSend2")
    assert not mqtt_filter_matches("cmnd/Rollladen/4/STATUS", "cmnd/Rollladen/+/TuyaSend2")
    assert not mqtt_filter_matches("cmnd/Rollladen/4/x/TuyaSend2", "cmnd/Rollladen/+/TuyaSend2")
    assert mqtt_filter_matches("cmnd/Rollladen/4/STATUS", "cmnd/Rollladen/#")
    assert mqtt_filter_matches("cmnd/Rollladen", "cmnd/Rollladen/#")
    assert not mqtt_filter_matches("cmnd/a/b", "cmnd/#/b")

    policy = Policy(mqtt_allowed_topics=("cmnd/Rollladen/+/TuyaSend2",))

    def tier(topic: str) -> int:
        return policy.action_tier(
            Action.model_validate({"type": "mqtt_publish", "topic": topic, "payload": "2,65"})
        )

    assert tier("cmnd/Rollladen/4/TuyaSend2") == 1
    assert tier("cmnd/Rollladen/4/STATUS") == 2
    assert tier("cmnd/Garage/4/TuyaSend2") == 2
    # Glob-Schreibweise bleibt gültig
    assert (
        Policy(mqtt_allowed_topics=("cmnd/Rollladen/*",)).action_tier(
            Action.model_validate(
                {"type": "mqtt_publish", "topic": "cmnd/Rollladen/4/STATUS", "payload": "10"}
            )
        )
        == 1
    )


# --- Fahrzeug (kia_uvo): Cooldown, Schloss-Schutz, subscribe_entities ---------------------

# Wie die Installation: Hausschlösser Stufe 1, Fahrzeugschloss per tier2.entities gesperrt.
CAR_POLICY = Policy(
    tier1_services=("light.*", "lock.*", "kia_uvo.start_climate", "kia_uvo.force_update"),
    tier2_services=("alarm_control_panel.*", "climate.*", "valve.*"),
    tier2_entities=("lock.ioniq_5*",),
)


async def test_force_update_has_default_cooldown(tmp_path: Path) -> None:
    env = Env(tmp_path, policy=CAR_POLICY)
    dev = {"device_id": "car1"}
    await env.service.call_service("c", "kia_uvo", "force_update", dev, None)
    env.clock += 60
    with pytest.raises(ProxyError) as err:
        await env.service.call_service("c", "kia_uvo", "force_update", dev, None)
    assert err.value.code == "rate_limited" and "840 s" in err.value.message
    assert len(env.calls) == 1
    # Andere Dienste sind nicht betroffen
    await env.service.call_service("c", "kia_uvo", "start_climate", dev, None)
    await env.service.call_service("c", "kia_uvo", "start_climate", dev, None)
    env.clock += 900
    await env.service.call_service("c", "kia_uvo", "force_update", dev, None)
    assert [c[1] for c in env.calls] == [
        "force_update",
        "start_climate",
        "start_climate",
        "force_update",
    ]
    status = env.service.status()
    assert status["counters"]["throttled"] == 1
    assert ("proxy_call_service", "rejected_cooldown") in [
        (a["action"], a["result"]) for a in env.audit.recent()
    ]


async def test_failed_call_does_not_start_cooldown(tmp_path: Path) -> None:
    env = Env(tmp_path, policy=CAR_POLICY)

    async def boom(domain: str, service: str, data: Any, target: Any) -> tuple[str, Any]:
        raise RuntimeError("HA weg")

    env.service._call = boom
    with pytest.raises(ProxyError) as err:
        await env.service.call_service("c", "kia_uvo", "force_update", {}, None)
    assert err.value.code == "home_assistant_error"
    with pytest.raises(ProxyError) as err:
        await env.service.call_service("c", "kia_uvo", "force_update", {}, None)
    assert err.value.code == "home_assistant_error"  # kein Cooldown nach Fehler


async def test_car_lock_stays_tier2_while_house_locks_are_tier1(tmp_path: Path) -> None:
    env = Env(tmp_path, policy=CAR_POLICY)
    await env.service.call_service("c", "lock", "unlock", {}, {"entity_id": "lock.haustuer"})
    with pytest.raises(ProxyError) as err:
        await env.service.call_service(
            "c", "lock", "unlock", {}, {"entity_id": "lock.ioniq_5_door_lock"}
        )
    assert err.value.code == "approval_required"
    assert [c[3] for c in env.calls] == [{"entity_id": "lock.haustuer"}]


def test_policy_cooldowns_load_and_validate(tmp_path: Path) -> None:
    assert Policy().cooldown_for("kia_uvo.force_update") == 900
    assert Policy().cooldown_for("light.turn_on") is None
    path = tmp_path / "policy.yaml"
    path.write_text(
        "tier1:\n  cooldowns:\n    'kia_uvo.*': 60\n    'kia_uvo.force_update': 1800\n",
        encoding="utf-8",
    )
    policy = Policy.load(path)
    assert policy.cooldown_for("kia_uvo.force_update") == 1800  # längster Abstand gilt
    assert policy.cooldown_for("kia_uvo.start_climate") == 60
    path.write_text("tier1:\n  cooldowns:\n    'x.y': -1\n", encoding="utf-8")
    with pytest.raises(ValueError):
        Policy.load(path)
    path.write_text("tier1:\n  cooldowns: [1]\n", encoding="utf-8")
    with pytest.raises(ValueError):
        Policy.load(path)


def test_subscribe_entities_filters_and_sends_diffs(tmp_path: Path) -> None:
    env = Env(tmp_path)
    client = env.app()
    with client.websocket_connect("/proxy/api/websocket") as ws:
        ws.receive_json()
        ws.send_json({"type": "auth", "access_token": TOKEN})
        ws.receive_json()
        ws.portal.call(
            env.store.update,
            "sensor.ioniq_5_ev_battery_level",
            "80",
            {"unit_of_measurement": "%", "x": 1},
            T0,
        )
        ws.portal.call(env.store.update, "light.a", "on", {}, T0)
        ws.send_json(
            {
                "id": 1,
                "type": "subscribe_entities",
                "entity_ids": ["sensor.ioniq_5_ev_battery_level", "binary_sensor.fehlt"],
            }
        )
        assert ws.receive_json() == {"id": 1, "type": "result", "success": True, "result": None}
        start = ws.receive_json()
        assert start["id"] == 1 and start["type"] == "event"
        assert start["event"] == {
            "a": {
                "sensor.ioniq_5_ev_battery_level": {
                    "s": "80",
                    "a": {"unit_of_measurement": "%", "x": 1},
                    "c": "",
                    "lc": T0.timestamp(),
                }
            }
        }
        # Nicht abonnierte Entity: kein Ereignis
        ws.portal.call(env.store.update, "light.a", "off", {}, T0)
        later = T0.replace(minute=5)
        ws.portal.call(
            env.store.update,
            "sensor.ioniq_5_ev_battery_level",
            "81",
            {"unit_of_measurement": "%"},
            later,
        )
        diff = ws.receive_json()
        assert diff == {
            "id": 1,
            "type": "event",
            "event": {
                "c": {
                    "sensor.ioniq_5_ev_battery_level": {
                        "+": {"s": "81", "lc": later.timestamp()},
                        "-": {"a": ["x"]},
                    }
                }
            },
        }
        # Neue Entity im Filter erscheint als `a`
        ws.portal.call(env.store.update, "binary_sensor.fehlt", "on", {}, later)
        assert ws.receive_json()["event"] == {
            "a": {"binary_sensor.fehlt": {"s": "on", "a": {}, "c": "", "lc": later.timestamp()}}
        }
        ws.send_json({"id": 2, "type": "unsubscribe_events", "subscription": 1})
        assert ws.receive_json()["success"] is True
        ws.send_json({"id": 3, "type": "subscribe_entities", "entity_ids": "kaputt"})
        assert ws.receive_json()["error"]["code"] == "invalid_format"
        ws.send_json({"id": 4, "type": "ping"})
        assert ws.receive_json() == {"id": 4, "type": "pong"}  # nach Abmeldung keine Events
    assert env.service.clients == {}
