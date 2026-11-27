from __future__ import annotations

import ast
import asyncio
import json
from collections.abc import Iterable, Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from starlette.routing import Mount

import smart_bridge.ui as ui_pkg
from smart_bridge.api import app_factory
from smart_bridge.rules import parse_rules_text
from smart_bridge.ui import UiReader, build_ui_router
from smart_bridge.ui.routes import event_stream

from .mock_server import running_mock
from .test_mcp_server import running_bridge
from .test_rulegraph import BIG

NOW = datetime(2026, 1, 10, 12, tzinfo=UTC)
LAMP = """rules:
- id: lamp
  intent: "Licht an"
  tags: [licht]
  created_by: claude
  triggers: [{type: state, entity_id: binary_sensor.door, to: "on"}]
  actions: [{type: ha_service, service: light.turn_on, target: {entity_id: light.hof}}]
- id: rain
  title: Regen
  alert: {target: zone.hof, severity: warning}
  condition: {numeric_state: {entity_id: sensor.rain, above: 0.1}}
  status: shadow
"""


class Fake:
    def __init__(self) -> None:
        rules = [*parse_rules_text(LAMP)[0], *parse_rules_text(BIG)[0]]
        self.rules = {r.id: r for r in rules}
        self.run_rows: list[dict[str, Any]] = [
            {
                "run_id": "r2",
                "rule_id": "lamp",
                "phase": "actions",
                "result": "ok",
                "started_at": "2026-01-10T11:00:00+00:00",
                "trigger": {"type": "state", "index": 0},
                "condition_trace": {"kind": "rule", "result": True, "detail": "", "children": []},
                "actions": [{"path": "0", "status": "ok"}],
            },
            {
                "run_id": "r1",
                "rule_id": "lamp",
                "phase": "actions",
                "result": "error",
                "started_at": "2026-01-09T11:00:00+00:00",
                "trigger": {},
                "condition_trace": {},
                "actions": [],
            },
        ]
        self.entities: dict[str, dict[str, Any]] = {
            "light.hof": {"name": "Hoflicht", "area": "Hof", "state": "off", "stale": False},
            "sensor.rain": {"name": "Regen", "area": None, "state": "0.0", "stale": False},
        }
        self.state_map = {"sensor.rain": {"state": "0.0", "stale": False}}
        self.alert_list: list[dict[str, Any]] = []

    def reader(self, search: Any = None) -> UiReader:
        def runs(rule_id: str | None, limit: int) -> list[dict[str, Any]]:
            return [r for r in self.run_rows if rule_id in (None, r["rule_id"])][:limit]

        def version_text(rule_id: str, version: int) -> str:
            if version > 2:
                raise LookupError("no such version")
            return f"id: {rule_id}\nv: {version}\n"

        return UiReader(
            rules=lambda: self.rules,
            tier=lambda r: 1 if r.actions else 0,
            entity=lambda e: self.entities.get(e),
            owner=lambda rid: rid.split("__")[0],
            alert_active=lambda rid: rid == "rain",
            runs=runs,
            run_counts=lambda since: [("lamp", "2026-01-10", 2), ("lamp__x", "2026-01-09", 1)],
            versions=lambda rid: [{"version": 1}, {"version": 2}],
            version_text=version_text,
            rule_yaml=lambda rid: f"id: {rid}\n",
            states=lambda: self.state_map,
            alerts=lambda: self.alert_list,
            now=lambda: NOW,
            search=search,
        )


def client(fake: Fake, token: str | None = None, search: Any = None) -> httpx.AsyncClient:
    app = FastAPI()
    app.include_router(build_ui_router(fake.reader(search), token))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def test_rule_list_filters_and_summary() -> None:
    async with client(Fake()) as c:
        rows = {r["id"]: r for r in (await c.get("/ui/api/rules")).json()["rules"]}
        assert set(rows) == {"lamp", "rain", "big"}
        assert rows["lamp"]["tier"] == 1
        assert rows["lamp"]["last_fired"] == "2026-01-10T11:00:00+00:00"
        assert rows["rain"]["alert_active"] is True and rows["rain"]["status"] == "shadow"
        assert rows["lamp"]["areas"] == ["Hof"]

        async def ids(**params: Any) -> list[str]:
            data = (await c.get("/ui/api/rules", params=params)).json()["rules"]
            return [r["id"] for r in data]

        assert await ids(tag="licht") == ["lamp"]
        assert await ids(status="shadow") == ["rain"]
        assert await ids(created_by="claude") == ["lamp"]
        assert await ids(tier=0) == ["rain"]
        assert await ids(area="Hof") == ["big", "lamp"]
        assert await ids(q="regen") == ["rain"]  # Text-Fallback ohne Katalog
        assert (await c.get("/ui/api/rules", params={"tier": 7})).status_code == 422


