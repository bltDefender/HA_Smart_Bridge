# MQTT-Betrieb: Statestream, Befehls-Topic, Modell-Proxy

Mit `STATE_SOURCE=mqtt` und `EXECUTOR=mqtt` spricht die Bridge mit Home Assistant nur noch über
den MQTT-Broker. Der HA-WebSocket ist optional und liefert dann nur noch Registry-Daten
(Katalog, Admin-Modus) und `haus3d_*`-Events.

```mermaid
flowchart LR
    HA[Home Assistant] -- mqtt_statestream --> B[(Broker)]
    B -- "homeassistant/+/+/+" --> BR[Bridge: StateStore]
    BR -- "smart_bridge/ha/call_service" --> B
    B -- Blueprint-Automation --> HA
    M[3D-Modell] <-- "/proxy (HA-API, ADMIN_TOKEN)" --> BR
```

## 1. Statestream (HA → Bridge)

In HA (`configuration.yaml`):

```yaml
mqtt_statestream:
  base_topic: homeassistant
  publish_attributes: true
  publish_timestamps: true
```

In der Bridge: `STATE_SOURCE=mqtt`, `STATESTREAM_BASE_TOPIC` = genau das `base_topic` aus HA.
Prüfen, wo die Zustände wirklich landen: Im Tab **Streams** muss „Entities“ > 0 sein. Zählt nur
„ignoriert“ hoch, stimmt der Präfix nicht. In dieser Installation ist es
`homeassistant/statestream` (Topics `homeassistant/statestream/<domain>/<object_id>/state`).

- Topics: `<base>/<domain>/<object_id>/state`, `…/last_changed`, `…/last_updated`, `…/<attribut>`
  (Attribute JSON-kodiert). Die Bridge abonniert `<base>/+/+/+`.
- Alle Nachrichten sind retained. Nach dem (Re-)Connect liefert der Broker den Bestand. Sobald
  1,5 s lang nichts Neues kam (höchstens 30 s), ersetzt die Bridge den Zustand
  (Vollsync, `/readyz` → `ha: ok`).
- Ein Zustandswechsel kommt als mehrere Nachrichten. Die Bridge sammelt sie 150 ms und schreibt
  sie dann als ein Update.
- Verbindungsverlust: alle Entities werden `stale`, wie beim WebSocket.
- **Ohne Attribute** (`publish_attributes: false` in HA, `STATESTREAM_ATTRIBUTES=false` in der
  Bridge): Die Bridge ignoriert alle Attribut-Topics. Der Broker liefert sonst die zuletzt
  gesendeten Werte retained aus, die nie mehr aktualisiert werden (z. B. Sonnenhöhe). Statische
  Metadaten (`friendly_name`, `unit_of_measurement`, `device_class`, `state_class`, `icon`,
  `options`) holt sie beim Start und alle 15 min per HA-WebSocket (`get_states`, nur diese
  Schlüssel; Zustände kommen weiter nur per MQTT). Dynamische Attribute fehlen dann: Regeln
  nutzen statt `state_attr('sun.sun', …)` die Sensoren `sensor.sun_solar_elevation` und
  `sensor.sun_next_*`. Im 3D-Modell bewegen sich Jalousien, deren Position über eine `cover.*`-
  Entity zugeordnet ist (`current_position`), nicht mehr; Tasmota-Status per MQTT geht weiter.
  Ebenso fehlen die Warnungen (`sensor.haus3d_alerts`, Attribut `alerts`).
- **Präfix `homeassistant`:** Diesen Präfix nutzt auch MQTT-Discovery. Discovery-Topics
  (`…/config`, 5-stufige Topics) werden ignoriert und im Tab „Streams“ als „ignoriert“ gezählt.
  Ein Attribut namens `config` geht dadurch verloren. Sauberer ist ein eigener Präfix, z. B.
  `base_topic: ha_state` und `STATESTREAM_BASE_TOPIC=ha_state`. Dann muss die HA-Discovery
  auch die Statestream-Nachrichten nicht mehr mitlesen.
