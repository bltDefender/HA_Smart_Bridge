<script lang="ts">
  import { adminToken, setAdminToken } from './adminApi';
  import { get } from './api';
  import type { ProxyStatus } from './types';

  // Status lesend über /ui/api/proxy; Ein/Aus schreibt über /proxy/control (ADMIN_TOKEN).
  let data = $state<ProxyStatus | null>(null);
  let error = $state<string | null>(null);
  let token = $state(adminToken() ?? '');
  let busy = $state(false);

  async function load() {
    try {
      data = await get<ProxyStatus>('/proxy');
      error = null;
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
    }
  }
  $effect(() => {
    load();
    const t = setInterval(load, 2000);
    return () => clearInterval(t);
  });

  async function toggle() {
    if (!data) return;
    if (token.trim()) setAdminToken(token.trim());
    busy = true;
    try {
      await controlPost({ enabled: !data.enabled });
      await load();
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
    } finally {
      busy = false;
    }
  }
  // /proxy/control liegt neben /admin/api; gleicher Token, eigener Pfad.
  async function controlPost(body: unknown) {
    const t = adminToken();
    const res = await fetch('/proxy/control/enabled', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...(t ? { Authorization: `Bearer ${t}` } : {}) },
      body: JSON.stringify(body)
    });
    if (!res.ok) throw new Error(res.status === 401 ? 'Admin-Token ungültig' : `${res.status} ${res.statusText}`);
    return res.json();
  }
  const base = `${location.origin}/proxy`;
  const time = (iso: string) => new Date(iso).toLocaleTimeString('de-DE');
</script>

<h2>Modell-Proxy</h2>
{#if error}<p class="err">{error}</p>{/if}
{#if data && !data.available}
  <p class="callout">Proxy nicht verfügbar: <code>ADMIN_TOKEN</code> ist nicht gesetzt.</p>
{:else if data}
  <div class="lc-actions">
    <button class={data.enabled ? 'b-off' : 'b-on'} disabled={busy} onclick={toggle} data-testid="proxy-toggle">
      {data.enabled ? 'Proxy deaktivieren' : 'Proxy aktivieren'}
    </button>
    {#if !adminToken()}
      <input type="password" placeholder="Admin-Token" bind:value={token} />
    {/if}
  </div>
  <div class="callout">
    <span class="badge" class:st-active={data.enabled}>{data.enabled ? 'aktiv' : 'aus'}</span>
    {#if data.paused}<span class="badge st-error">Kill-Switch: pausiert</span>{/if}
    {#if data.dry_run}<span class="badge st-shadow">DRY_RUN</span>{/if}
    <span>{data.clients?.length ?? 0} Client(s)</span>
    <span>Befehle {data.counters?.commands ?? 0}</span>
    <span>blockiert (Stufe 2) {data.counters?.blocked ?? 0}</span>
    <span>Cooldown {data.counters?.throttled ?? 0}</span>
    <span>Fehler {data.counters?.failed ?? 0}</span>
    <span class="sub">Limit {data.rate_limit_per_min}/min</span>
  </div>

  <h3>Anbindung im 3D-Modell</h3>
  <p class="hint">
    <code>BRIDGE_URL: '{base}'</code> · <code>TOKEN:</code> Admin-Token · WebSocket <code>{base.replace(/^http/, 'ws')}/api/websocket</code>.
    Stufe 1 (Licht, Schalter, freigegebene Jalousien/MQTT-Topics laut <code>policy.yaml</code>) wird ausgeführt, Stufe 2 abgelehnt.
  </p>

  <h3>Verbundene Clients</h3>
  {#if data.clients?.length}
    <table data-testid="proxy-clients">
      <thead><tr><th>ID</th><th>Adresse</th><th>seit</th><th>Abos</th><th>ein/aus</th><th>verworfen</th></tr></thead>
      <tbody>
        {#each data.clients as c (c.id)}
          <tr title={c.user_agent}>
            <td>{c.id}</td><td>{c.remote}</td><td>{time(c.connected_at)}</td>
            <td class="sub">{c.subscriptions.join(', ')}</td>
            <td>{c.messages_in} / {c.messages_out}</td><td>{c.dropped}</td>
          </tr>
        {/each}
      </tbody>
    </table>
  {:else}
    <p class="sub">Keine Verbindung.</p>
  {/if}

  <h3>Letzte Befehle</h3>
  {#if data.log?.length}
    <table data-testid="proxy-log">
      <thead><tr><th>Zeit</th><th>Client</th><th>Befehl</th><th>Ziel</th><th>Stufe</th><th>Ergebnis</th></tr></thead>
      <tbody>
        {#each data.log as l, i (i)}
          <tr>
            <td>{time(l.ts)}</td><td>{l.client}</td><td>{l.subject}</td>
            <td class="sub">{JSON.stringify(l.target ?? {})} {l.data && Object.keys(l.data).length ? JSON.stringify(l.data) : ''}</td>
            <td>{l.tier}</td>
            <td class:err={l.result !== 'ok'}>{l.result}{l.backend ? ` (${l.backend})` : ''}{l.error ? `: ${l.error}` : ''}</td>
          </tr>
        {/each}
      </tbody>
    </table>
  {:else}
    <p class="sub">Noch keine Befehle.</p>
  {/if}
{/if}