async def test_semantic_search_ranks_and_falls_back_when_catalog_fails() -> None:
    async def search(q: str, limit: int) -> list[str]:
        return ["rain", "lamp"]

    async def broken(q: str, limit: int) -> list[str]:
        raise RuntimeError("qdrant down")

    async with client(Fake(), search=search) as c:
        data = (await c.get("/ui/api/rules", params={"q": "nass"})).json()
        assert data["semantic"] is True and [r["id"] for r in data["rules"]] == ["rain", "lamp"]
    async with client(Fake(), search=broken) as c:
        data = (await c.get("/ui/api/rules", params={"q": "regen"})).json()
        assert data["semantic"] is False and [r["id"] for r in data["rules"]] == ["rain"]


async def test_detail_graph_runs_versions_and_diff() -> None:
    async with client(Fake()) as c:
        detail = (await c.get("/ui/api/rules/lamp")).json()
        assert detail["yaml"] == "id: lamp\n" and detail["intent"] == "Licht an"
        assert detail["entities"]["trigger"] == ["binary_sensor.door"]
        assert detail["entities"]["action"] == ["light.hof"]

        graph = (await c.get("/ui/api/rules/lamp/graph")).json()
        assert {"nodes", "edges", "layout_hints"} <= set(graph) and "run" not in graph
        assert graph["tier"] == 1 and graph["status"] == "active"

        traced = (await c.get("/ui/api/rules/lamp/graph", params={"run_id": "r2"})).json()
        assert "trigger:0" in traced["run"]["highlight"]["nodes"]
        assert (await c.get("/ui/api/rules/lamp/graph?run_id=nope")).status_code == 404

        runs = (await c.get("/ui/api/rules/lamp/runs", params={"limit": 1})).json()["runs"]
        assert [r["run_id"] for r in runs] == ["r2"]
        assert (await c.get("/ui/api/rules/lamp/versions")).json()["versions"][1]["version"] == 2
        diff = (await c.get("/ui/api/rules/lamp/diff", params={"from": 1, "to": 2})).json()
        assert "-v: 1" in diff["diff"] and "+v: 2" in diff["diff"]
        assert (
            await c.get("/ui/api/rules/lamp/diff", params={"from": 1, "to": 9})
        ).status_code == 404
        for path in ("", "/graph", "/runs", "/versions"):
            assert (await c.get(f"/ui/api/rules/ghost{path}")).status_code == 404


