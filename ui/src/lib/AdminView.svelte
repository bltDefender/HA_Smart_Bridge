<script lang="ts">
  import { adminGet, adminPost, adminToken, setAdminToken } from './adminApi';
  import { icon } from './format';
  import type { AdminArea, AdminBulkAssignResult, AdminEntity } from './types';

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

  let filterText = $state('');
  let selected = $state<Set<string>>(new Set());
  let bulkAreaInput = $state('');
  let bulkError = $state<string | null>(null);
  let bulkSaving = $state(false);

  const needsAttention = $derived(entities.filter((e) => e.needs_attention));
  const assigned = $derived(entities.filter((e) => !e.needs_attention));
  const current = $derived(queue[step]);

  function matchesFilter(e: AdminEntity): boolean {
    const q = filterText.trim().toLowerCase();
    if (!q) return true;
    return (
      e.entity_id.toLowerCase().includes(q) ||
      e.current_name.toLowerCase().includes(q) ||
      (e.device_label?.toLowerCase().includes(q) ?? false)
    );
  }

  const needsAttentionFiltered = $derived(needsAttention.filter(matchesFilter));
  const allFilteredSelected = $derived(
    needsAttentionFiltered.length > 0 &&
      needsAttentionFiltered.every((e) => selected.has(e.entity_id))
  );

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

  function toggleSelected(entityId: string) {
    const next = new Set(selected);
    if (next.has(entityId)) next.delete(entityId);
    else next.add(entityId);
    selected = next;
  }

  function toggleSelectAllFiltered() {
    if (allFilteredSelected) {
      selected = new Set();
      return;
    }
    selected = new Set(needsAttentionFiltered.map((e) => e.entity_id));
  }

  async function applyBulkAssign() {
    if (selected.size === 0 || !bulkAreaInput) return;
    bulkSaving = true;
    bulkError = null;
    try {
      const result = await adminPost<AdminBulkAssignResult>('/entities/bulk-assign', {
        entity_ids: [...selected],
        area_id: bulkAreaInput
      });
      if (result.failed.length > 0) {
        bulkError = result.failed.map((f) => `${f.entity_id}: ${f.error}`).join('; ');
      }
      selected = new Set();
      bulkAreaInput = '';
      await load();
    } catch (err) {
      bulkError = err instanceof Error ? err.message : String(err);
    } finally {
      bulkSaving = false;
    }
  }

  function startWizard() {
    queue = [...needsAttentionFiltered];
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
    <button disabled={needsAttentionFiltered.length === 0} onclick={startWizard}>
      Dialog starten ({needsAttentionFiltered.length})
    </button>
    <button onclick={load}>Neu laden</button>
  </div>

  <h3>Noch nicht zugeordnet</h3>
  <div class="filterbar">
    <input
      type="search"
      placeholder="Filtern nach Name, z. B. „Frigate“…"
      bind:value={filterText}
    />
    <label class="selectall">
      <input
        type="checkbox"
        checked={allFilteredSelected}
        disabled={needsAttentionFiltered.length === 0}
        onchange={toggleSelectAllFiltered}
      />
      alle {needsAttentionFiltered.length} auswählen
    </label>
  </div>

  {#if selected.size > 0}
    <div class="bulkbar">
      <span>{selected.size} ausgewählt</span>
      <select bind:value={bulkAreaInput}>
        <option value="">Raum wählen…</option>
        {#each areas as a (a.area_id)}
          <option value={a.area_id}>{a.name}</option>
        {/each}
      </select>
      <button disabled={!bulkAreaInput || bulkSaving} onclick={applyBulkAssign}>
        {bulkSaving ? 'Speichere…' : 'Raum für Auswahl setzen'}
      </button>
      <button onclick={() => (selected = new Set())} disabled={bulkSaving}>Auswahl aufheben</button>
      {#if bulkError}<span class="error">{bulkError}</span>{/if}
    </div>
  {/if}

  <ul class="list" data-testid="needs-attention-list">
    {#each needsAttentionFiltered as e (e.entity_id)}
      <li>
        <input
          type="checkbox"
          checked={selected.has(e.entity_id)}
          onchange={() => toggleSelected(e.entity_id)}
        />
        {icon(e.domain)} <strong>{e.current_name}</strong>
        <span class="sub">{e.entity_id}{e.device_label ? ` · ${e.device_label}` : ''}{e.area_name ? ` · ${e.area_name}` : ' · ohne Raum'}</span>
      </li>
    {:else}
      <li class="hint">
        {filterText ? 'Kein Gerät passt zum Filter.' : 'Alle Geräte sind zugeordnet.'}
      </li>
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
  .filterbar { display: flex; gap: 1rem; align-items: center; margin: 0.5rem 0; }
  .filterbar input[type='search'] { flex: 1; max-width: 320px; }
  .selectall { display: flex; gap: 0.35rem; align-items: center; font-size: 0.9em; }
  .bulkbar {
    display: flex; gap: 0.5rem; align-items: center; margin: 0.5rem 0; padding: 0.5rem;
    background: #eef3fb; border-radius: 0.35rem; flex-wrap: wrap;
  }
  .list li { display: flex; align-items: center; gap: 0.4rem; }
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

