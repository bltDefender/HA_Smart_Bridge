"""Service und Routen für den Statestream-Filter (`/admin/api/streamfilter`, ADMIN_TOKEN).

Schreibt nur `config/statestream_filter.yaml` (Include-Liste) und liefert das daraus erzeugte
HA-YAML. HA selbst wird nicht verändert: den Block übernimmt der Nutzer in die
`configuration.yaml`. Jede Änderung wird auditiert (`actor="ui"`).
"""

from __future__ import annotations

import hmac
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from ..audit import AuditLog
from ..catalog.documents import Registry
from ..state import StateStore
from .core import ENTITY_RE, StreamFilter, build_tree, render_yaml

RegistryFetch = Callable[[], Awaitable[Registry]]
REGISTRY_TTL = 30.0


class StreamFilterError(Exception):
    pass


class StreamFilterService:
    def __init__(
        self,
        path: Path,
        registry: RegistryFetch,
        states: StateStore,
        rates: Callable[[], dict[str, float]],
        required: Callable[[], dict[str, str]],
        audit: AuditLog,
        base_topic: str,
        monotonic: Callable[[], float] = time.monotonic,
        attributes: bool = True,
    ) -> None:
        self._path, self._fetch, self._states = path, registry, states
        self._rates, self._required, self._audit = rates, required, audit
        self._base, self._mono, self._attributes = base_topic, monotonic, attributes
        self._cache: tuple[float, Registry] | None = None

    async def _registry(self, fresh: bool = False) -> Registry:
        now = self._mono()
        if fresh or self._cache is None or now - self._cache[0] > REGISTRY_TTL:
            self._cache = (now, await self._fetch())
        return self._cache[1]

    def _load(self) -> StreamFilter:
        return StreamFilter.load(self._path)

    async def overview(self, fresh: bool = False) -> dict[str, Any]:
        registry = await self._registry(fresh)
        flt, required = self._load(), self._required()
        tree = build_tree(registry, self._states.all(), self._rates(), flt, required)
        return {
            **tree,
            "required_count": len(required),
            "yaml": render_yaml(registry, flt, required, self._base, self._attributes),
        }

    async def set_device(self, device_id: str, include: bool) -> dict[str, Any]:
        registry = await self._registry()
        flt = self._load()
        if include:
            dev = registry.devices.get(device_id)
            if dev is None:
                raise StreamFilterError(f"Gerät {device_id!r} ist in HA unbekannt")
            flt.devices[device_id] = str(dev.get("name_by_user") or dev.get("name") or device_id)
        elif flt.devices.pop(device_id, None) is None:
            raise StreamFilterError("Gerät ist nicht im Filter")
        flt.save(self._path)
        self._audit.record("ui", "streamfilter_device", device_id, {"include": include})
        return {"device_id": device_id, "included": include}

    async def set_entity(self, entity_id: str, include: bool) -> dict[str, Any]:
        if not ENTITY_RE.match(entity_id):
            raise StreamFilterError(f"ungültige Entity-ID {entity_id!r}")
        flt = self._load()
        if include:
            if entity_id not in flt.entities:
                flt.entities.append(entity_id)
        elif entity_id in flt.entities:
            flt.entities.remove(entity_id)
        else:
            raise StreamFilterError("Entity ist nicht direkt im Filter")
        flt.save(self._path)
        self._audit.record("ui", "streamfilter_entity", entity_id, {"include": include})
        return {"entity_id": entity_id, "included": include}


class IncludeRequest(BaseModel):
    id: str = Field(min_length=1, max_length=300)
    include: bool


def build_streamfilter_router(service: StreamFilterService, token: str) -> APIRouter:
    def guard(request: Request, token_q: str | None = Query(default=None, alias="token")) -> None:
        header = request.headers.get("authorization", "")
        given = header[7:] if header.lower().startswith("bearer ") else (token_q or "")
        if not hmac.compare_digest(given.encode(), token.encode()):
            raise HTTPException(status_code=401, detail="unauthorized")

    router = APIRouter(prefix="/admin/api/streamfilter", dependencies=[Depends(guard)])

    @router.get("")
    async def overview(fresh: bool = Query(default=False)) -> dict[str, Any]:
        return await service.overview(fresh)

    @router.post("/devices")
    async def device(body: IncludeRequest) -> dict[str, Any]:
        try:
            return await service.set_device(body.id, body.include)
        except StreamFilterError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/entities")
    async def entity(body: IncludeRequest) -> dict[str, Any]:
        try:
            return await service.set_entity(body.id, body.include)
        except StreamFilterError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return router