async def test_decision_and_trigger_routes_delegate_and_handle_errors() -> None:
    """`/decision` und `/trigger` sind bewusste Schreib-Ausnahmen (siehe Moduldocstring): sie
    delegieren an `reader.decide_rule`/`reader.trigger_rule` und übersetzen deren Fehler in
    HTTP-Status-Codes (ValueError -> 400, LookupError -> 404)."""
    calls: list[tuple[str, ...]] = []

    async def decide_rule(rule_id: str, decision: str) -> dict[str, Any]:
        calls.append(("decide", rule_id, decision))
        if decision == "rejected":
            raise ValueError("rule is not tier 2")
        return {"rule_id": rule_id, "decision": decision, "status": "active"}

    async def trigger_rule(
        rule_id: str, phase: str | None, instance_id: str | None
    ) -> dict[str, Any]:
        calls.append(("trigger", rule_id, str(phase), str(instance_id)))
        if rule_id == "rain":
            raise LookupError("rule has no actions for phase 'actions'")
        return {
            "rule_id": rule_id,
            "phase": phase or "actions",
            "shadow": False,
            "result": "ok",
            "run_id": "x",
        }

    fake = Fake()
    reader = replace(fake.reader(), decide_rule=decide_rule, trigger_rule=trigger_rule)
    app = FastAPI()
    app.include_router(build_ui_router(reader))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        ok = await c.post("/ui/api/rules/lamp/decision", json={"decision": "approved"})
        assert ok.status_code == 200 and ok.json()["status"] == "active"
        assert (
            await c.post("/ui/api/rules/lamp/decision", json={"decision": "rejected"})
        ).status_code == 400
        assert (
            await c.post("/ui/api/rules/ghost/decision", json={"decision": "approved"})
        ).status_code == 404
        assert (
            await c.post("/ui/api/rules/lamp/decision", json={"decision": "maybe"})
        ).status_code == 422

        trig = await c.post(
            "/ui/api/rules/lamp/trigger", json={"phase": "actions", "instance_id": "lamp"}
        )
        assert trig.status_code == 200 and trig.json()["rule_id"] == "lamp"
        assert (await c.post("/ui/api/rules/rain/trigger", json={})).status_code == 404
        assert (await c.post("/ui/api/rules/ghost/trigger", json={})).status_code == 404

    assert ("decide", "lamp", "approved") in calls
    assert ("trigger", "lamp", "actions", "lamp") in calls


async def test_decision_and_trigger_disabled_without_reader_support() -> None:
    async with client(Fake()) as c:  # Fake.reader() liefert kein decide_rule/trigger_rule
        assert (
            await c.post("/ui/api/rules/lamp/decision", json={"decision": "approved"})
        ).status_code == 404
        assert (await c.post("/ui/api/rules/lamp/trigger", json={})).status_code == 404


async def test_device_view_lists_roles() -> None:
    async with client(Fake()) as c:
        data = (await c.get("/ui/api/entities/light.hof/rules")).json()
        roles = {r["id"]: r["roles"] for r in data["rules"]}
        assert roles == {"lamp": ["action"], "big": ["action"]}
        assert data["entity"]["name"] == "Hoflicht"
        rain = (await c.get("/ui/api/entities/sensor.rain/rules")).json()["rules"]
        assert {r["id"]: r["roles"] for r in rain}["rain"] == ["condition", "trigger"]
        assert (await c.get("/ui/api/entities/sensor.unknown/rules")).status_code == 404
        listing = {e["entity_id"]: e for e in (await c.get("/ui/api/entities")).json()["entities"]}
        assert listing["light.hof"]["rule_count"] == 2 and listing["light.hof"]["state"] == "off"


async def test_overview_groups_heatmap_and_highlights() -> None:
    async with client(Fake()) as c:
        data = (await c.get("/ui/api/overview")).json()
        assert data["groups"]["area"]["Hof"] == ["lamp", "big"]
        assert data["groups"]["tag"]["licht"] == ["lamp"]
        assert data["groups"]["target"]["zone.hof"] == ["rain"]
        assert data["heatmap"]["rules"] == {"lamp": {"2026-01-10": 2, "2026-01-09": 1}}
        assert data["highlight"]["shadow"] == ["rain"] and data["highlight"]["error"] == []


async def test_optional_token_protects_ui_api() -> None:
    async with client(Fake(), token="tok") as c:
        assert (await c.get("/ui/api/rules")).status_code == 401
        assert (
            await c.get("/ui/api/rules", headers={"Authorization": "Bearer x"})
        ).status_code == 401
        assert (
            await c.get("/ui/api/rules", headers={"Authorization": "Bearer tok"})
        ).status_code == 200
        assert (await c.get("/ui/api/rules?token=tok")).status_code == 200  # EventSource


