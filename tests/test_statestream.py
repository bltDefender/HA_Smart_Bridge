import asyncio
from datetime import UTC, datetime

from smart_bridge.adapters.statestream import (
    StatestreamSource,
    StreamStats,
    decode_value,
    parse_timestamp,
    parse_topic,
    static_attributes,
)
from smart_bridge.state import StateChange, StateStore


def test_parse_topic_and_discovery_collision() -> None:
    assert parse_topic("homeassistant", "homeassistant/light/kueche/state") == (
        "light.kueche",
        "state",
    )
    assert parse_topic("homeassistant", "homeassistant/light/kueche/brightness") == (
        "light.kueche",
        "brightness",
    )
    # MQTT-Discovery unter demselben Präfix wird ignoriert
    assert parse_topic("homeassistant", "homeassistant/sensor/foo/config") is None
    assert parse_topic("homeassistant", "homeassistant/sensor/node/foo/config") is None
    assert parse_topic("homeassistant", "homeassistant/status") is None
    assert parse_topic("homeassistant", "other/light/kueche/state") is None
    assert parse_topic("ha/stream", "ha/stream/switch/a/state") == ("switch.a", "state")


def test_decode_and_timestamps() -> None:
    assert decode_value("42") == 42
    assert decode_value('"Küche"') == "Küche"
    assert decode_value("on") == "on"
    assert decode_value('{"a": [1]}') == {"a": [1]}
    ts = parse_timestamp("2026-11-30T10:00:00+00:00")
    assert ts == datetime(2026, 11, 30, 10, tzinfo=UTC)
    assert parse_timestamp('"2026-11-30T10:00:00+00:00"') == ts
    assert parse_timestamp("2026-11-30T10:00:00") is None  # naive wird verworfen
    assert parse_timestamp("kaputt") is None


async def _no_sleep(_: float) -> None:
    return None


async def test_initial_sync_then_coalesced_updates() -> None:
    store = StateStore()
    changes: list[StateChange] = []

    async def listener(change: StateChange) -> None:
        changes.append(change)

    store.subscribe(listener)
    src = StatestreamSource("homeassistant", store, sleep=_no_sleep)
    base = "homeassistant/light/kueche"
    await src.on_message(f"{base}/state", "off")
    await src.on_message(f"{base}/friendly_name", '"Küche"')
    await src.on_message(f"{base}/last_changed", "2026-11-30T09:00:00+00:00")
    await src.on_message("homeassistant/sensor/x/config", "{}")
    assert store.get("light.kueche") is None  # vor dem Vollsync wird nur gesammelt
    await src.sync_now()
    st = store.get("light.kueche")
    assert st is not None and st.state == "off" and st.attributes == {"friendly_name": "Küche"}
    assert st.last_changed == datetime(2026, 11, 30, 9, tzinfo=UTC)
    assert src.synced.is_set()
    assert src.stats.ignored == 1

    changes.clear()
    await src.on_message(f"{base}/state", "on")
    await src.on_message(f"{base}/brightness", "128")
    await src.on_message(f"{base}/last_changed", "2026-11-30T10:00:00+00:00")
    await src.flush()
    assert len(changes) == 1  # state + Attribute + Zeitstempel → ein Update
    new = changes[0].new
    assert new.state == "on" and new.attributes["brightness"] == 128
    assert new.last_changed == datetime(2026, 11, 30, 10, tzinfo=UTC)


async def test_settle_task_flushes_automatically() -> None:
    store = StateStore()
    src = StatestreamSource("homeassistant", store, settle=0.0)
    await src.on_message("homeassistant/switch/a/state", "off")
    await src.sync_now()
    await src.on_message("homeassistant/switch/a/state", "on")
    async with asyncio.timeout(2):
        while (st := store.get("switch.a")) is None or st.state != "on":
            await asyncio.sleep(0.01)


async def test_attribute_without_state_waits() -> None:
    store = StateStore()
    src = StatestreamSource("homeassistant", store)
    await src.on_message("homeassistant/switch/a/state", "off")
    await src.sync_now()
    await src.on_message("homeassistant/sensor/neu/unit_of_measurement", '"W"')
    await src.flush()
    assert store.get("sensor.neu") is None
    await src.on_message("homeassistant/sensor/neu/state", "12")
    await src.flush()
    st = store.get("sensor.neu")
    assert st is not None and st.attributes == {"unit_of_measurement": "W"}


async def test_empty_sync_keeps_store_and_disconnect_marks_stale() -> None:
    store = StateStore()
    await store.update("light.a", "on", {}, datetime(2026, 1, 1, tzinfo=UTC))
    src = StatestreamSource("homeassistant", store)
    await src.sync_now()  # kein retained Bestand → nichts löschen
    assert src.synced.is_set()
    assert store.get("light.a") is not None
    src.on_disconnect()
    st = store.get("light.a")
    assert st is not None and st.stale and not src.synced.is_set()


