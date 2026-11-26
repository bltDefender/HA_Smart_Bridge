"""Admin-Service: Entities/Geräte/Räume aus HA lesen und Name/Raum direkt zurückschreiben.

Zuordnung gilt als unvollständig (`needs_attention`), wenn kein Raum aufgelöst werden kann.
Das ist das einzige objektive, false-positive-freie Signal: ob ein Name manuell in HA vergeben
wurde, sagt nichts über dessen Klarheit aus (die meisten Integrationen liefern brauchbare
Namen automatisch, ohne dass je jemand `name_by_user` gesetzt hat). `custom_name` wird trotzdem
mitgeliefert, rein informativ für die Admin-Liste. Entities aus `_NO_ROOM_DOMAINS`
(Automationen, Skripte, Update-/Diagnose-Entities, Zeit-/Ortsmetadaten) sowie Entities mit
`entity_category` `diagnostic`/`config` werden ausgeblendet: sie sind technische Zusatzkanäle
eines Geräts (z. B. Signalstärke, Firmware-Version), dessen primäre Entity ohnehin erscheint.
Der Name wird auf Geräte-Ebene gesetzt
(`name_by_user`), da ein Gerät meist mehrere Entities/Kanäle bündelt; Entities ohne Gerät
(z. B. Helper) bekommen den Namen direkt in der Entity-Registry. Räume kommen ausschließlich
aus der bestehenden HA-Area-Registry (keine Neuanlage durch die Bridge).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from ..audit import AuditLog
from ..catalog.documents import Registry
from ..state import StateStore

Command = Callable[[dict[str, Any]], Awaitable[Any]]

# Domains ohne physischen Gerätebezug: haben strukturell nie einen Raum und würden die Liste
# nur mit irrelevanten Einträgen fluten (Automationen, System-/Diagnose-Entities, Zeit/Ort-Meta).
_NO_ROOM_DOMAINS = frozenset(
    {
        "automation",
        "script",
        "scene",
        "update",
        "person",
        "zone",
        "sun",
        "weather",
        "device_tracker",
        "persistent_notification",
        "tag",
        "conversation",
        "stt",
        "tts",
        "image_processing",
        "counter",
        "timer",
        "schedule",
        "calendar",
        "todo",
        "ai_task",
    }
)


class AdminError(Exception):
    pass


def _effective_name(
    ent: dict[str, Any], device: dict[str, Any], friendly: str | None, entity_id: str
) -> str:
    return (
        ent.get("name")
        or device.get("name_by_user")
        or ent.get("original_name")
        or device.get("name")
        or friendly
        or entity_id
    )


@dataclass
class AdminService:
    command: Command
    states: StateStore
    audit: AuditLog

    async def _registry(self) -> Registry:
        entities = await self.command({"type": "config/entity_registry/list"})
        devices = await self.command({"type": "config/device_registry/list"})
        areas = await self.command({"type": "config/area_registry/list"})
        return Registry.from_lists(entities, devices, areas)

    async def areas(self) -> list[dict[str, str]]:
        registry = await self._registry()
        return [
            {"area_id": area_id, "name": name}
            for area_id, name in sorted(registry.areas.items(), key=lambda kv: kv[1])
        ]

    async def list_entities(self, only_needs_attention: bool = False) -> list[dict[str, Any]]:
        registry = await self._registry()
        out: list[dict[str, Any]] = []
        for entity_id, ent in sorted(registry.entities.items()):
            domain = entity_id.split(".", 1)[0]
            if domain in _NO_ROOM_DOMAINS or ent.get("entity_category") in ("diagnostic", "config"):
                continue
            device = registry.devices.get(ent.get("device_id") or "", {})
            area = registry.area_of(entity_id)
            state = self.states.get(entity_id)
            friendly = state.attributes.get("friendly_name") if state else None
            friendly = friendly if isinstance(friendly, str) else None
            needs_attention = area is None
            if only_needs_attention and not needs_attention:
                continue
            maker = " ".join(str(x) for x in (device.get("manufacturer"), device.get("model")) if x)
            out.append(
                {
                    "entity_id": entity_id,
                    "domain": domain,
                    "device_id": ent.get("device_id"),
                    "device_label": maker or None,
                    "current_name": _effective_name(ent, device, friendly, entity_id),
                    "custom_name": bool(ent.get("name") or device.get("name_by_user")),
                    "area_id": device.get("area_id") or ent.get("area_id"),
                    "area_name": area,
                    "state": state.state if state else None,
                    "needs_attention": needs_attention,
                }
            )
        return out

    async def assign(self, entity_id: str, name: str | None, area_id: str | None) -> dict[str, Any]:
        if name is None and area_id is None:
            raise AdminError("name or area_id required")
        registry = await self._registry()
        ent = registry.entities.get(entity_id)
        if ent is None:
            raise AdminError(f"unknown entity {entity_id!r}")
        if area_id is not None and area_id not in registry.areas:
            raise AdminError(f"unknown area_id {area_id!r}")
        device_id = ent.get("device_id")
        payload: dict[str, Any] = {}
        if name is not None:
            cleaned = name.strip()
            if not cleaned:
                raise AdminError("name must not be empty")
            payload["name_by_user" if device_id else "name"] = cleaned
        if area_id is not None:
            payload["area_id"] = area_id
        if device_id:
            await self.command(
                {"type": "config/device_registry/update", "device_id": device_id, **payload}
            )
        else:
            await self.command(
                {"type": "config/entity_registry/update", "entity_id": entity_id, **payload}
            )
        self.audit.record(
            "admin-ui",
            "entity_assign",
            entity_id,
            {"device_id": device_id, "name": name, "area_id": area_id},
        )
        return {"entity_id": entity_id, "device_id": device_id, "name": name, "area_id": area_id}

    async def bulk_assign(
        self, entity_ids: list[str], area_id: str, actor: str = "admin-ui"
    ) -> dict[str, Any]:
        """Setzt denselben Raum für mehrere Entities (Name bleibt unverändert). Holt die
        Registry einmalig statt pro Entity (Performance bei mehreren hundert Zuweisungen) und
        isoliert Fehler pro Entity, damit ein einzelner HA-Fehler nicht die ganze Auswahl stoppt.
        """
        registry = await self._registry()
        if area_id not in registry.areas:
            raise AdminError(f"unknown area_id {area_id!r}")
        updated: list[str] = []
        failed: list[dict[str, str]] = []
        for entity_id in entity_ids:
            ent = registry.entities.get(entity_id)
            if ent is None:
                failed.append({"entity_id": entity_id, "error": f"unknown entity {entity_id!r}"})
                continue
            device_id = ent.get("device_id")
            try:
                if device_id:
                    await self.command(
                        {
                            "type": "config/device_registry/update",
                            "device_id": device_id,
                            "area_id": area_id,
                        }
                    )
                else:
                    await self.command(
                        {
                            "type": "config/entity_registry/update",
                            "entity_id": entity_id,
                            "area_id": area_id,
                        }
                    )
            except Exception as exc:  # HA-Fehler pro Gerät isolieren, Rest weiterlaufen lassen
                failed.append({"entity_id": entity_id, "error": str(exc)})
                continue
            self.audit.record(
                actor, "entity_assign", entity_id, {"device_id": device_id, "area_id": area_id}
            )
            updated.append(entity_id)
        return {"updated": updated, "failed": failed}
