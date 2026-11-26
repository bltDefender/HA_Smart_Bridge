"""Admin-API: `/admin/api` ist der einzige Schreibzugriff außerhalb von MCP und Executor.

Eigener Bearer-Token (`ADMIN_TOKEN`), getrennt vom `UI_TOKEN`. Kein Teil von `ui/routes.py`,
damit `/ui/api` strikt read-only bleibt (siehe `docs/architecture.md`).
"""

from __future__ import annotations

import hmac
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from .service import AdminError, AdminService

PREFIX = "/admin/api"


class AssignRequest(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    area_id: str | None = None


class BulkAssignRequest(BaseModel):
    entity_ids: list[str] = Field(min_length=1, max_length=500)
    area_id: str


def build_admin_router(service: AdminService, token: str | None) -> APIRouter:
    def guard(request: Request, token_q: str | None = Query(default=None, alias="token")) -> None:
        if token is None:
            return
        header = request.headers.get("authorization", "")
        given = header[7:] if header.lower().startswith("bearer ") else (token_q or "")
        if not hmac.compare_digest(given.encode(), token.encode()):
            raise HTTPException(status_code=401, detail="unauthorized")

    router = APIRouter(prefix=PREFIX, dependencies=[Depends(guard)])

    @router.get("/areas")
    async def areas() -> dict[str, Any]:
        return {"areas": await service.areas()}

    @router.get("/entities")
    async def entities(needs_attention: bool = Query(default=False)) -> dict[str, Any]:
        return {"entities": await service.list_entities(needs_attention)}

    @router.post("/entities/{entity_id}/assign")
    async def assign(entity_id: str, body: AssignRequest) -> dict[str, Any]:
        try:
            return await service.assign(entity_id, body.name, body.area_id)
        except AdminError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/entities/bulk-assign")
    async def bulk_assign(body: BulkAssignRequest) -> dict[str, Any]:
        try:
            return await service.bulk_assign(body.entity_ids, body.area_id)
        except AdminError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return router
