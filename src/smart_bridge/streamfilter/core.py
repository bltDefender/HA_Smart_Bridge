"""Statestream-Filter: Include-Liste pflegen und als `mqtt_statestream`-YAML für HA ausgeben.

HA filtert den Statestream nur nach `domains`, `entities` und `entity_globs`, nicht nach
Geräten. Ein Gerät im Filter wird deshalb beim Erzeugen in seine Entities aufgelöst (ohne
Diagnose-/Konfig-Entities). Entities, die Bridge-Regeln oder das 3D-Modell lesen, sind immer
enthalten: Fehlen sie im Stream, sieht die Bridge sie nur noch `stale`.

Source of Truth ist `config/statestream_filter.yaml`; die UI ändert sie über `/admin/api`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

from ..catalog.documents import Registry
from ..state import EntityState

ENTITY_RE = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")
SKIP_CATEGORIES = frozenset({"diagnostic", "config"})

# Klassifizierung aus Domain und device_class (HA-Attribut bzw. Registry)
_KINDS: dict[tuple[str, str | None], str] = {
    ("light", None): "Licht",
    ("switch", None): "Schalter",
    ("switch", "outlet"): "Steckdose",
    ("cover", None): "Abdeckung",
    ("cover", "shutter"): "Rollladen",
    ("cover", "blind"): "Jalousie",
    ("cover", "garage"): "Garagentor",
    ("cover", "awning"): "Markise",
    ("cover", "window"): "Fenster",
    ("lock", None): "Schloss",
    ("climate", None): "Heizung/Klima",
    ("fan", None): "Lüfter",
    ("media_player", None): "Medien",
    ("camera", None): "Kamera",
    ("button", None): "Taster",
    ("input_boolean", None): "Helfer (Schalter)",
    ("input_number", None): "Helfer (Zahl)",
    ("input_select", None): "Helfer (Auswahl)",
    ("binary_sensor", None): "Binärsensor",
    ("binary_sensor", "motion"): "Bewegung",
    ("binary_sensor", "occupancy"): "Anwesenheit",
    ("binary_sensor", "presence"): "Anwesenheit",
    ("binary_sensor", "door"): "Tür",
    ("binary_sensor", "window"): "Fenster",
    ("binary_sensor", "opening"): "Öffnung",
    ("binary_sensor", "moisture"): "Wasser",
    ("binary_sensor", "smoke"): "Rauch",
    ("sensor", None): "Sensor",
    ("sensor", "power"): "Leistung",
    ("sensor", "energy"): "Energie",
    ("sensor", "temperature"): "Temperatur",
    ("sensor", "humidity"): "Feuchte",
    ("sensor", "battery"): "Batterie",
    ("sensor", "voltage"): "Spannung",
    ("sensor", "current"): "Strom",
    ("sensor", "illuminance"): "Helligkeit",
    ("sensor", "signal_strength"): "Signal",
    ("sensor", "monetary"): "Preis",
}


def classify(domain: str, device_class: str | None) -> str:
    return _KINDS.get((domain, device_class)) or _KINDS.get((domain, None)) or domain


@dataclass
class StreamFilter:
    """Include-Liste: Geräte (`device_id → Name`) und einzelne Entities."""

    devices: dict[str, str] = field(default_factory=dict)
    entities: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> StreamFilter:
        if not path.is_file():
            return cls()
        raw = YAML(typ="safe").load(path.read_text(encoding="utf-8")) or {}
        inc = raw.get("include") or {}
        devices = inc.get("devices") or {}
        entities = inc.get("entities") or []
        if not isinstance(devices, dict) or not isinstance(entities, list):
            raise ValueError("statestream_filter.yaml: include.devices/entities ungültig")
        return cls({str(k): str(v) for k, v in devices.items()}, [str(e) for e in entities])

    def save(self, path: Path) -> None:
        yaml = YAML()
        yaml.default_flow_style = False
        data = {
            "include": {
                "devices": dict(sorted(self.devices.items(), key=lambda kv: kv[1].lower())),
                "entities": sorted(set(self.entities)),
            }
        }
        tmp = path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            fh.write(
                "# Statestream-Filter der smart-bridge (UI: Tab „Filter“). Geräte werden beim\n"
                "# Erzeugen des HA-YAML in ihre Entities aufgelöst.\n"
            )
            yaml.dump(data, fh)
        tmp.replace(path)


def device_entities(registry: Registry, device_id: str) -> list[str]:
    """Primäre Entities eines Geräts (ohne Diagnose/Konfig, ohne deaktivierte)."""
    return sorted(
        eid
        for eid, ent in registry.entities.items()
        if ent.get("device_id") == device_id
        and ent.get("entity_category") not in SKIP_CATEGORIES
        and not ent.get("disabled_by")
    )


def entity_ids_in(value: Any) -> set[str]:
    """Alle Entity-IDs in einer beliebigen Struktur (z. B. 3D-Modell-Einrichtung)."""
    found: set[str] = set()
    if isinstance(value, str):
        if ENTITY_RE.match(value):
            found.add(value)
    elif isinstance(value, Mapping):
        for item in value.values():
            found |= entity_ids_in(item)
    elif isinstance(value, list | tuple | set):
        for item in value:
            found |= entity_ids_in(item)
    return found


def _device_name(dev: Mapping[str, Any]) -> str:
    return str(dev.get("name_by_user") or dev.get("name") or dev.get("id") or "?")


def _entity_name(ent: Mapping[str, Any], st: EntityState | None, entity_id: str) -> str:
    friendly = st.attributes.get("friendly_name") if st else None
    return str(ent.get("name") or friendly or ent.get("original_name") or entity_id)


def build_tree(
    registry: Registry,
    states: Mapping[str, EntityState],
    rates: Mapping[str, float],
    flt: StreamFilter,
    required: Mapping[str, str],
) -> dict[str, Any]:
    """Geräte-Baum für die UI. `required`: entity_id → Grund (Regel/3D-Modell)."""
    included = resolve(registry, flt, required)
    groups: dict[str, dict[str, Any]] = {}
    known = set(registry.entities) | set(states)
    for eid in sorted(known):
        ent = registry.entities.get(eid, {})
        if ent.get("entity_category") in SKIP_CATEGORIES or ent.get("disabled_by"):
            continue
        st = states.get(eid)
        domain = eid.split(".", 1)[0]
        dclass = (st.attributes.get("device_class") if st else None) or ent.get(
            "original_device_class"
        )
        dev_id = ent.get("device_id") or ""
        group = groups.get(dev_id)
        if group is None:
            dev = registry.devices.get(dev_id, {})
            group = groups[dev_id] = {
                "device_id": dev_id or None,
                "name": _device_name(dev) if dev_id else "Ohne Gerät",
                "manufacturer": dev.get("manufacturer"),
                "model": dev.get("model"),
                "area": registry.areas.get(dev.get("area_id") or "") if dev_id else None,
                "included": bool(dev_id) and dev_id in flt.devices,
                "entities": [],
            }
        group["entities"].append(
            {
                "entity_id": eid,
                "name": _entity_name(ent, st, eid),
                "domain": domain,
                "device_class": dclass if isinstance(dclass, str) else None,
                "kind": classify(domain, dclass if isinstance(dclass, str) else None),
                "state": st.state if st else None,
                "stale": st.stale if st else None,
                "messages_per_min": rates.get(eid, 0.0),
                "included_direct": eid in flt.entities,
                "required": required.get(eid),
                "streamed": eid in included,
            }
        )
    devices = []
    for g in groups.values():
        ents = g["entities"]
        g["kinds"] = sorted({e["kind"] for e in ents})
        g["entity_count"] = len(ents)
        g["streamed_count"] = sum(e["streamed"] for e in ents)
        g["messages_per_min"] = round(sum(e["messages_per_min"] for e in ents), 2)
        devices.append(g)
    devices.sort(key=lambda g: (g["device_id"] is None, str(g["name"]).lower()))
    return {
        "devices": devices,
        "included_entities": len(included),
        "total_entities": sum(g["entity_count"] for g in devices),
    }


def resolve(registry: Registry, flt: StreamFilter, required: Mapping[str, str]) -> set[str]:
    """Alle Entities, die der Stream liefern soll (Geräte aufgelöst + Einzel + Pflicht)."""
    out = set(flt.entities) | set(required)
    for dev_id in flt.devices:
        out |= set(device_entities(registry, dev_id))
    return out


def render_yaml(
    registry: Registry,
    flt: StreamFilter,
    required: Mapping[str, str],
    base_topic: str,
    attributes: bool = True,
) -> str:
    """`mqtt_statestream`-Block für die HA-`configuration.yaml`, gruppiert mit Kommentaren.

    `attributes` folgt `STATESTREAM_ATTRIBUTES` der Bridge, damit der Block zu ihr passt.
    """
    lines = [
        "mqtt_statestream:",
        f"  base_topic: {base_topic}",
        f"  publish_attributes: {'true' if attributes else 'false'}",
        "  publish_timestamps: true",
        "  include:",
        "    entities:",
    ]
    done: set[str] = set()

    def block(title: str, ids: Iterable[str]) -> None:
        todo = [e for e in sorted(set(ids)) if e not in done]
        if not todo:
            return
        lines.append(f"      # {title}")
        lines.extend(f"      - {e}" for e in todo)
        done.update(todo)

    for dev_id, name in sorted(flt.devices.items(), key=lambda kv: kv[1].lower()):
        dev = registry.devices.get(dev_id)
        label = _device_name(dev) if dev else f"{name} (Gerät nicht mehr in HA)"
        block(f"Gerät: {label}", device_entities(registry, dev_id))
    block("Einzeln ausgewählt", flt.entities)
    block("Von der Bridge benötigt (Regeln/3D-Modell)", required)
    if not done:
        lines.append("      []  # noch nichts ausgewählt")
    return "\n".join(lines) + "\n"
