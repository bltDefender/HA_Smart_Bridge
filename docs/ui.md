# Web-UI (überwiegend read-only)

Svelte + Vite, `@xyflow/svelte` (Darstellung), `elkjs` (Layout), komplett offline (kein CDN). Das Frontend rendert nur den Graphen aus `GET /ui/api/rules/{id}/graph`; es enthält keine Regel-Logik (siehe `docs/ui-api.md`).

## Ansichten (Hash-Routing)
- `#/` Regelliste: Suche (semantisch), Filter Area/Tag/Stufe/Status/`created_by`; oben ein Banner
  mit Regeln, die auf Freigabe warten (Status `shadow`), inklusive Freigeben-/Ablehnen-Knopf
- `#/rules/{id}` Flow, Intent, YAML (Highlighting), Versions-Diff, Läufe; „Trace“ hebt den genommenen Pfad hervor; Freigeben/Ablehnen-Knopf (nur bei Status `shadow`) und Testlauf-Knopf, siehe unten
- `#/devices/{entity_id}` Regeln je Entity (Trigger, Bedingung, Ziel, Alert)
- `#/overview` Gruppen nach Area/Tag/Ziel, Heatmap (UTC-Tage), Shadow-/Fehler-Regeln
- `#/admin` Administrationsmodus: siehe unten
- Live-Updates per SSE (`/ui/api/events`)

## LCARS-Oberfläche

Die UI ist im Stil des Star-Trek-LCARS-Systems gestaltet (Ellbogen, Pillen-Buttons, Pastellfarben,
Großbuchstaben; keine externen Schriften). Reine Darstellung, Logik bleibt im Backend.

- **Regel-Icon** vor jeder Regel: Verzweigungs-Symbol = regelbasiert (Zustand/Ereignis), Uhr =
  zeitbasiert. Bei Zeitregeln kommen je Trigger-Art gestapelte Zusatz-Icons dazu: Intervall (`interval`),
  Sonne (`sun`: Sonnenauf-/untergang), Raster (`time_pattern`/`cron`), Kalender (`date`). Das Backend
  liefert dafür `time_kinds` je Regel; die Listenansicht filtert nach „Art“. Die Stufe wird in der
  Regelansicht nicht mehr angezeigt (Stufe-2-Freigabe bleibt über den Status `shadow` sichtbar).
- **Aktionsleiste** in der Regelansicht: *Deaktivieren/Aktivieren*, *Testen* (Dialog mit Bestätigung),
  *Bedingungen prüfen* (Dialog: getroffene ✔ / nicht getroffene ✘ / unbekannte ? Bedingungen,
  `GET .../conditions`) und *Löschen* (Dialog mit Bestätigung, Soft-Delete).
- **Geräte**: Jede Entity hat einen „HA ↗“-Link in die Home-Assistant-Oberfläche
  (`<HA-Basis>/config/entities?search=<entity_id>`, plus Verlauf `/history?entity_id=`). Die Basis-URL
  wird aus `HA_URL` abgeleitet (`ws://host:8123/api/websocket` → `http://host:8123`); ohne `HA_URL`
  entfallen die Links.

## Freigabe und Testlauf aus der Regelansicht

Zwei weitere bewusste Ausnahmen vom read-only-Grundsatz (siehe `docs/architecture.md`,
`docs/policy.md`), beide auditiert mit `actor="ui"`:

- **Freigeben/Ablehnen** (`POST /ui/api/rules/{id}/decision`, Body `{"decision": "approved"}` oder
  `{"decision": "rejected"}`): entspricht `bridge approve/reject`, nur direkt aus der UI. Nur für
  Stufe-2-Regeln sinnvoll (sonst 400). Geht über `RuleManager.decide()`, l\u00e4dt die Engine danach
  sofort neu – kein separater Scan nötig.
- **Testlauf** (`POST /ui/api/rules/{id}/trigger`, optionaler Body `{"phase": "actions" |
  "on_activate" | "on_clear", "instance_id": "..."}`): feuert die Aktionen der Regel sofort über
  denselben `ActionExecutor` wie ein echter Trigger – Trigger und Bedingung werden übersprungen,
  Modus/Rate-Limit/Circuit-Breaker bleiben wirksam. `instance_id` wählt bei `per_entity`-Regeln
  (mehrere `instance_ids` in der Detailansicht) die konkrete Instanz, sonst wird die erste
  passende genommen. Eine noch nicht freigegebene Stufe-2-Regel feuert auch hier nur als
  Schattenlauf (Antwort `"shadow": true`, keine echte Aktion) – der Testlauf umgeht nur
  Trigger/Bedingung, nicht die Freigabe-Pflicht. Die Antwort enthält `run_id`, `result` und
  `shadow`, sodass die UI das Ergebnis direkt anzeigen kann.

