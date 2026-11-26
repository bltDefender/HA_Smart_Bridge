from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from smart_bridge.admin import AdminError, AdminService, build_admin_router
from smart_bridge.audit import AuditLog
from smart_bridge.state import StateStore

NOW = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)

REGISTRY: dict[str, list[dict[str, Any]]] = {
    "entity_registry": [
        {"entity_id": "light.aussen_hof", "device_id": "d1", "area_id": None, "name": None},
        {"entity_id": "lock.nuki_ng", "device_id": "d2", "area_id": None, "name": None},
        {"entity_id": "sensor.temp_bad", "device_id": None, "area_id": "bad", "name": None},
        {"entity_id": "input_boolean.helper", "device_id": None, "area_id": None, "name": None},
        {
            "entity_id": "automation.nachts_verriegeln",
            "device_id": None,
            "area_id": None,
            "name": None,
        },
        {
            "entity_id": "sensor.aussen_hof_signal",
            "device_id": "d1",
            "area_id": None,
            "name": None,
            "entity_category": "diagnostic",
        },
        {
            "entity_id": "button.nuki_restart",
            "device_id": "d2",
            "area_id": None,
            "name": None,
            "entity_category": "config",
        },
    ],
    "device_registry": [
        {
            "id": "d1",
            "name": "zigbee2mqtt_0x123",
            "name_by_user": None,
            "manufacturer": "Hue",
            "model": "Outdoor",
            "area_id": None,
        },
        {
            "id": "d2",
            "name": "Nuki",
            "name_by_user": "Nebengebäudetür",
            "manufacturer": "Nuki",
            "model": "Pro",
            "area_id": "ng",
        },
    ],
    "areas": [{"area_id": "ng", "name": "Nebengebäude"}, {"area_id": "bad", "name": "Bad"}],
}


class FakeCommand:
    def __init__(self) -> None:
        self.registry = {
            "entity_registry": [dict(e) for e in REGISTRY["entity_registry"]],
            "device_registry": [dict(d) for d in REGISTRY["device_registry"]],
        }
        self.areas = [dict(a) for a in REGISTRY["areas"]]
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, payload: dict[str, Any]) -> Any:
        kind = payload["type"]
        if kind == "config/entity_registry/list":
            return self.registry["entity_registry"]
        if kind == "config/device_registry/list":
            return self.registry["device_registry"]
        if kind == "config/area_registry/list":
            return self.areas
        if kind == "config/device_registry/update":
            self.calls.append(payload)
            for d in self.registry["device_registry"]:
                if d["id"] == payload["device_id"]:
                    d.update({k: v for k, v in payload.items() if k not in ("type", "device_id")})
                    return d
            raise KeyError(payload["device_id"])
        if kind == "config/entity_registry/update":
            self.calls.append(payload)
            for e in self.registry["entity_registry"]:
                if e["entity_id"] == payload["entity_id"]:
                    e.update({k: v for k, v in payload.items() if k not in ("type", "entity_id")})
                    return e
            raise KeyError(payload["entity_id"])
        raise AssertionError(f"unexpected command {kind}")


def build() -> tuple[AdminService, FakeCommand, StateStore]:
    command = FakeCommand()
    store = StateStore()
    audit = AuditLog()
    return AdminService(command, store, audit), command, store


async def test_list_entities_flags_missing_area_only() -> None:
    service, _, _ = build()
    entities = {e["entity_id"]: e for e in await service.list_entities()}
    assert entities["lock.nuki_ng"]["needs_attention"] is False
    assert entities["lock.nuki_ng"]["area_name"] == "Nebengebäude"
    assert entities["lock.nuki_ng"]["current_name"] == "Nebengebäudetür"
    assert entities["lock.nuki_ng"]["custom_name"] is True
    assert entities["light.aussen_hof"]["needs_attention"] is True  # kein Raum
    assert entities["sensor.temp_bad"]["needs_attention"] is False  # Raum vorhanden
    assert entities["sensor.temp_bad"]["custom_name"] is False  # informativ, zählt aber nicht


async def test_list_entities_excludes_domains_without_physical_room() -> None:
    service, _, _ = build()
    entities = {e["entity_id"] for e in await service.list_entities()}
    assert "automation.nachts_verriegeln" not in entities


async def test_list_entities_excludes_diagnostic_and_config_entities() -> None:
    service, _, _ = build()
    entities = {e["entity_id"] for e in await service.list_entities()}
    assert "sensor.aussen_hof_signal" not in entities
    assert "button.nuki_restart" not in entities


async def test_list_entities_filters_to_needs_attention_only() -> None:
    service, _, _ = build()
    filtered = await service.list_entities(only_needs_attention=True)
    assert {e["entity_id"] for e in filtered} == {"light.aussen_hof", "input_boolean.helper"}


async def test_assign_writes_device_name_and_area_for_entity_with_device() -> None:
    service, command, _ = build()
    result = await service.assign("light.aussen_hof", "Außenlicht Hof", "ng")
    assert result == {
        "entity_id": "light.aussen_hof",
        "device_id": "d1",
        "name": "Außenlicht Hof",
        "area_id": "ng",
    }
    assert command.calls == [
        {
            "type": "config/device_registry/update",
            "device_id": "d1",
            "name_by_user": "Außenlicht Hof",
            "area_id": "ng",
        }
    ]
    updated = {e["entity_id"]: e for e in await service.list_entities()}
    assert updated["light.aussen_hof"]["needs_attention"] is False
    assert updated["light.aussen_hof"]["current_name"] == "Außenlicht Hof"
    assert updated["light.aussen_hof"]["area_name"] == "Nebengebäude"