- Hohe Last: Ein ungefilterter Stream mit Attributen erzeugt viele Nachrichten. Der Tab
  **Streams** (`#/streams`) zeigt je Entity Zustände/min und Nachrichten/min. Unnötige Sensoren
  lassen sich in HA per `include`/`exclude` aus `mqtt_statestream` nehmen.

### Filter (Tab „Filter“)

Der ungefilterte Stream ist groß (viele Attribut-Nachrichten je Zustand). Im Tab **Filter**
(`#/filter`, Admin-Token) stellt man eine **Include-Liste** zusammen:

- Geräte aus der HA-Registry, aufklappbar mit ihren Entities. Diagnose-, Konfig- und
  deaktivierte Entities sind ausgeblendet. Dazu Raum, Hersteller/Modell, Nachrichten pro Minute
  und eine Klassifizierung aus Domain und `device_class`, z. B. Licht, Schalter, Steckdose,
  Rollladen, Leistung, Temperatur.
- „Gerät aufnehmen“ / „Aufnehmen“ je Gerät bzw. Entity. Was schon im Filter steht, zeigt
  „Vom Filter löschen“.
- Entities, die Bridge-Regeln lesen oder schalten oder die in der 3D-Modell-Einrichtung
  zugeordnet sind, kommen **automatisch** dazu. Fehlen sie im Stream, sieht die Bridge sie nur
  noch `stale`.
- Rechts steht der fertige `mqtt_statestream`-Block. HA filtert nur nach Entities, Domains und
  Globs, nicht nach Geräten, deshalb sind Geräte darin in ihre Entities aufgelöst. Den Block in
  die `configuration.yaml` übernehmen und HA neu starten. Ein neues Gerät eines schon
  aufgenommenen Geräts landet erst nach erneutem Kopieren im HA-Filter.

Die Geräteliste kommt aus der HA-Registry (WebSocket), nicht aus dem Stream. Geräte außerhalb
des Filters bleiben also sichtbar („nicht im Filter“), neue Geräte erscheinen automatisch
(Registry 30 s gecacht, „Registry neu laden“ holt sie sofort). `publish_attributes` im Block
folgt `STATESTREAM_ATTRIBUTES`.

Gespeichert wird in `config/statestream_filter.yaml` (Source of Truth, auditiert mit
`actor="ui"`). API: `GET /admin/api/streamfilter`, `POST …/devices` und `…/entities` mit
`{"id", "include"}`.

## 2. Befehle (Bridge → HA)

`EXECUTOR=mqtt`: Regelaktionen vom Typ `ha_service`/`notify` gehen als JSON auf
`MQTT_COMMAND_TOPIC` (Standard `smart_bridge/ha/call_service`, QoS 1, nicht retained):

```json
{"id": "…", "domain": "light", "service": "turn_on",
 "target": {"entity_id": "light.kueche"}, "data": {"brightness_pct": 40}}
```

In HA führt das Blueprint [`docs/ha/smart_bridge_command.yaml`](ha/smart_bridge_command.yaml)
den Aufruf aus. Nur Domains aus seiner Liste werden ausgeführt. Ist der Broker nicht erreichbar,
fällt der Dispatcher auf WebSocket oder MCP zurück, sofern konfiguriert.

- MQTT liefert keine Rückmeldung: „ok“ heißt, der Broker hat die Nachricht angenommen. Ob HA den
  Dienst ausgeführt hat, zeigt der nächste Zustand im Statestream.
- **Broker-ACL:** Wer auf das Befehls-Topic schreiben darf, darf die erlaubten HA-Dienste
  aufrufen. Schreibrecht nur dem Bridge-Benutzer geben (Mosquitto `acl_file`):
  ```
  user mitimqttuser
  topic readwrite smart_bridge/#
  topic read homeassistant/#
  ```

## 3. Modell-Proxy (3D-Modell ↔ Bridge ↔ HA)