async def test_initial_sync_waits_for_quiet_period() -> None:
    store = StateStore()
    clock = [0.0]

    async def sleep(d: float) -> None:
        clock[0] += d
        await asyncio.sleep(0)

    src = StatestreamSource(
        "homeassistant", store, sync_quiet=1.0, monotonic=lambda: clock[0], sleep=sleep
    )
    await src.on_connect()
    await src.on_message("homeassistant/light/a/state", "on")
    async with asyncio.timeout(2):
        await src.synced.wait()
    assert clock[0] >= 1.0
    st = store.get("light.a")
    assert st is not None and st.state == "on"


def test_stream_stats_rates() -> None:
    clock = [0.0]
    stats = StreamStats(monotonic=lambda: clock[0])
    for i in range(10):
        clock[0] = i * 6.0  # alle 6 s ein Zustand → 10/min
        stats.record("sensor.p", "state", str(i))
        stats.record("sensor.p", "power", None)
    stats.record("light.a", "state", "on")
    clock[0] = 60.0
    snap = stats.snapshot()
    top = snap["entities"][0]
    assert top["entity_id"] == "sensor.p"
    assert top["state_messages"] == 10 and top["messages"] == 20
    assert top["state_per_min"] == 10.0
    assert top["last_state"] == "9"
    assert snap["total_messages"] == 21


async def test_sync_keeps_entities_without_retained_message() -> None:
    """HA veröffentlicht nur Geändertes: fehlende Entities bleiben (stale) statt gelöscht."""
    store = StateStore()
    await store.update("light.selten", "off", {}, datetime(2026, 1, 1, tzinfo=UTC))
    store.mark_all_stale()
    src = StatestreamSource("homeassistant/statestream", store)
    await src.on_message("homeassistant/statestream/light/oft/state", "on")
    await src.sync_now()
    selten, oft = store.get("light.selten"), store.get("light.oft")
    assert selten is not None and selten.stale and selten.state == "off"
    assert oft is not None and not oft.stale and oft.state == "on"


async def test_live_traffic_does_not_delay_initial_sync() -> None:
    store = StateStore()
    clock = [0.0]

    async def sleep(d: float) -> None:
        clock[0] += d
        # Dauerverkehr: in jedem Takt eine nicht-retained Live-Nachricht
        await src.on_message("homeassistant/sensor/p/state", str(clock[0]), retain=False)

    src = StatestreamSource(
        "homeassistant",
        store,
        sync_quiet=1.0,
        sync_timeout=30.0,
        monotonic=lambda: clock[0],
        sleep=sleep,
    )
    await src.on_connect()
    await src.on_message("homeassistant/light/a/state", "on", retain=True)
    async with asyncio.timeout(2):
        await src.synced.wait()
    assert clock[0] < 5.0  # nicht erst nach sync_timeout


def test_static_attributes_extracts_metadata_only() -> None:
    raw = [
        {
            "entity_id": "sensor.pv_power",
            "state": "812",
            "attributes": {"friendly_name": "PV", "unit_of_measurement": "W", "elevation": 3},
        },
        {"entity_id": "sun.sun", "attributes": {"elevation": 12.5}},
        {"kaputt": True},
    ]
    assert static_attributes(raw) == {
        "sensor.pv_power": {"friendly_name": "PV", "unit_of_measurement": "W"}
    }
    assert static_attributes({"nope": 1}) == {}


async def test_without_attributes_ignores_retained_attrs_and_uses_static() -> None:
    store = StateStore()
    src = StatestreamSource("ha", store, attributes=False, sleep=_no_sleep)
    await src.on_message("ha/cover/rollo/state", "open")
    await src.on_message("ha/cover/rollo/current_position", "40")  # veraltet, retained
    await src.on_message("ha/cover/rollo/last_changed", "2026-11-30T09:00:00+00:00")
    assert await src.set_static({"cover.rollo": {"friendly_name": "Rollo"}}) == 0  # vor Sync
    await src.sync_now()
    st = store.get("cover.rollo")
    assert st is not None and st.attributes == {"friendly_name": "Rollo"}
    assert st.last_changed == datetime(2026, 11, 30, 9, tzinfo=UTC)
    assert src.stats.ignored == 1
    # Metadaten-Abgleich: nur geänderte Entities, Zeitpunkt bleibt
    changes: list[StateChange] = []

    async def listener(change: StateChange) -> None:
        changes.append(change)

    store.subscribe(listener)
    meta = {"cover.rollo": {"friendly_name": "Rollo Süd", "device_class": "shutter"}}
    assert await src.set_static(meta) == 1
    assert await src.set_static(meta) == 0
    st = store.get("cover.rollo")
    assert st is not None and st.attributes["friendly_name"] == "Rollo Süd"
    assert st.last_changed == datetime(2026, 11, 30, 9, tzinfo=UTC)
    assert len(changes) == 1
    # Live-Update behält die Metadaten
    await src.on_message("ha/cover/rollo/state", "closed", retain=False)
    await src.flush()
    st = store.get("cover.rollo")
    assert st is not None and st.state == "closed" and st.attributes["device_class"] == "shutter"