async def test_assign_writes_entity_registry_when_no_device() -> None:
    service, command, _ = build()
    await service.assign("input_boolean.helper", "Urlaubsmodus", "bad")
    assert command.calls == [
        {
            "type": "config/entity_registry/update",
            "entity_id": "input_boolean.helper",
            "name": "Urlaubsmodus",
            "area_id": "bad",
        }
    ]


async def test_assign_rejects_unknown_area_and_entity() -> None:
    service, _, _ = build()
    with pytest.raises(AdminError, match="unknown area_id"):
        await service.assign("light.aussen_hof", None, "nope")
    with pytest.raises(AdminError, match="unknown entity"):
        await service.assign("light.nope", "x", None)
    with pytest.raises(AdminError, match="name or area_id required"):
        await service.assign("light.aussen_hof", None, None)
    with pytest.raises(AdminError, match="must not be empty"):
        await service.assign("light.aussen_hof", "   ", None)


async def test_assign_audits_the_change() -> None:
    service, _, _ = build()
    await service.assign("light.aussen_hof", "Außenlicht Hof", "ng")
    rows = service.audit._db.execute("SELECT actor, action, subject FROM audit_log").fetchall()
    assert rows == [("admin-ui", "entity_assign", "light.aussen_hof")]


async def test_bulk_assign_sets_area_for_device_and_entity_only_entities() -> None:
    service, command, _ = build()
    result = await service.bulk_assign(["light.aussen_hof", "input_boolean.helper"], "bad")
    assert result == {"updated": ["light.aussen_hof", "input_boolean.helper"], "failed": []}
    assert command.calls == [
        {"type": "config/device_registry/update", "device_id": "d1", "area_id": "bad"},
        {
            "type": "config/entity_registry/update",
            "entity_id": "input_boolean.helper",
            "area_id": "bad",
        },
    ]
    updated = {e["entity_id"]: e for e in await service.list_entities()}
    assert updated["light.aussen_hof"]["needs_attention"] is False
    assert updated["light.aussen_hof"]["current_name"] == "zigbee2mqtt_0x123"  # Name unveraendert


async def test_bulk_assign_isolates_failures_per_entity() -> None:
    service, _, _ = build()
    result = await service.bulk_assign(["light.aussen_hof", "light.nope"], "bad")
    assert result["updated"] == ["light.aussen_hof"]
    assert result["failed"] == [{"entity_id": "light.nope", "error": "unknown entity 'light.nope'"}]


async def test_bulk_assign_rejects_unknown_area() -> None:
    service, _, _ = build()
    with pytest.raises(AdminError, match="unknown area_id"):
        await service.bulk_assign(["light.aussen_hof"], "nope")


async def test_bulk_assign_audits_each_entity() -> None:
    service, _, _ = build()
    await service.bulk_assign(["light.aussen_hof", "input_boolean.helper"], "bad")
    rows = service.audit._db.execute("SELECT actor, action, subject FROM audit_log").fetchall()
    assert rows == [
        ("admin-ui", "entity_assign", "light.aussen_hof"),
        ("admin-ui", "entity_assign", "input_boolean.helper"),
    ]


# --- Routen: eigener Token, getrennt von /ui --------------------------------------------


def app_with_admin(token: str | None) -> TestClient:
    service, _, _ = build()
    app = FastAPI()
    app.include_router(build_admin_router(service, token))
    return TestClient(app)


def test_routes_require_the_admin_token() -> None:
    client = app_with_admin("s3cr3t")
    assert client.get("/admin/api/entities").status_code == 401
    ok = client.get("/admin/api/entities", headers={"Authorization": "Bearer s3cr3t"})
    assert ok.status_code == 200
    assert len(ok.json()["entities"]) == 4


def test_routes_assign_endpoint_returns_400_on_admin_error() -> None:
    client = app_with_admin(None)
    resp = client.post("/admin/api/entities/light.nope/assign", json={"name": "x"})
    assert resp.status_code == 400
    assert "unknown entity" in resp.json()["detail"]


def test_routes_assign_endpoint_happy_path() -> None:
    client = app_with_admin(None)
    resp = client.post(
        "/admin/api/entities/light.aussen_hof/assign",
        json={"name": "Außenlicht Hof", "area_id": "ng"},
    )
    assert resp.status_code == 200
    assert resp.json() == {
        "entity_id": "light.aussen_hof",
        "device_id": "d1",
        "name": "Außenlicht Hof",
        "area_id": "ng",
    }


def test_routes_bulk_assign_endpoint_happy_path() -> None:
    client = app_with_admin(None)
    resp = client.post(
        "/admin/api/entities/bulk-assign",
        json={"entity_ids": ["light.aussen_hof", "input_boolean.helper"], "area_id": "bad"},
    )
    assert resp.status_code == 200
    assert resp.json() == {
        "updated": ["light.aussen_hof", "input_boolean.helper"],
        "failed": [],
    }


def test_routes_bulk_assign_endpoint_returns_400_on_unknown_area() -> None:
    client = app_with_admin(None)
    resp = client.post(
        "/admin/api/entities/bulk-assign",
        json={"entity_ids": ["light.aussen_hof"], "area_id": "nope"},
    )
    assert resp.status_code == 400
    assert "unknown area_id" in resp.json()["detail"]


def test_routes_areas_endpoint_lists_existing_ha_areas_only() -> None:
    client = app_with_admin(None)
    assert client.get("/admin/api/areas").json() == {
        "areas": [{"area_id": "bad", "name": "Bad"}, {"area_id": "ng", "name": "Nebengebäude"}]
    }