## Administrationsmodus (`#/admin`)

Bewusste Ausnahme vom read-only-Grundsatz: pflegt Gerätename und Raum direkt in der HA-Registry
(`device_registry.name_by_user`, `area_id`; Entities ohne Gerät fallen auf die Entity-Registry
zurück). Backend: `src/smart_bridge/admin/` (`service.py`, `routes.py`), Router `/admin/api`,
eigener `ADMIN_TOKEN` (nicht der `UI_TOKEN`). Läuft außerhalb der Freigabe-Pipeline
(`approvals.py`): Name/Raum gelten als reine Metadaten, keine steuernden Aktionen, werden aber
auditiert (`entity_assign`). Nur aktiv, wenn HA verbunden ist und `ADMIN_TOKEN(_FILE)` gesetzt ist;
Räume kommen ausschließlich aus bestehenden HA-Areas (keine Neuanlage durch die Bridge).

Die Ansicht zeigt zugeordnete und unklare Geräte getrennt (unklar = kein Raum zugeordnet;
fehlender eigener Name wird nur informativ als „Standardname“ markiert, zählt aber nicht als
unklar, da die meisten Integrationen ohnehin brauchbare Namen liefern) und bietet einen Dialog,
der die unklaren Geräte nacheinander abfragt (Name-Feld, Raum-Auswahl, Speichern & weiter /
Überspringen). Strukturell raumlose Domains (Automationen, Skripte, Zeit-/Ortsmetadaten, siehe
`_NO_ROOM_DOMAINS`) sowie Entities mit `entity_category` `diagnostic`/`config` (z. B.
Signalstärke, Firmware-Version) werden komplett ausgeblendet, da deren primäre Geräte-Entity
ohnehin erscheint und eine separate Raumzuordnung nur Lärm erzeugen würde.

Für große Installationen (hunderte unklare Geräte) gibt es zusätzlich: ein Textfilter über
Name/Entity-ID/Gerätelabel (z. B. „Frigate“, um alle gleichnamigen Kameras/Sensoren zu bündeln,
die sich nur im Namensanteil unterscheiden), eine Mehrfachauswahl per Checkbox samt
„alle auswählen“ für die gefilterte Liste, und eine Massenzuweisung, die für die Auswahl in
einem Aufruf denselben Raum setzt (`POST /entities/bulk-assign`, Name bleibt unverändert;
Fehler pro Gerät werden isoliert gemeldet, ein einzelner HA-Fehler stoppt nicht den Rest). Der
Dialog verarbeitet dann nur noch die gefilterte Restmenge.

Für sehr viele Geräte auf einmal gibt es außerdem denselben Workflow über MCP
(`admin_list_areas`, `admin_list_unassigned_entities`, `admin_bulk_assign_area`, siehe
`docs/mcp.md`): eine KI im Chat kann Räume und Geräte lesen, anhand des Gerätenamens Vorschläge
machen und diese nach Bestätigung durch den Nutzer per Massenzuweisung zurückschreiben – ohne
dass die Bridge selbst einen Cloud-Dienst anspricht.

## Betrieb
- Multi-Stage-Dockerfile baut `ui/` und legt es nach `/app/ui` (`UI_DIST_DIR`); FastAPI liefert es unter `/ui` (nur GET/HEAD, sonst 405). Ohne Build läuft nur die API.
- `UI_FRAME_ANCESTORS` (Standard `self`) setzt CSP `frame-ancestors`, z. B. `self http://homeassistant.local:8123` für ein HA-Panel/iframe.
- `UI_TOKEN_FILE` optional; das Token wird per `?token=` übergeben und in `sessionStorage` gehalten (keine Cookies).
- `ADMIN_TOKEN_FILE` schaltet `#/admin` frei; Token per `?admin_token=`, eigener `sessionStorage`-Schlüssel, getrennt vom UI-Token. Schaltet zugleich die Admin-Tools im MCP-Server frei (siehe `docs/mcp.md`).

## Entwicklung
`make ui` (ci, check, Vitest, Build) · `cd ui && npm run dev` (Proxy auf `127.0.0.1:8080`) · `npx playwright test` (lokal `PW_CHANNEL=chrome`).

Grenzen: Docker-Build, echtes HA und HA-iframe ungetestet; SSE pollt im Sekundentakt.