Aktiv nur mit `ADMIN_TOKEN`. Ein/Aus im Tab **Proxy** (`#/proxy`) oder per
`POST /proxy/control/enabled {"enabled": true}`. Der Schalter bleibt in `data/proxy.json`
erhalten. Standard ist aus.

Das Modell liegt als eigenes Compose-Projekt in `../3D_Modell` (nginx, Port 8090; Start und
Token-Hinterlegung siehe dessen `README.md`). Es spricht dieselbe API wie mit HA. Im Modell
(`../3D_Modell/www/haus3d.html`, ab v64; ab v65 kommt `BRIDGE_URL` aus `config.js` des Containers):
`BRIDGE_URL = 'http://<bridge>:8080/proxy'`, `TOKEN = <ADMIN_TOKEN>`. Alternativ einmalig
`haus3d.html?bridge=http://<bridge>:8080/proxy&token=<ADMIN_TOKEN>`: Das Modell speichert beides
im Browser und nimmt den Token sofort aus der Adresszeile.

| Pfad | Zweck |
|---|---|
| `GET /proxy/api/states`, `/states/{entity_id}` | Zustände im HA-Format |
| `POST /proxy/api/services/{domain}/{service}` | Dienstaufruf (Body wie HA-REST) |
| `WS /proxy/api/websocket` | HA-WS-Protokoll: `auth`, `ping`, `get_states`, `get_config`, `subscribe_events` (`state_changed`, `haus3d_command`), `subscribe_entities` (mit `entity_ids`), `unsubscribe_events`, `call_service`, `fire_event` (nur `haus3d_targets`), `mqtt/subscribe`, `frontend/get_user_data`, `frontend/set_user_data` |
| `GET /proxy/control/status`, `POST /proxy/control/enabled` | Status / Schalter (Token) |

**Schreibregeln:**
- Stufe aus `policy.py` wie bei Regeln. **Stufe 1** wird ausgeführt: Regelaktionen über den
  Dispatcher, `mqtt.publish` direkt über den Broker. **Stufe 2** wird abgelehnt
  (`approval_required`) und im Tab Proxy als „blocked“ geführt. Eine Freigabe für einzelne
  Proxy-Befehle ist vorgesehen, aber noch nicht gebaut.
- Jalousien: `cover.*` ist im Standard **nicht** Stufe 1. Für Schaltbefehle aus dem Modell in
  `config/policy.yaml` unter `tier1.services` ergänzen. Direkte MQTT-Befehle (Tasmota
  `cmnd/…`) unter `tier1.mqtt_topics` freigeben; MQTT-Filter wie
  `cmnd/Rollladen/+/TuyaSend2` oder Glob wie `cmnd/Rollladen/*` sind beide erlaubt.
- Kill-Switch (`/api/pause`) und `DRY_RUN` gelten. Höchstens 120 Befehle pro Minute, dazu
  Cooldowns je Dienst aus `tier1.cooldowns` (Standard: `kia_uvo.force_update` höchstens alle
  15 min, siehe `docs/policy.md`).
- Audit: jeder Befehl mit `actor="proxy"` (`proxy_call_service`, `proxy_user_data`,
  `proxy_enabled`/`proxy_disabled`).
- Modell-Einstellungen (`frontend/set_user_data`, z. B. Schlüssel `haus3d`) liegen in
  `data/proxy_user_data.json`.
- `haus3d_command` erreicht das Modell aus HA (falls WebSocket aktiv), aus Regeln
  (`TargetCache`) oder per MQTT auf `HAUS3D_COMMAND_TOPIC` (JSON wie das HA-Event).

**`subscribe_entities`:** Wie in HA (`home-assistant-js-websocket` nutzt es für
`subscribeEntities`). Mit `entity_ids` bekommt der Client nur diese Entities: zuerst
`{"a": {…}}` mit dem Bestand, danach Änderungen als `{"c": {id: {"+": {…}, "-": {"a": […]}}}}`
und neu auftauchende Entities wieder als `a`. Ohne `entity_ids` alle Entities. Für Clients auf
Tablets empfohlen: `subscribe_events state_changed` schickt jede Änderung im Haus (z. B.
evcc-Zähler im Sekundentakt) und weckt das Gerät entsprechend oft. Beendet wird das Abo wie in
HA mit `unsubscribe_events`.

