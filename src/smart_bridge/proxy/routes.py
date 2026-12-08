"""Proxy-Endpunkte: HA-kompatible API unter `/proxy/api` und Schalter unter `/proxy/control`.

Das 3D-Modell setzt `BRIDGE_URL` auf `http://<bridge>:8080/proxy` und `TOKEN` auf den
`ADMIN_TOKEN`; die Pfade (`/api/states`, `/api/services/…`, `/api/websocket`) bleiben die
der HA-API. Unterstützte WS-Befehle: `auth`, `ping`, `supported_features`, `get_states`,
`get_config`, `subscribe_events`, `subscribe_entities`, `unsubscribe_events`, `call_service`,
`fire_event`,
`mqtt/subscribe`, `frontend/get_user_data`, `frontend/set_user_data`.

Bewusste, auditierte Schreib-Ausnahme (siehe docs/architecture.md): getrennt von `/ui`
(read-only), geschützt durch `ADMIN_TOKEN`.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, WebSocket
from fastapi.websockets import WebSocketDisconnect
from pydantic import BaseModel

from .service import ProxyClient, ProxyError, ProxyService

PREFIX = "/proxy"
HA_VERSION = "smart-bridge-proxy"
AUTH_TIMEOUT = 10.0


def token_ok(expected: str, given: str | None) -> bool:
    return bool(given) and hmac.compare_digest(str(given).encode(), expected.encode())


class EnabledRequest(BaseModel):
    enabled: bool


def _result(msg_id: Any, result: Any = None) -> dict[str, Any]:
    return {"id": msg_id, "type": "result", "success": True, "result": result}


def _error(msg_id: Any, code: str, message: str) -> dict[str, Any]:
    return {
        "id": msg_id,
        "type": "result",
        "success": False,
        "error": {"code": code, "message": message},
    }


async def handle_message(
    service: ProxyService, client: ProxyClient, msg: dict[str, Any], config: dict[str, Any]
) -> dict[str, Any] | None:
    """Ein WS-Kommando → Antwort (oder None, wenn die Antwort schon gesendet wurde)."""
    msg_id, kind = msg.get("id"), msg.get("type")
    try:
        if kind == "ping":
            return {"id": msg_id, "type": "pong"}
        if kind == "supported_features":
            return _result(msg_id)
        if kind == "get_states":
            return _result(msg_id, service.states())
        if kind == "get_config":
            return _result(
                msg_id,
                {
                    "location_name": "smart-bridge",
                    "version": HA_VERSION,
                    "components": ["mqtt"],
                    "state": "RUNNING",
                    **config,
                },
            )
        if kind == "subscribe_events":
            if not isinstance(msg_id, int):
                raise ProxyError("invalid_format", "id fehlt")
            client.events[msg_id] = msg.get("event_type")
            return _result(msg_id)
        if kind == "subscribe_entities":
            if not isinstance(msg_id, int):
                raise ProxyError("invalid_format", "id fehlt")
            raw = msg.get("entity_ids")
            if raw is not None and not (
                isinstance(raw, list) and all(isinstance(e, str) for e in raw)
            ):
                raise ProxyError("invalid_format", "entity_ids muss eine Liste von Strings sein")
            initial = service.subscribe_entities(client, msg_id, raw)
            # Wie HA: erst das Ergebnis, dann das Start-Ereignis mit dem Bestand.
            client.send(_result(msg_id))
            client.send({"id": msg_id, "type": "event", "event": initial})
            return None
        if kind == "unsubscribe_events":
            if await service.unsubscribe(client, int(msg.get("subscription", -1))):
                return _result(msg_id)
            raise ProxyError("not_found", "Abo nicht gefunden")
        if kind == "mqtt/subscribe":
            if not isinstance(msg_id, int):
                raise ProxyError("invalid_format", "id fehlt")
            await service.subscribe_mqtt(client, msg_id, str(msg.get("topic") or ""))
            return _result(msg_id)
        if kind == "call_service":
            result = await service.call_service(
                client.id,
                str(msg.get("domain") or ""),
                str(msg.get("service") or ""),
                msg.get("service_data") or {},
                msg.get("target"),
            )
            return _result(msg_id, result)
        if kind == "fire_event":
            await service.fire_event(
                client.id, str(msg.get("event_type") or ""), msg.get("event_data") or {}
            )
            return _result(msg_id, {"context": {"id": ""}})
        if kind == "frontend/get_user_data":
            return _result(msg_id, {"value": service.get_user_data(msg.get("key"))})
        if kind == "frontend/set_user_data":
            service.set_user_data(client.id, str(msg.get("key") or ""), msg.get("value"))
            return _result(msg_id)
        return _error(msg_id, "unknown_command", f"Befehl {kind!r} wird nicht unterstützt")
    except ProxyError as exc:
        return _error(msg_id, exc.code, exc.message)
    except (TypeError, ValueError) as exc:
        return _error(msg_id, "invalid_format", str(exc))


async def serve_websocket(
    ws: WebSocket, service: ProxyService, token: str, config: dict[str, Any]
) -> None:
    await ws.accept()
    if not service.enabled:
        await ws.send_json({"type": "auth_invalid", "message": "Proxy ist deaktiviert"})
        await ws.close(code=1008)
        return
    await ws.send_json({"type": "auth_required", "ha_version": HA_VERSION})
    try:
        auth = await asyncio.wait_for(ws.receive_json(), AUTH_TIMEOUT)
    except (TimeoutError, WebSocketDisconnect, ValueError):
        with contextlib.suppress(Exception):
            await ws.close(code=1008)
        return
    if not (
        isinstance(auth, dict)
        and auth.get("type") == "auth"
        and token_ok(token, auth.get("access_token"))
    ):
        await ws.send_json({"type": "auth_invalid", "message": "Token ungültig"})
        await ws.close(code=1008)
        return
    await ws.send_json({"type": "auth_ok", "ha_version": HA_VERSION})
    remote = f"{ws.client.host}:{ws.client.port}" if ws.client else "?"
    client = service.register(remote, ws.headers.get("user-agent", ""))

    async def writer() -> None:
        while True:
            item = await client.queue.get()
            if item is None:
                await ws.close(code=1001)
                return
            await ws.send_json(item)

    write_task = asyncio.create_task(writer())
    try:
        while not write_task.done():
            receive = asyncio.create_task(ws.receive_json())
            done, _ = await asyncio.wait({receive, write_task}, return_when=asyncio.FIRST_COMPLETED)
            if receive not in done:
                receive.cancel()
                break
            msg = receive.result()
            client.messages_in += 1
            if not isinstance(msg, dict):
                continue
            reply = await handle_message(service, client, msg, config)
            if reply is not None:
                client.send(reply)
    except (WebSocketDisconnect, RuntimeError, ValueError):
        pass
    finally:
        write_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await write_task
        await service.unregister(client)


def build_proxy_router(service: ProxyService, token: str, config: dict[str, Any]) -> APIRouter:
    """`config`: Felder für `get_config` (time_zone, latitude, longitude)."""

    def guard(request: Request, token_q: str | None = Query(default=None, alias="token")) -> None:
        header = request.headers.get("authorization", "")
        given = header[7:] if header.lower().startswith("bearer ") else token_q
        if not token_ok(token, given):
            raise HTTPException(status_code=401, detail="unauthorized")

    def enabled() -> None:
        if not service.enabled:
            raise HTTPException(status_code=503, detail="Proxy ist deaktiviert")

    router = APIRouter(prefix=PREFIX)
    api = APIRouter(prefix="/api", dependencies=[Depends(guard), Depends(enabled)])

    @api.get("/")
    async def api_root() -> dict[str, str]:
        return {"message": "API running."}

    @api.get("/states")
    async def states() -> list[dict[str, Any]]:
        return service.states()

    @api.get("/states/{entity_id}")
    async def state(entity_id: str) -> dict[str, Any]:
        st = service.state(entity_id)
        if st is None:
            raise HTTPException(status_code=404, detail="Entity not found.")
        return st

    @api.post("/services/{domain}/{service_name}")
    async def call(
        domain: str,
        service_name: str,
        body: Annotated[dict[str, Any] | None, Body()] = None,
    ) -> list[Any]:
        data = dict(body or {})
        target: dict[str, Any] = {
            k: data.pop(k) for k in ("entity_id", "area_id", "device_id") if k in data
        }
        try:
            await service.call_service("rest", domain, service_name, data, target or None)
        except ProxyError as exc:
            status = 403 if exc.code in ("approval_required", "not_allowed") else 400
            if exc.code in ("paused", "rate_limited", "proxy_disabled"):
                status = 503 if exc.code != "rate_limited" else 429
            if exc.code == "home_assistant_error":
                status = 502
            raise HTTPException(status_code=status, detail=exc.message) from exc
        return []

    router.include_router(api)

    @router.websocket("/api/websocket")
    async def websocket(ws: WebSocket) -> None:
        await serve_websocket(ws, service, token, config)

    control = APIRouter(prefix="/control", dependencies=[Depends(guard)])

    @control.get("/status")
    async def status() -> dict[str, Any]:
        return service.status()

    @control.post("/enabled")
    async def set_enabled(body: EnabledRequest) -> dict[str, Any]:
        return service.set_enabled(body.enabled, "ui")

    router.include_router(control)
    return router
