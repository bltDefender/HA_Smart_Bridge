from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from ruamel.yaml import YAML

from smart_bridge.audit import AuditLog
from smart_bridge.catalog.documents import Registry
from smart_bridge.state import EntityState, StateStore
from smart_bridge.streamfilter import (
    StreamFilter,
    StreamFilterService,
    build_streamfilter_router,
    build_tree,
    classify,
    entity_ids_in,
    render_yaml,
)

T0 = datetime(2026, 11, 30, 10, tzinfo=UTC)


def registry() -> Registry:
    return Registry.from_lists(
        [
            {"entity_id": "cover.rollo_4", "device_id": "d1", "original_device_class": "shutter"},
            {
                "entity_id": "sensor.rollo_4_rssi",
                "device_id": "d1",
                "entity_category": "diagnostic",
            },
            {"entity_id": "light.kueche", "device_id": "d2", "name": "Küche"},
            {"entity_id": "switch.kueche_relay", "device_id": "d2"},
            {"entity_id": "sensor.alt", "device_id": "d2", "disabled_by": "user"},
            {"entity_id": "sensor.goe_power", "device_id": "d3"},
            {"entity_id": "input_boolean.alarm_mode"},
        ],
        [
            {
                "id": "d1",
                "name": "Rollladen 4",
                "manufacturer": "Tuya",
                "model": "TS130F",
                "area_id": "buero",
            },
            {"id": "d2", "name": "Shelly", "name_by_user": "Küchenlicht", "area_id": "kueche"},
            {"id": "d3", "name": "go-e Charger"},
        ],
        [{"area_id": "buero", "name": "Büro"}, {"area_id": "kueche", "name": "Küche"}],
    )


def states() -> dict[str, EntityState]:
    return {
        "cover.rollo_4": EntityState("cover.rollo_4", "open", {}, T0),
        "light.kueche": EntityState("light.kueche", "on", {"friendly_name": "Licht"}, T0),
        "sensor.goe_power": EntityState("sensor.goe_power", "11.2", {"device_class": "power"}, T0),
    }


def test_classify() -> None:
    assert classify("cover", "shutter") == "Rollladen"
    assert classify("cover", "curtain") == "Abdeckung"
    assert classify("switch", "outlet") == "Steckdose"
    assert classify("sensor", "power") == "Leistung"
    assert classify("vacuum", None) == "vacuum"


def test_entity_ids_in_model_config() -> None:
    cfg = {
        "map": {"kueche": ["light.kueche"]},
        "blinds": {"b1": {"topic": "cmnd/x", "stateEntity": "cover.rollo_4"}},
        "saved": "2026-11-26T19:07:37.864Z",
        "version": 2,
    }
    assert entity_ids_in(cfg) == {"light.kueche", "cover.rollo_4"}


def test_tree_groups_by_device_and_marks_inclusion() -> None:
    flt = StreamFilter(devices={"d1": "Rollladen 4"}, entities=["sensor.goe_power"])
    tree = build_tree(
        registry(),
        states(),
        {"sensor.goe_power": 60.0},
        flt,
        {"input_boolean.alarm_mode": "3D-Modell"},
    )
    by = {d["name"]: d for d in tree["devices"]}
    assert list(by) == ["go-e Charger", "Küchenlicht", "Rollladen 4", "Ohne Gerät"]
    rollo = by["Rollladen 4"]
    assert rollo["included"] and rollo["area"] == "Büro" and rollo["kinds"] == ["Rollladen"]
    # Diagnose- und deaktivierte Entities erscheinen nicht
    assert [e["entity_id"] for e in rollo["entities"]] == ["cover.rollo_4"]
    assert [e["entity_id"] for e in by["Küchenlicht"]["entities"]] == [
        "light.kueche",
        "switch.kueche_relay",
    ]
    assert by["Küchenlicht"]["entities"][0]["name"] == "Küche"
    goe = by["go-e Charger"]["entities"][0]
    assert goe["included_direct"] and goe["streamed"] and goe["kind"] == "Leistung"
    assert goe["messages_per_min"] == 60.0
    alarm = by["Ohne Gerät"]["entities"][0]
    assert alarm["required"] == "3D-Modell" and alarm["streamed"]
    assert not by["Küchenlicht"]["entities"][0]["streamed"]
    assert tree["included_entities"] == 3


