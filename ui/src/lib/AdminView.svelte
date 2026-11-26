<script lang="ts">
  import { adminGet, adminPost, adminToken, setAdminToken } from './adminApi';
  import { icon } from './format';
  import type { AdminArea, AdminEntity } from './types';

  let token = $state(adminToken() ?? '');
  let unlocked = $state(!!adminToken());
  let loadError = $state<string | null>(null);
  let loading = $state(false);

  let entities = $state<AdminEntity[]>([]);
  let areas = $state<AdminArea[]>([]);
  let step = $state(0); // Index in `queue` während des Dialogs
  let queue = $state<AdminEntity[]>([]);
  let wizardOpen = $state(false);
  let nameInput = $state('');
  let areaInput = $state('');
  let saveError = $state<string | null>(null);
  let saving = $state(false);

  const needsAttention = $derived(entities.filter((e) => e.needs_attention));
  const assigned = $derived(entities.filter((e) => !e.needs_attention));
  const current = $derived(queue[step]);

  async function load() {
    loading = true;
    loadError = null;
    try {
      const [e, a] = await Promise.all([
        adminGet<{ entities: AdminEntity[] }>('/entities'),
        adminGet<{ areas: AdminArea[] }>('/areas')
      ]);
      entities = e.entities;
      areas = a.areas;
    } catch (err) {
      loadError = err instanceof Error ? err.message : String(err);
    } finally {
      loading = false;
    }
  }

  function unlock() {
    if (!token.trim()) return;
    setAdminToken(token.trim());
    unlocked = true;
    load();
  }

  function startWizard() {
    queue = [...needsAttention];
    step = 0;
    wizardOpen = queue.length > 0;
    syncForm();
  }

  function syncForm() {
    saveError = null;
    nameInput = current && current.current_name !== current.entity_id ? current.current_name : '';
    areaInput = current?.area_id ?? '';
  }

  function closeWizard() {
    wizardOpen = false;
  }

  function skip() {
    if (step + 1 < queue.length) {
      step += 1;
      syncForm();
    } else {
      wizardOpen = false;
      load();
    }
  }

  async function saveAndNext() {
    if (!current) return;
    saving = true;
    saveError = null;
    try {
      await adminPost(`/entities/${encodeURIComponent(current.entity_id)}/assign`, {
        name: nameInput.trim() || null,
        area_id: areaInput || null
      });
      skip();
    } catch (err) {
      saveError = err instanceof Error ? err.message : String(err);
    } finally {
      saving = false;
    }
  }

  $effect(() => {
    if (unlocked) load();
  });
</script>

<h2>Administration: Geräte &amp; Räume</h2>
<p class="hint">
  Schreibt Name und Raum direkt in Home Assistant zurück (Geräte-Registry). Getrennt vom
  read-only UI-Token, ohne Freigabe-Pipeline &ndash; reine Metadaten.
</p>

{#if !unlocked}
  <div class="unlock">
    <input type="password" placeholder="Admin-Token" bind:value={token} onkeydown={(e) => e.key === 'Enter' && unlock()} />
    <button onclick={unlock}>Entsperren</button>
  </div>
{:else if loading}
  <p class="hint">Lade Geräte aus Home Assistant…</p>
{:else if loadError}
  <p class="error">Fehler: {loadError}</p>
{:else}
  <div class="summary">
    <span class="badge warn">{needsAttention.length} unklar</span>
    <span class="badge ok">{assigned.length} zugeordnet</span>
    <button disabled={needsAttention.length === 0} onclick={startWizard}>
      Dialog starten ({needsAttention.length})
    </button>
    <button onclick={load}>Neu laden</button>
  </div>

  <h3>Noch nicht zugeordnet</h3>
  <ul class="list" data-testid="needs-attention-list">
    {#each needsAttention as e (e.entity_id)}
      <li>
        {icon(e.domain)} <strong>{e.current_name}</strong>
        <span class="sub">{e.entity_id}{e.device_label ? ` · ${e.device_label}` : ''}{e.area_name ? ` · ${e.area_name}` : ' · ohne Raum'}</span>
      </li>
    {:else}
      <li class="hint">Alle Geräte sind zugeordnet.</li>
    {/each}
  </ul>

  <h3>Bereits zugeordnet</h3>
  <ul class="list" data-testid="assigned-list">
    {#each assigned as e (e.entity_id)}
      <li>
        {icon(e.domain)} {e.current_name}{!e.custom_name ? ' (Standardname)' : ''}
        <span class="sub">{e.entity_id} · {e.area_name}</span>
      </li>
    {/each}
  </ul>
{/if}

{#if wizardOpen && current}
  <div class="modal-backdrop" role="button" tabindex="0" onclick={closeWizard} onkeydown={(e) => e.key === 'Escape' && closeWizard()}>
    <div class="modal" role="dialog" aria-modal="true" tabindex="-1" onclick={(e) => e.stopPropagation()} onkeydown={(e) => e.stopPropagation()}>
      <h3>Gerät {step + 1} von {queue.length}</h3>
      <p class="sub">{current.entity_id}{current.device_label ? ` · ${current.device_label}` : ''}{current.state !== null ? ` · Zustand: ${current.state}` : ''}</p>
      <label>
        Name
        <input type="text" placeholder={current.entity_id} bind:value={nameInput} />
      </label>
      <label>
        Raum
        <select bind:value={areaInput}>
          <option value="">(kein Raum)</option>
          {#each areas as a (a.area_id)}
            <option value={a.area_id}>{a.name}</option>
          {/each}
        </select>
      </label>
      {#if saveError}<p class="error">{saveError}</p>{/if}
      <div class="actions">
        <button onclick={skip} disabled={saving}>Überspringen</button>
        <button onclick={saveAndNext} disabled={saving}>{saving ? 'Speichere…' : 'Speichern & weiter'}</button>
        <button onclick={closeWizard} disabled={saving}>Abbrechen</button>
      </div>
    </div>
  </div>
{/if}

<style>
  .unlock { display: flex; gap: 0.5rem; }
  .summary { display: flex; gap: 0.75rem; align-items: center; margin: 0.75rem 0; }
  .badge { padding: 0.15rem 0.5rem; border-radius: 1rem; font-size: 0.85em; }
  .badge.warn { background: #fde6b8; }
  .badge.ok { background: #d7f0d7; }
  .error { color: #b00020; }
  .modal-backdrop {
    position: fixed; inset: 0; background: rgba(0, 0, 0, 0.4);
    display: flex; align-items: center; justify-content: center; z-index: 10;
  }
  .modal {
    background: var(--bg, #fff); padding: 1.25rem; border-radius: 0.5rem;
    min-width: 320px; max-width: 480px; display: flex; flex-direction: column; gap: 0.6rem;
  }
  .modal label { display: flex; flex-direction: column; gap: 0.25rem; font-size: 0.9em; }
  .modal .actions { display: flex; gap: 0.5rem; justify-content: flex-end; margin-top: 0.5rem; }
</style>
