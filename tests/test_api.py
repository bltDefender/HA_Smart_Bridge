from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from smart_bridge.api import create_app
from smart_bridge.metrics import BridgeMetrics
from smart_bridge.settings import Settings


def _client(checks: dict[str, str]) -> TestClient:
    def make(v: str):  # type: ignore[no-untyped-def]
        async def check() -> str:
            if v == "raise":
                raise RuntimeError
            return v

        return check

    app = create_app(Settings.from_env({}), {k: make(v) for k, v in checks.items()})
    return TestClient(app)


def test_healthz() -> None:
    assert _client({}).get("/healthz").json() == {"status": "ok"}


def test_readyz_ok() -> None:
    assert _client({"ha": "ok", "qdrant": "ok"}).get("/readyz").json()["status"] == "ok"


def test_qdrant_down_is_only_degraded() -> None:
    r = _client({"ha": "ok", "qdrant": "down"}).get("/readyz")
    assert r.status_code == 200 and r.json()["status"] == "degraded"


def test_ha_down_is_503_and_exception_is_down() -> None:
    assert _client({"ha": "down"}).get("/readyz").status_code == 503
    assert _client({"mqtt": "raise"}).get("/readyz").status_code == 503


def test_prometheus_metrics_expose_snapshot_and_counters() -> None:
    metrics = BridgeMetrics()
    metrics.inc("ha_reconnects")
    metrics.set("stale_entities", 3)
    app = create_app(
        Settings.from_env({}),
        metrics=metrics,
        metrics_snapshot=lambda: metrics.set("entities", 8),
    )
    response = TestClient(app).get("/metrics")
    assert response.status_code == 200
    assert "text/plain" in response.headers["content-type"]
    assert "smart_bridge_ha_reconnects_total 1.0" in response.text
    assert "smart_bridge_stale_entities 3.0" in response.text
    assert "smart_bridge_entities 8.0" in response.text


def test_app_factory_without_adapters_serves_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from smart_bridge.api import app_factory

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    for var in ("HA_URL", "HA_TOKEN", "MQTT_HOST"):
        monkeypatch.delenv(var, raising=False)
    with TestClient(app_factory()) as client:
        assert client.get("/api/state").json() == {}
        assert client.get("/readyz").json()["status"] == "ok"
        metrics = client.get("/metrics").text
        assert "smart_bridge_ha_connected 0.0" in metrics
        assert "smart_bridge_entities 0.0" in metrics
        assert "smart_bridge_background_task_failures_total 0.0" in metrics


def test_webhook_trigger_reaches_engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from smart_bridge.api import app_factory

    rules = tmp_path / "config" / "rules"
    rules.mkdir(parents=True)
    (rules / "r.yaml").write_text(
        "rules: [{id: w, triggers: [{type: webhook, webhook_id: abc}], "
        "actions: [{type: notify, message: hi}]}]"
    )
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    for var in ("HA_URL", "HA_TOKEN", "MQTT_HOST"):
        monkeypatch.delenv(var, raising=False)
    with TestClient(app_factory()) as client:
        assert client.post("/api/webhooks/abc").status_code == 202
        assert client.post("/api/webhooks/unknown").status_code == 404


def test_app_factory_statestream_and_proxy_wiring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from smart_bridge.api import app_factory

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path / "config"))
    for var in ("HA_URL", "HA_TOKEN", "HA_MCP_URL", "QDRANT_URL", "MCP_SERVER_ENABLED"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("MQTT_HOST", "127.0.0.1")
    monkeypatch.setenv("MQTT_PORT", "1")
    monkeypatch.setenv("STATE_SOURCE", "mqtt")
    monkeypatch.setenv("EXECUTOR", "mqtt")
    monkeypatch.setenv("ADMIN_TOKEN", "t")
    monkeypatch.setenv("PROXY_ALLOWED_ORIGINS", "http://haus3d.lan:8090")
    client = TestClient(app_factory())  # ohne Lifespan: keine Broker-Verbindung nötig
    streams = client.get("/ui/api/streams").json()
    assert streams["source"] == "mqtt" and streams["base_topic"] == "homeassistant"
    assert streams["synced"] is False and streams["entities"] == []
    proxy = client.get("/ui/api/proxy").json()
    assert proxy["available"] is True and proxy["enabled"] is False
    auth = {"Authorization": "Bearer t"}
    assert client.get("/proxy/api/states", headers=auth).status_code == 503
    assert client.post("/proxy/control/enabled", json={"enabled": True}, headers=auth).json() == {
        "enabled": True
    }
    assert client.get("/proxy/api/states", headers=auth).json() == []
    pre = client.options(
        "/proxy/api/states",
        headers={"Origin": "http://haus3d.lan:8090", "Access-Control-Request-Method": "GET"},
    )
    assert pre.headers["access-control-allow-origin"] == "http://haus3d.lan:8090"


def test_state_source_mqtt_requires_broker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from smart_bridge.api import app_factory

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("MQTT_HOST", raising=False)
    monkeypatch.setenv("STATE_SOURCE", "mqtt")
    with pytest.raises(RuntimeError, match="MQTT_HOST"):
        app_factory()