### Fahrzeug (Hyundai/Kia, Integration `kia_uvo`)

Eine Fahrzeugseite im 3D-Modell nutzt denselben Proxy. Damit Lesen und Steuern funktionieren:

1. **Statestream:** das Fahrzeuggerät im Tab **Filter** aufnehmen und den erzeugten
   `mqtt_statestream`-Block in HA übernehmen.
2. **Policy** (`config/policy.yaml`, nur von Hand pflegen):
   ```yaml
   tier1:
     services: [..., "kia_uvo.start_climate", "kia_uvo.stop_climate",
                "kia_uvo.start_charge", "kia_uvo.stop_charge", "kia_uvo.set_charge_limits",
                "kia_uvo.force_update"]          # force_update nur mit Cooldown
   tier2:
     entities: [..., "lock.ioniq_5*"]            # Fahrzeugschloss nie über den Proxy
   ```
   Wichtig: Steht `lock.*` in `tier1.services` (Hausschlösser), fällt sonst auch die
   Lock-Entity des Fahrzeugs darunter. `kia_uvo.lock`/`unlock` nicht freigeben.
3. **Blueprint** (`EXECUTOR=mqtt`): `kia_uvo` in `allowed_domains` ergänzen. Sonst meldet die
   Bridge „ok“ (Broker hat angenommen), HA verwirft den Aufruf aber nur mit Log-Warnung.
4. **Aufruf:** `device_id` des Fahrzeugs in `service_data` mitgeben, z. B.
   `{"device_id": "…", "duration": 10, "temperature": 21}`.

Rückmeldung gibt es weder über MQTT noch von der Fahrzeug-API sofort: Ob die Klimatisierung
läuft, zeigt erst der nächste Fahrzeugstatus im Statestream.

**CORS:** Läuft das Modell in einem eigenen Container (anderer Origin), dessen Origin in
`PROXY_ALLOWED_ORIGINS` eintragen (z. B. `http://haus3d.lan:8090`).

**Sicherheit:** Der Token steht im Browser des Modells. Wer ihn hat, kann Stufe-1-Befehle
senden und den Admin-Modus nutzen. Deshalb nur im LAN betreiben.

### Anbindung im Modell (`../3D_Modell/www/haus3d.html`)

Mit gesetzter Bridge erzeugt das Modell ein Objekt mit derselben Form wie die eingebettete
HA-Sitzung (`states`, `config`, `callService`, `connection.sendMessagePromise`,
`subscribeEvents`, `subscribeMessage`). Darüber laufen alle bisherigen HA-Pfade über die Bridge:
Zustände, Schalten, Jalousie-Status (`mqtt/subscribe`) und -Befehle (`mqtt.publish`),
Einstellungen (`frontend/*_user_data`), `haus3d_command` und `haus3d_targets`. Abos werden nach
einem Reconnect erneuert und die Zustände nachgezogen.

- Reihenfolge: Ist das Modell in HA eingebettet (gleiche Origin), nutzt es die HA-Sitzung. Sonst
  die Bridge, falls konfiguriert. Sonst den direkten HA-Token, sonst den Demo-Modus.
- `homeassistant.turn_on/off/toggle` teilt das Modell nach Entity-Domain auf (`light.turn_on` …),
  weil die Policy nur Domain-Dienste als Stufe 1 kennt.
- Nicht über die Bridge: `automation/config` (Zeitsteuerungs-Ansicht, bleibt leer) und der
  „Mehr Infos“-Dialog von HA.
- Fehler aus der Bridge (`approval_required` für Stufe 2, z. B. Schlösser) zeigt das Modell in der
  Statuszeile an.
