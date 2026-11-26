# Web-UI (read-only)

Svelte + Vite, `@xyflow/svelte` (Darstellung), `elkjs` (Layout), komplett offline (kein CDN). Das Frontend rendert nur den Graphen aus `GET /ui/api/rules/{id}/graph`; es enthält keine Regel-Logik (siehe `docs/ui-api.md`).

## Ansichten (Hash-Routing)
- `#/` Regelliste: Suche (semantisch), Filter Area/Tag/Stufe/Status/`created_by`
- `#/rules/{id}` Flow, Intent, YAML (Highlighting), Versions-Diff, Läufe; „Trace“ hebt den genommenen Pfad hervor
- `#/devices/{entity_id}` Regeln je Entity (Trigger, Bedingung, Ziel, Alert)
- `#/overview` Gruppen nach Area/Tag/Ziel, Heatmap (UTC-Tage), Shadow-/Fehler-Regeln
- `#/admin` Administrationsmodus: einziger Schreibzugriff der UI, siehe unten
- Live-Updates per SSE (`/ui/api/events`)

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

## Betrieb
- Multi-Stage-Dockerfile baut `ui/` und legt es nach `/app/ui` (`UI_DIST_DIR`); FastAPI liefert es unter `/ui` (nur GET/HEAD, sonst 405). Ohne Build läuft nur die API.
- `UI_FRAME_ANCESTORS` (Standard `self`) setzt CSP `frame-ancestors`, z. B. `self http://homeassistant.local:8123` für ein HA-Panel/iframe.
- `UI_TOKEN_FILE` optional; das Token wird per `?token=` übergeben und in `sessionStorage` gehalten (keine Cookies).
- `ADMIN_TOKEN_FILE` schaltet `#/admin` frei; Token per `?admin_token=`, eigener `sessionStorage`-Schlüssel, getrennt vom UI-Token.

## Entwicklung
`make ui` (ci, check, Vitest, Build) · `cd ui && npm run dev` (Proxy auf `127.0.0.1:8080`) · `npx playwright test` (lokal `PW_CHANNEL=chrome`).

Grenzen: Docker-Build, echtes HA und HA-iframe ungetestet; SSE pollt im Sekundentakt.