async def test_event_stream_emits_changes_only() -> None:
    fake = Fake()
    frames: list[tuple[str, Any]] = []
    ticks = 0
    async for raw in event_stream(fake.reader(), interval=0, limit=3):
        event, data = raw.strip().split("\n")
        frames.append((event.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
        if event == "event: alerts":
            ticks += 1
            if ticks == 1:  # nach dem ersten Durchlauf ändert sich etwas
                fake.state_map["sensor.rain"] = {"state": "3.0", "stale": False}
                fake.state_map["sensor.ignored"] = {"state": "x", "stale": False}
                fake.run_rows.insert(0, {**fake.run_rows[0], "run_id": "r3"})
                fake.alert_list.append({"id": "a"})
    kinds = [k for k, _ in frames]
    assert kinds == ["hello", "state", "alerts", "state", "run", "alerts"]
    assert frames[1][1] == {"entity_id": "sensor.rain", "state": "0.0", "stale": False}
    assert frames[3][1]["state"] == "3.0"  # sensor.ignored kommt in keiner Regel vor
    assert frames[4][1]["run_id"] == "r3" and frames[4][1]["rule"] == "lamp"
    assert frames[5][1] == [{"id": "a"}]


# --- Read-only mit zwei bewussten Ausnahmen (Freigabe + Testlauf) -------------------------------------

WRITE_EXCEPTIONS = {
    "/ui/api/rules/{rule_id}/decision",
    "/ui/api/rules/{rule_id}/trigger",
    "/ui/api/rules/{rule_id}/enabled",
    "/ui/api/rules/{rule_id}/delete",
}


def iter_routes(routes: Iterable[Any], prefix: str = "") -> Iterator[tuple[str, set[str]]]:
    """Alle (Pfad, Methoden) inkl. eingebundener Router und Mounts."""
    for route in routes:
        if (inner := getattr(route, "original_router", None)) is not None:
            yield from iter_routes(inner.routes, prefix)
        elif isinstance(route, Mount):
            yield from iter_routes(route.routes, prefix + route.path)
        elif getattr(route, "methods", None) is None:  # WebSocket/Mount ohne Methoden
            yield prefix + route.path, {"WEBSOCKET"}
        else:
            yield prefix + route.path, set(route.methods)


def ui_routes(app: FastAPI) -> list[tuple[str, set[str]]]:
    return [(p, m) for p, m in iter_routes(app.routes) if p == "/ui" or p.startswith("/ui/")]


def test_all_ui_routes_are_get_or_head_only_except_decision_and_trigger() -> None:
    app = FastAPI()
    app.include_router(build_ui_router(Fake().reader()))
    routes = ui_routes(app)
    assert len(routes) >= 8
    for path, methods in routes:
        if path in WRITE_EXCEPTIONS:
            assert methods == {"POST"}, (path, methods)
        else:
            assert methods <= {"GET", "HEAD"}, (path, methods)
    assert {p for p, _ in routes} >= WRITE_EXCEPTIONS


async def test_real_app_ui_routes_read_only_and_working(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "config"
    (config / "rules").mkdir(parents=True)
    (config / "rules" / "r.yaml").write_text(
        "rules:\n- id: regen_alert\n  intent: Warne\n  alert: {target: zone.hof, severity: warning}\n"
        "  condition: {numeric_state: {entity_id: sensor.regen_rate, above: 0.1}}\n"
    )
    for k, v in {"CONFIG_DIR": str(config), "DATA_DIR": str(tmp_path / "data")}.items():
        monkeypatch.setenv(k, v)
    (tmp_path / "data").mkdir()
    for var in ("HA_URL", "HA_MCP_URL", "MQTT_HOST", "QDRANT_URL", "MCP_SERVER_ENABLED"):
        monkeypatch.delenv(var, raising=False)
    app = app_factory()
    assert ui_routes(app)
    for path, methods in ui_routes(app):
        if path in WRITE_EXCEPTIONS:
            assert methods == {"POST"}, (path, methods)
        else:
            assert methods <= {"GET", "HEAD"}, (path, methods)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        for method in ("post", "put", "patch", "delete"):
            r = await getattr(c, method)("/ui/api/rules")
            assert r.status_code == 405, method
        assert (await c.get("/ui/api/overview")).status_code == 200
        # regen_alert ist Stufe 0 (kein lock/cover/...): weder Freigabe noch Testlauf sinnvoll,
        # aber die Endpunkte existieren und reagieren korrekt auf unbekannte Regeln.
        assert (
            await c.post("/ui/api/rules/ghost/decision", json={"decision": "approved"})
        ).status_code == 404
        assert (await c.post("/ui/api/rules/ghost/trigger", json={})).status_code == 404


def test_ui_package_has_no_write_path_imports() -> None:
    forbidden = ("executor", "mcp_server", "approvals", "authoring", "adapters")
    for path in Path(ui_pkg.__file__).parent.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names = []
            if isinstance(node, ast.ImportFrom):
                names = [f"{'.' * node.level}{node.module or ''}"]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            for name in names:
                assert not any(part in forbidden for part in name.strip(".").split(".")), (
                    path.name,
                    name,
                )


async def test_graph_endpoint_against_running_bridge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running_bridge(tmp_path, monkeypatch) as (url, _), httpx.AsyncClient() as c:
        async with asyncio.timeout(10):  # Engine-Start abwarten
            while not (await c.get(f"{url}/ui/api/rules")).json()["rules"]:
                await asyncio.sleep(0.1)
        rows = (await c.get(f"{url}/ui/api/rules")).json()["rules"]
        assert [(r["id"], r["tier"], r["status"]) for r in rows] == [("regen_alert", 0, "active")]
        graph = (await c.get(f"{url}/ui/api/rules/regen_alert/graph")).json()
        nodes = {n["id"]: n for n in graph["nodes"]}
        assert nodes["alert"]["data"]["target"] == "zone.hof"
        assert nodes["entity:sensor.regen_rate"]["data"]["state"] == "0.0"  # Live-Zustand
        assert (await c.get(f"{url}/ui/api/rules/regen_alert")).json()["yaml"].startswith("rules:")
        assert (await c.post(f"{url}/ui/api/rules")).status_code == 405


LOCK_UI_RULE = """rules:
- id: lock_door
  intent: "Verriegle nachts"
  triggers: [{type: state, entity_id: sensor.regen_rate, to: "9"}]
  actions: [{type: ha_service, service: lock.lock, target: {entity_id: lock.nuki_haustuer}}]
"""


async def test_ui_decision_and_trigger_against_running_bridge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-end für den vom Anwender gewünschten Ablauf: Stufe-2-Regel startet als
    Schattenregel; ein Testlauf feuert dort nur als Schattenlauf (keine echte
    Zustandsänderung); nach Freigabe per UI-Route feuert derselbe Testlauf wirklich."""
    rules = tmp_path / "config" / "rules"
    rules.mkdir(parents=True)
    (rules / "r.yaml").write_text(LOCK_UI_RULE)
    async with running_mock("tok") as mock:
        monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
        monkeypatch.setenv("CONFIG_DIR", str(tmp_path / "config"))
        monkeypatch.setenv("HA_URL", mock.ws_url)
        monkeypatch.setenv("HA_TOKEN", "tok")
        monkeypatch.setenv("HA_MCP_URL", mock.mcp_url)
        monkeypatch.delenv("MQTT_HOST", raising=False)
        app = app_factory()
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c,
        ):
            async with asyncio.timeout(10):  # Engine-Start abwarten
                rows: list[dict[str, Any]] = []
                while not rows:
                    rows = (await c.get("/ui/api/rules")).json()["rules"]
                    await asyncio.sleep(0.05)
            assert [(r["id"], r["tier"], r["status"]) for r in rows] == [("lock_door", 2, "shadow")]

            # Testlauf während Schatten-Status: nur Schattenlauf, kein echter Service-Call.
            trig = await c.post("/ui/api/rules/lock_door/trigger", json={})
            assert trig.status_code == 200
            assert trig.json()["shadow"] is True
            await asyncio.sleep(0.1)
            assert mock.ha.entities["lock.nuki_haustuer"]["state"] == "unlocked"
            assert (await c.post("/ui/api/rules/ghost/trigger", json={})).status_code == 404

            # Freigabe per UI-Route (entspricht `bridge approve`, Audit-Actor "ui").
            dec = await c.post("/ui/api/rules/lock_door/decision", json={"decision": "approved"})
            assert dec.status_code == 200
            assert dec.json() == {
                "rule_id": "lock_door",
                "decision": "approved",
                "status": "active",
            }
            rows = (await c.get("/ui/api/rules")).json()["rules"]
            assert [(r["id"], r["status"]) for r in rows] == [("lock_door", "active")]
            assert (
                await c.post("/ui/api/rules/ghost/decision", json={"decision": "approved"})
            ).status_code == 404

            # Nach Freigabe feuert derselbe Testlauf wirklich (echte Zustandsänderung).
            trig2 = await c.post("/ui/api/rules/lock_door/trigger", json={})
            assert trig2.status_code == 200
            assert trig2.json()["shadow"] is False
            async with asyncio.timeout(5):
                while mock.ha.entities["lock.nuki_haustuer"]["state"] != "locked":
                    await asyncio.sleep(0.02)


async def test_enable_delete_conditions_and_config_routes() -> None:
    calls: list[tuple[str, ...]] = []

    async def set_enabled(rule_id: str, enabled: bool) -> dict[str, Any]:
        calls.append(("enabled", rule_id, str(enabled)))
        if rule_id == "rain":
            raise ValueError("rule is locked")
        return {"rule_id": rule_id, "status": "active" if enabled else "disabled"}

    async def delete_rule(rule_id: str) -> dict[str, Any]:
        calls.append(("delete", rule_id))
        return {"rule_id": rule_id, "deleted": True, "restorable": True}

    def explain(rule_id: str) -> list[dict[str, Any]]:
        trace = {"kind": "state", "result": False, "detail": "x='off' in ['on']", "children": []}
        return [{"instance_id": rule_id, "trace": trace}]

    reader = replace(
        Fake().reader(),
        set_enabled=set_enabled,
        delete_rule=delete_rule,
        explain=explain,
        ha_url="http://ha.local:8123",
    )
    app = FastAPI()
    app.include_router(build_ui_router(reader))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        off = await c.post("/ui/api/rules/lamp/enabled", json={"enabled": False})
        assert off.status_code == 200 and off.json()["status"] == "disabled"
        assert (
            await c.post("/ui/api/rules/rain/enabled", json={"enabled": True})
        ).status_code == 400
        assert (
            await c.post("/ui/api/rules/ghost/enabled", json={"enabled": True})
        ).status_code == 404
        assert (await c.post("/ui/api/rules/lamp/delete")).json()["deleted"] is True
        assert (await c.post("/ui/api/rules/ghost/delete")).status_code == 404
        cond = (await c.get("/ui/api/rules/rain/conditions")).json()
        assert cond["has_conditions"] is True
        assert cond["instances"][0]["trace"]["result"] is False
        assert (await c.get("/ui/api/rules/lamp/conditions")).json()["has_conditions"] is False
        assert (await c.get("/ui/api/config")).json() == {"ha_url": "http://ha.local:8123"}
    assert ("enabled", "lamp", "False") in calls and ("delete", "lamp") in calls

    async with client(Fake()) as c:  # ohne Reader-Support: Schreibrouten aus, Config leer
        assert (
            await c.post("/ui/api/rules/lamp/enabled", json={"enabled": False})
        ).status_code == 404
        assert (await c.post("/ui/api/rules/lamp/delete")).status_code == 404
        assert (await c.get("/ui/api/rules/lamp/conditions")).status_code == 404
        assert (await c.get("/ui/api/config")).json() == {"ha_url": None}


async def test_summary_time_kinds() -> None:
    text = """rules:
- id: abends
  triggers:
  - {type: sun, event: sunset}
  - {type: time, at: "22:00"}
  - {type: interval, every: "00:10:00"}
  actions: [{type: ha_service, service: light.turn_off, target: {entity_id: light.hof}}]
"""
    fake = Fake()
    fake.rules = {r.id: r for r in parse_rules_text(text)[0]} | fake.rules
    async with client(fake) as c:
        rows = {r["id"]: r for r in (await c.get("/ui/api/rules")).json()["rules"]}
    assert rows["abends"]["time_kinds"] == ["sun", "clock", "interval"]
    assert rows["lamp"]["time_kinds"] == []


def test_ha_http_url() -> None:
    from smart_bridge.api import ha_http_url

    assert (
        ha_http_url("ws://homeassistant.local:8123/api/websocket")
        == "http://homeassistant.local:8123"
    )
    assert ha_http_url("wss://ha.example.org/api/websocket") == "https://ha.example.org"
    assert ha_http_url("ws://[::1]:8123/api/websocket") == "http://[::1]:8123"
    assert ha_http_url(None) is None and ha_http_url("ftp://x") is None