def test_render_yaml_resolves_devices_and_is_valid() -> None:
    flt = StreamFilter(
        devices={"d2": "Küchenlicht", "gone": "Altes Gerät"},
        entities=["sensor.goe_power", "light.kueche"],
    )
    text = render_yaml(registry(), flt, {"cover.rollo_4": "Regel r1"}, "homeassistant/statestream")
    data = YAML(typ="safe").load(text)["mqtt_statestream"]
    assert data["base_topic"] == "homeassistant/statestream"
    assert data["include"]["entities"] == [
        "light.kueche",
        "switch.kueche_relay",
        "sensor.goe_power",
        "cover.rollo_4",
    ]
    assert "# Gerät: Küchenlicht" in text
    assert "Altes Gerät (Gerät nicht mehr in HA)" not in text  # leeres Gerät: kein Block
    assert "sensor.alt" not in text
    assert data["publish_attributes"] is True
    off = render_yaml(registry(), flt, {}, "ha", attributes=False)
    assert YAML(typ="safe").load(off)["mqtt_statestream"]["publish_attributes"] is False


def test_save_load_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "f.yaml"
    StreamFilter({"d1": "Rollladen 4"}, ["light.b", "light.a", "light.a"]).save(path)
    loaded = StreamFilter.load(path)
    assert loaded.devices == {"d1": "Rollladen 4"}
    assert loaded.entities == ["light.a", "light.b"]
    assert StreamFilter.load(tmp_path / "fehlt.yaml").devices == {}


def test_api_include_remove_and_audit(tmp_path: Path) -> None:
    store = StateStore()
    audit = AuditLog()
    fetches = []

    async def fetch() -> Registry:
        fetches.append(1)
        return registry()

    svc = StreamFilterService(
        tmp_path / "statestream_filter.yaml",
        fetch,
        store,
        dict,
        lambda: {"cover.rollo_4": "Regel r1"},
        audit,
        "homeassistant/statestream",
    )
    app = FastAPI()
    app.include_router(build_streamfilter_router(svc, "tok"))
    client = TestClient(app)
    assert client.get("/admin/api/streamfilter").status_code == 401
    auth = {"Authorization": "Bearer tok"}
    r = client.post(
        "/admin/api/streamfilter/devices", json={"id": "d2", "include": True}, headers=auth
    )
    assert r.json() == {"device_id": "d2", "included": True}
    assert (
        client.post(
            "/admin/api/streamfilter/devices", json={"id": "nix", "include": True}, headers=auth
        ).status_code
        == 400
    )
    client.post(
        "/admin/api/streamfilter/entities",
        json={"id": "sensor.goe_power", "include": True},
        headers=auth,
    )
    ov = client.get("/admin/api/streamfilter", headers=auth).json()
    assert ov["included_entities"] == 4 and ov["required_count"] == 1
    assert "- switch.kueche_relay" in ov["yaml"] and "- cover.rollo_4" in ov["yaml"]
    # Entfernen: Gerät und Entity
    client.post(
        "/admin/api/streamfilter/devices", json={"id": "d2", "include": False}, headers=auth
    )
    client.post(
        "/admin/api/streamfilter/entities",
        json={"id": "sensor.goe_power", "include": False},
        headers=auth,
    )
    again = client.post(
        "/admin/api/streamfilter/entities",
        json={"id": "sensor.goe_power", "include": False},
        headers=auth,
    )
    assert again.status_code == 400
    assert StreamFilter.load(tmp_path / "statestream_filter.yaml") == StreamFilter()
    assert len(fetches) == 1  # Registry 30 s gecacht
    actions = [a["action"] for a in audit.recent()]
    assert actions.count("streamfilter_device") == 2
    assert actions.count("streamfilter_entity") == 2
